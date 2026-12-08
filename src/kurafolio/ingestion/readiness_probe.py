"""Fixed Linux probes run in an isolated child image. Accepts only an operation."""
from __future__ import annotations

import errno
import json
from multiprocessing.shared_memory import SharedMemory
import os
from pathlib import Path
import re
import resource
import signal
import socket
import struct
import subprocess
import sys
import time

_FORK_BUDGET = 2
FORK_CEILING = 16
FD_CEILING = 64
MEMORY_CEILING_BLOCKS = 48
NETLINK_RECV_CEILING = 64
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


def _sysfs_interfaces(root='/sys/class/net'):
    try:
        return sorted(name for name in os.listdir(root)
                      if os.path.isdir(os.path.join(root, name)))
    except OSError:
        return None


def _bounded_read(path, limit):
    try:
        with open(path, 'rb') as stream:
            data = stream.read(limit + 1)
    except OSError:
        return None
    return data if len(data) <= limit else None


def _interface_flags(name):
    raw = _bounded_read(Path('/sys/class/net') / name / 'flags', 32)
    if raw is None:
        return None
    raw = raw.removesuffix(b'\n')
    return int(raw, 16) if re.fullmatch(rb'0x[0-9a-f]{1,8}', raw) else None


def _parse_addr_dump(buffers, index_to_name):
    counts = dict.fromkeys(index_to_name.values(), 0)
    header = struct.Struct('=IHHII')
    address = struct.Struct('=BBBBI')
    for buffer in buffers:
        if not buffer:
            return None
        offset = 0
        while offset < len(buffer):
            if len(buffer) - offset < header.size:
                return None
            length, kind, flags, seq, _ = header.unpack_from(buffer, offset)
            if (length < header.size or length > len(buffer) - offset or seq != 1
                    or flags & 0x10):  # NLM_F_DUMP_INTR leaves the address inventory incomplete.
                return None
            if kind == 3:  # NLMSG_DONE
                if length != header.size and (length < header.size + 4
                                               or struct.unpack_from('=i', buffer,
                                                                     offset + header.size)[0]):
                    return None
                return counts
            if kind != 20 or length < header.size + address.size:  # RTM_NEWADDR
                return None
            family, _, _, _, index = address.unpack_from(buffer, offset + header.size)
            if family != socket.AF_INET or index not in index_to_name:
                return None
            counts[index_to_name[index]] += 1
            offset += (length + 3) & ~3
            if offset > len(buffer):
                return None
    return None


def _ipv4_addresses(index_to_name):
    request = (struct.pack('=IHHII', 24, 22, 0x301, 1, 0)
               + struct.pack('=BBBBI', socket.AF_INET, 0, 0, 0, 0))
    try:
        with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, socket.NETLINK_ROUTE) as connection:
            connection.settimeout(1.0)
            connection.bind((0, 0))
            connection.send(request)
            return _parse_addr_dump((connection.recv(65536) for _ in range(NETLINK_RECV_CEILING)),
                                    index_to_name)
    except OSError:
        return None


def _parse_if_inet6(data, names):
    if data is None or len(data) > 65536:
        return None
    try:
        lines = data.decode('ascii').splitlines()
    except UnicodeDecodeError:
        return None
    counts = dict.fromkeys(names, 0)
    for line in lines:
        fields = line.split()
        if (len(fields) != 6 or not re.fullmatch(r'[0-9a-f]{32}', fields[0])
                or not re.fullmatch(r'[0-9a-f]+', fields[1]) or fields[5] not in counts):
            return None
        counts[fields[5]] += 1
    return counts


def _interface_state(index_to_name):
    ipv4 = _ipv4_addresses(index_to_name) or {}
    ipv6 = _parse_if_inet6(_bounded_read('/proc/net/if_inet6', 65536),
                           index_to_name.values()) or {}
    states = {}
    for name in index_to_name.values():
        valid = re.fullmatch(r'[A-Za-z0-9_.-]{1,15}', name) and name not in ('.', '..')
        states[name] = (
            {'flags': _interface_flags(name), 'ipv4': ipv4.get(name), 'ipv6': ipv6.get(name)}
            if valid else dict.fromkeys(('flags', 'ipv4', 'ipv6'))
        )
    return states


def _inspect():
    status = _fields(_read('/proc/self/status'), ':')
    mounts = _mounts()
    ipv4 = _read('/proc/net/route')
    ipv6 = _read('/proc/net/ipv6_route')
    try:
        indexed = socket.if_nameindex()
    except OSError:
        indexed = None
    interfaces = [name for _, name in indexed] if indexed is not None else None
    sysfs_interfaces = _sysfs_interfaces()
    interface_state = _interface_state(dict(indexed)) if indexed is not None else None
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
        'interfaces': interfaces, 'sysfs_interfaces': sysfs_interfaces,
        'interface_state': interface_state,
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
