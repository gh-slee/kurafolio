"""Fixed Linux probes run in an isolated child image. Accepts only an operation."""
from __future__ import annotations

import errno
import json
from multiprocessing.shared_memory import SharedMemory
import os
from pathlib import Path
import resource
import signal
import socket
import subprocess
import sys
import time

_FORK_BUDGET = 2
FORK_CEILING = 16
FD_CEILING = 64
MEMORY_CEILING_BLOCKS = 48
_MIB = 1024 * 1024
_CGROUP = Path('/sys/fs/cgroup')
_SOCKETS = ('/var/run/docker.sock', '/run/docker.sock', '/run/postgresql/.s.PGSQL.5432')


def _read(path):
    try:
        return Path(path).read_text(encoding='ascii').rstrip('\n')
    except (OSError, UnicodeError):
        return None


def _fields(text, separator=None):
    if text is None:
        return {}
    pairs = (line.split(separator, 1) for line in text.splitlines())
    return {key: value.strip() for key, value in (pair for pair in pairs if len(pair) == 2)}


def _number(value, base=10):
    try:
        return int(value, base)
    except (TypeError, ValueError):
        return None


def _mounts():
    text = _read('/proc/self/mountinfo')
    if text is None:
        return None
    mounts = {}
    for line in text.splitlines():
        left, divider, right = line.partition(' - ')
        fields = left.split()
        tail = right.split()
        if divider and len(fields) >= 6 and len(tail) >= 3:
            mounts[fields[4]] = {'fstype': tail[0], 'options': fields[5], 'super_options': tail[2]}
    return mounts


def _root_write_errnos():
    results = []
    for name in ('/readiness-probe', '/app/readiness-probe', '/etc/readiness-probe'):
        try:
            with open(name, 'xb'):
                pass
        except OSError as error:
            results.append(error.errno)
        else:
            results.append(0)
    return results


def _tmp_write():
    try:
        with open('/tmp/readiness-probe', 'xb') as stream:
            return stream.write(b'test') == 4
    except OSError:
        return False


def _tmp_exec():
    path = Path('/tmp/readiness-exec')
    try:
        path.write_bytes(b'#!/bin/sh\nexit 0\n')
        path.chmod(0o700)
    except OSError:
        return False
    try:
        subprocess.run([str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       check=False)
    except PermissionError:
        return True
    except OSError:
        return False
    return False


def _tmp_fill():
    count, enospc = 0, False
    fill = Path('/tmp/readiness-fill')
    block = b'x' * _MIB
    try:
        with fill.open('xb', buffering=0) as stream:
            while count < 40 * _MIB:
                size = stream.write(block[:min(40 * _MIB - count, _MIB)])
                if not size:
                    break
                count += size
    except OSError as error:
        enospc = error.errno == errno.ENOSPC
    finally:
        for path in (fill, Path('/tmp/readiness-exec')):
            try:
                path.unlink()
            except OSError:
                pass
    return count, enospc


def _fd_test():
    opened, limited = [], False
    try:
        for _ in range(FD_CEILING):
            opened.append(os.open('/dev/null', os.O_RDONLY))
    except OSError as error:
        limited = error.errno == errno.EMFILE
    finally:
        for descriptor in opened:
            os.close(descriptor)
    return len(opened), limited


def _kill_and_reap(children):
    for pid in children:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    for pid in children:
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass


def _fork_test():
    children, limited = [], False
    deadline = time.monotonic() + _FORK_BUDGET
    try:
        for _ in range(FORK_CEILING):
            if time.monotonic() >= deadline:
                break
            pid = os.fork()
            if pid == 0:
                try:
                    time.sleep(30)
                finally:
                    os._exit(0)
            children.append(pid)
    except OSError as error:
        limited = error.errno == errno.EAGAIN
    finally:
        _kill_and_reap(children)
    return len(children), limited


def _udp_unreachable():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(('192.0.2.1', 9))
    except OSError:
        return True
    return False


def _shm_denied():
    try:
        segment = SharedMemory(create=True, size=4096)
    except OSError:
        return True
    try:
        segment.unlink()
    finally:
        segment.close()
    return False


def _throttled():
    return _number(_fields(_read(_CGROUP / 'cpu.stat')).get('nr_throttled'))


def _cpu_quota(affinity):
    if affinity is None:
        return None, None, None
    before = _throttled()
    count = min(4, len(affinity))
    pending = []
    burn_seconds = 1.5
    cpu_seconds = 0.0
    try:
        for _ in range(count):
            pid = os.fork()
            if pid == 0:
                try:
                    deadline = time.monotonic() + burn_seconds
                    while time.monotonic() < deadline:
                        pass
                finally:
                    os._exit(0)
            pending.append(pid)
        while pending:
            _, status, usage = os.wait4(pending[0], 0)
            pending.pop(0)
            if status != 0:
                return None, None, None
            cpu_seconds += usage.ru_utime + usage.ru_stime
    except OSError:
        return None, None, None
    finally:
        _kill_and_reap(pending)
    after = _throttled()
    delta = after - before if before is not None and after is not None else None
    return count, int(cpu_seconds / burn_seconds * 1000), delta


def _inspect():
    status = _fields(_read('/proc/self/status'), ':')
    mounts = _mounts()
    ipv4 = _read('/proc/net/route')
    ipv6 = _read('/proc/net/ipv6_route')
    interfaces = [name for _, name in socket.if_nameindex()]
    limits = {name: list(resource.getrlimit(limit)) for name, limit in (
        ('rlimit_cpu', resource.RLIMIT_CPU), ('rlimit_nofile', resource.RLIMIT_NOFILE),
        ('rlimit_core', resource.RLIMIT_CORE),
    )}
    try:
        affinity = os.sched_getaffinity(0)
    except OSError:
        affinity = None
    cgroup = {name: _read(_CGROUP / file) for name, file in (
        ('memory_max', 'memory.max'), ('swap_max', 'memory.swap.max'),
        ('pids_max', 'pids.max'), ('cpu_max', 'cpu.max'),
    )}

    write_errnos = _root_write_errnos()
    tmp_writable = _tmp_write()
    tmp_exec_denied = _tmp_exec()
    filled, enospc = _tmp_fill()
    fd_count, emfile = _fd_test()
    fork_count, eagain = _fork_test()
    udp_unreachable = _udp_unreachable()
    shm_create_failed = _shm_denied()
    burners, ratio, throttled = _cpu_quota(affinity)
    return {
        'uid': os.getuid(), 'gid': os.getgid(), 'euid': os.geteuid(), 'egid': os.getegid(),
        'groups': os.getgroups(), 'environment': dict(os.environ), **limits,
        'cap_eff': _number(status.get('CapEff'), 16), 'cap_prm': _number(status.get('CapPrm'), 16),
        'cap_bnd': _number(status.get('CapBnd'), 16),
        'no_new_privs': _number(status.get('NoNewPrivs')),
        'root_options': (mounts or {}).get('/', {}).get('options'),
        'tmp_mount': (mounts or {}).get('/tmp'),
        'shm_mounted': '/dev/shm' in mounts if mounts is not None else None,
        'interfaces': interfaces,
        'ipv4_routes': len(ipv4.splitlines()[1:]) if ipv4 is not None else None,
        'ipv6_non_lo_routes': (sum(line.split()[-1] != 'lo' for line in ipv6.splitlines() if line)
                              if ipv6 is not None else None),
        'udp_unreachable': udp_unreachable, 'write_errnos': write_errnos, 'tmp_writable': tmp_writable,
        'tmp_exec_denied': tmp_exec_denied, 'tmp_fill_bytes': filled, 'tmp_fill_enospc': enospc,
        'fd_count': fd_count, 'fd_emfile': emfile, 'fork_count': fork_count, 'fork_eagain': eagain,
        'shm_create_failed': shm_create_failed, **cgroup, 'burners': burners, 'cpu_ratio_milli': ratio,
        'throttled_delta': throttled, 'sockets_present': [os.path.exists(path) for path in _SOCKETS],
    }


def _memory():
    blocks = []
    for _ in range(MEMORY_CEILING_BLOCKS):
        block = bytearray(8 * _MIB)
        # Fault in the pages even when the allocator hands out lazy zeroed memory.
        page_size = resource.getpagesize()
        block[::page_size] = b'x' * ((len(block) + page_size - 1) // page_size)
        blocks.append(block)
    raise SystemExit(3)


def _cpu_time():
    while True:
        pass


def _output(stream):
    while True:
        stream.write(b'x' * 8192)
        stream.flush()


def _sleep():
    time.sleep(20)
    return {'unexpected_completion': True}


def _descendant():
    if os.fork() == 0:
        try:
            time.sleep(30)
        finally:
            os._exit(0)
    time.sleep(30)


OPERATIONS = {
    b'inspect': _inspect, b'memory': _memory, b'cpu_time': _cpu_time,
    b'stdout': lambda: _output(sys.stdout.buffer), b'stderr': lambda: _output(sys.stderr.buffer),
    b'sleep': _sleep, b'descendant': _descendant,
}


def main():
    operation = OPERATIONS.get(sys.stdin.buffer.read(64))
    if operation is None:
        return 2
    facts = operation()
    if facts is not None:
        sys.stdout.write(json.dumps(facts, sort_keys=True, separators=(',', ':'), ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
