"""Run the fixed readiness probes without touching the launcher journal."""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import errno
import logging
import os
from pathlib import Path
import secrets
import signal
import stat
import time

from . import codec
from .contracts import IngestionError
from .launcher_engine import ENTRY, EXECUTION_LIMIT, DockerEngine, EngineError, Run
from .runtime_profile import (CONTROLS, RECEIPT_LIMIT, ReceiptError, _load_canonical,
                              runtime_profile_digest, validate_receipt)
from .worker_config import ConfigError, read_profiles_file

LOG = logging.getLogger('kurafolio.launcher.readiness')
PROBE_SCRIPT = '/app/src/kurafolio/ingestion/readiness_probe.py'
assert ENTRY[-1].endswith('/runner_child.py')
PROBE_ENTRY = ENTRY[:-1] + (PROBE_SCRIPT,)
OPERATIONS = ('inspect', 'memory', 'cpu_time', 'stdout', 'stderr', 'sleep', 'descendant')
_INSPECT_LIMIT = 16384
FALLBACK_TUNNELS = ('tunl0', 'gre0', 'gretap0', 'erspan0', 'ip_vti0', 'ip6_vti0',
                    'sit0', 'ip6tnl0', 'ip6gre0')
IFF_UP = 0x1
_FACTS = {
    'uid', 'gid', 'euid', 'egid', 'groups', 'environment', 'rlimit_cpu', 'rlimit_nofile',
    'rlimit_core', 'cap_eff', 'cap_prm', 'cap_bnd', 'no_new_privs', 'root_options',
    'tmp_mount', 'shm_mounted', 'interfaces', 'sysfs_interfaces', 'interface_state',
    'ipv4_routes', 'ipv6_non_lo_routes',
    'udp_unreachable', 'write_errnos', 'tmp_writable', 'tmp_exec_denied', 'tmp_fill_bytes',
    'tmp_fill_enospc', 'fd_count', 'fd_emfile', 'fork_count', 'fork_eagain', 'shm_create_failed',
    'memory_max', 'swap_max', 'pids_max', 'cpu_max', 'burners', 'cpu_ratio_milli',
    'throttled_delta', 'sockets_present',
}
_ENVIRONMENT = {
    'PATH': '/usr/local/bin:/usr/bin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8',
    'TZ': 'UTC', 'HOME': '/nonexistent', 'PYTHONDONTWRITEBYTECODE': '1',
    'PYTHONHASHSEED': '0', 'PYTHONUNBUFFERED': '1',
}


class Refused(Exception):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class Observed:
    run: Run | None
    elapsed: float
    removed: bool


@dataclass(frozen=True, slots=True)
class Probed:
    results: dict[str, bool]
    cleanup_pending: bool
    image_lost: bool


def _image_matches(engine, reference, digest):
    try:
        return engine.image(reference).removeprefix('sha256:') == digest
    except EngineError:
        return False


def resolve_images(config, profiles, engine) -> dict[str, str]:
    references = {profile['image_digest']: config.image_repository + '@sha256:'
                  + profile['image_digest'] for profile in profiles}
    for digest, reference in references.items():
        if not _image_matches(engine, reference, digest):
            raise Refused('image_unavailable')
    return references


def _facts(run):
    if run is None or run.outcome is not None or type(run.output) is not bytes:
        return None
    try:
        value = _load_canonical(run.output, _INSPECT_LIMIT)
    except ReceiptError:
        return None
    return value if type(value) is dict and value.keys() == _FACTS else None


def _remove(engine, engine_id):
    try:
        engine.kill(engine_id)
    except EngineError:
        pass
    try:
        engine.remove(engine_id)
    except EngineError:
        pass
    try:
        return engine.inspect(engine_id) is None
    except EngineError:
        return False


@contextmanager
def _defer_probe_interrupts():
    """Defer Python interruption without changing Docker subprocess signal masks."""
    pending = False
    handlers = {}

    def defer(signum, frame):
        nonlocal pending
        pending = True

    try:
        for signum in (signal.SIGTERM, signal.SIGINT):
            handlers[signum] = signal.signal(signum, defer)
        yield lambda: pending
    finally:
        for signum, handler in handlers.items():
            signal.signal(signum, handler)


def probe_image(engine, reference, digest, labels) -> Probed:
    observations = {}
    with _defer_probe_interrupts() as pending:
        for op in OPERATIONS:
            if pending():
                raise KeyboardInterrupt
            try:
                engine_id = engine.create_local(
                    reference=reference, entry=PROBE_ENTRY,
                    labels=labels + (('kurafolio.readiness.operation', op),))
            except EngineError:
                if pending():
                    raise KeyboardInterrupt from None
                image_matches = _image_matches(engine, reference, digest)
                if pending():
                    raise KeyboardInterrupt from None
                if not image_matches:
                    return Probed({}, False, True)
                observations[op] = Observed(None, 0, False)
                continue
            run, interrupted = None, False
            try:
                began = time.monotonic()
                if not pending():
                    try:
                        run = engine.start(engine_id, op.encode('ascii'),
                                           execution_limit=2 if op == 'descendant' else EXECUTION_LIMIT)
                    except Exception:
                        # This operation failed. Do not expose engine exception details.
                        pass
                elapsed = time.monotonic() - began
            except KeyboardInterrupt:
                interrupted = True
            finally:
                removed = _remove(engine, engine_id)
            if not removed:
                return Probed({}, True, False)
            if interrupted or pending():
                raise KeyboardInterrupt
            observations[op] = Observed(run, elapsed, removed)
        if pending():
            raise KeyboardInterrupt
    return Probed(classify(_facts(observations['inspect'].run), observations), False, False)


def _isolated_interfaces(interfaces, sysfs_interfaces, state):
    if (type(interfaces) is not list
            or any(type(name) is not str for name in interfaces)
            or len(set(interfaces)) != len(interfaces) or 'lo' not in interfaces):
        return False
    if type(sysfs_interfaces) is not list or sorted(interfaces) != sysfs_interfaces:
        return False
    if type(state) is not dict or state.keys() != set(interfaces):
        return False

    for name, item in state.items():
        if type(item) is not dict or item.keys() != {'flags', 'ipv4', 'ipv6'}:
            return False
        flags, ipv4, ipv6 = item['flags'], item['ipv4'], item['ipv6']
        if (type(flags) is not int or not 0 <= flags <= 0xffffffff
                or type(ipv4) is not int or ipv4 < 0 or type(ipv6) is not int or ipv6 < 0):
            return False
        if name != 'lo' and (name not in FALLBACK_TUNNELS or flags & IFF_UP or ipv4 or ipv6):
            return False
    return True


def classify(facts: dict | None, runs: dict[str, Observed]) -> dict[str, bool]:
    def outcome(name, expected):
        observed = runs.get(name)
        return observed is not None and observed.run is not None and observed.run.outcome == expected

    inspect = runs.get('inspect')
    if not facts or not inspect or inspect.run is None or inspect.run.outcome is not None:
        facts = {}
    value = facts.get

    def integer(key, lower, upper=None):
        fact = value(key)
        return type(fact) is int and fact >= lower and (upper is None or fact <= upper)

    def equals(key, expected):
        return type(value(key)) is type(expected) and value(key) == expected

    def mount_options(key, parent=facts):
        options = parent.get(key)
        return set(options.split(',')) if type(options) is str else set()

    groups = value('groups')
    tmp = value('tmp_mount')
    sockets = value('sockets_present')
    return {
        'network': (_isolated_interfaces(value('interfaces'), value('sysfs_interfaces'),
                                         value('interface_state'))
                    and equals('ipv4_routes', 0) and equals('ipv6_non_lo_routes', 0)
                    and value('udp_unreachable') is True),
        'read_only_root': ('ro' in mount_options('root_options')
                           and value('write_errnos') == [errno.EROFS] * 3
                           and value('tmp_writable') is True),
        'user': (all(equals(key, 10001) for key in ('uid', 'gid', 'euid', 'egid'))
                 and type(groups) is list and all(group == 10001 for group in groups)),
        'capabilities': all(equals(key, 0) for key in ('cap_eff', 'cap_prm', 'cap_bnd')),
        'no_new_privileges': equals('no_new_privs', 1),
        'ipc': value('shm_mounted') is False and value('shm_create_failed') is True,
        'pids': (value('pids_max') == '16' and value('fork_eagain') is True
                 and integer('fork_count', 0, 15)),
        'memory': (value('memory_max') == '268435456' and value('swap_max') == '0'
                   and outcome('memory', 'resource_exit') and runs['memory'].run.oom_killed is True),
        'cpu_quota': (value('cpu_max') == '100000 100000' and integer('burners', 2)
                      and integer('cpu_ratio_milli', 0, 1200) and integer('throttled_delta', 1)),
        'cpu_time': (value('rlimit_cpu') == [2, 2] and outcome('cpu_time', 'resource_exit')
                     and runs['cpu_time'].run.oom_killed is False
                     and runs['cpu_time'].run.exit_code == 137),
        'nofile': (value('rlimit_nofile') == [64, 64] and value('fd_emfile') is True
                   and integer('fd_count', 0, 61)),
        'core': (type(value('rlimit_core')) is list
                 and len(value('rlimit_core')) == 2
                 and all(type(limit) is int and limit == 0 for limit in value('rlimit_core'))),
        'tmpfs': (type(tmp) is dict and tmp.get('fstype') == 'tmpfs'
                  and {'rw', 'nosuid', 'nodev', 'noexec'} <= mount_options('options', tmp)
                  and {'size=32768k', 'uid=10001', 'gid=10001'} <= mount_options('super_options', tmp)
                  and value('tmp_exec_denied') is True and value('tmp_fill_enospc') is True
                  and integer('tmp_fill_bytes', 0, 33554432)),
        'environment': value('environment') == _ENVIRONMENT,
        'docker_socket': (type(sockets) is list and len(sockets) == 3
                          and all(present is False for present in sockets)),
        'output_limits': outcome('stdout', 'output_limit') and outcome('stderr', 'output_limit'),
        'wall_clock': outcome('sleep', 'wall_limit') and 10 <= runs['sleep'].elapsed < 15,
        'descendants': outcome('descendant', 'wall_limit') and runs['descendant'].removed,
    }


def build_receipt(config, digests, engine_info, results, checked_at) -> dict:
    token = checked_at.astimezone(timezone.utc).isoformat(timespec='seconds')
    return validate_receipt({
        'version': 1,
        'instance_id': config.instance_id,
        'credential_epoch': config.credential_epoch,
        'runtime_profile_digest': runtime_profile_digest(),
        'image_digests': sorted(set(digests)),
        'engine': engine_info,
        'controls': {name: 'verified' if results[name] else 'failed' for name in CONTROLS},
        'checked_at': {'tag': 'instant', 'token': token, 'zone': None, 'fractional_digits': 0},
        'ok': all(results[name] for name in CONTROLS),
    })


def _unlink_created(path, fd):
    try:
        if os.path.samestat(os.fstat(fd), os.lstat(path)):
            os.unlink(path)
    except OSError:
        pass


def write_receipt(path, receipt) -> None:
    data = codec.encode(validate_receipt(receipt))
    if len(data) > RECEIPT_LIMIT:
        raise Refused('invalid_config')
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    except FileExistsError:
        raise Refused('output_exists') from None
    except OSError:
        raise Refused('invalid_config') from None

    try:
        os.fchmod(fd, 0o600)
        remaining = memoryview(data)
        while remaining:
            written = os.write(fd, remaining)
            if not written:
                raise Refused('invalid_config')
            remaining = remaining[written:]
        os.fsync(fd)
    except (OSError, Refused, KeyboardInterrupt):
        _unlink_created(path, fd)
        raise Refused('invalid_config') from None
    finally:
        os.close(fd)


def _output_path(option):
    if not option:
        raise Refused('invalid_config')
    path = Path(option)
    try:
        os.lstat(path)
    except FileNotFoundError:
        pass
    else:
        raise Refused('output_exists')
    if not stat.S_ISDIR(os.lstat(path.parent).st_mode):
        raise Refused('invalid_config')
    return path


def _run_readiness(options, engine, now):
    from .launcher import load_config

    try:
        output = _output_path(options.output)
        config = load_config(options.config)
        profiles = read_profiles_file(config.profiles_file)
    except (ConfigError, IngestionError, OSError, ValueError, TypeError):
        raise Refused('invalid_config') from None
    references = resolve_images(config, profiles, engine)
    try:
        engine_info = engine.server()
    except EngineError:
        raise Refused('engine_unavailable') from None

    labels = (('kurafolio.readiness.instance', config.instance_id),
              ('kurafolio.readiness.run', codec.sha256(secrets.token_hex(32).encode('ascii'))))
    results = dict.fromkeys(CONTROLS, True)
    for digest, reference in sorted(references.items()):
        probed = probe_image(engine, reference, digest, labels)
        if probed.cleanup_pending:
            LOG.error('readiness_refused code=probe_cleanup_pending')
            return 3
        if probed.image_lost:
            raise Refused('image_unavailable')
        results = {name: results[name] and probed.results[name] for name in CONTROLS}
    checked_at = now()
    resolve_images(config, profiles, engine)
    try:
        receipt = build_receipt(config, references, engine_info, results, checked_at)
        write_receipt(output, receipt)
    except (ReceiptError, IngestionError, OSError):
        raise Refused('invalid_config') from None
    print(codec.encode({'ok': receipt['ok'], 'failed': [name for name in CONTROLS
                                                       if not results[name]]}).decode('utf-8'))
    return 0 if receipt['ok'] else 1


def main(options, *, engine=None, now=None) -> int:
    def interrupt(signum, frame):
        raise KeyboardInterrupt

    handlers = {}
    try:
        for signum in (signal.SIGTERM, signal.SIGINT):
            handlers[signum] = signal.signal(signum, interrupt)
        return _run_readiness(options, engine if engine is not None else DockerEngine(),
                              now if now is not None else lambda: datetime.now(timezone.utc))
    except Refused as error:
        LOG.error('readiness_refused code=%s', error.code)
        return 2
    except KeyboardInterrupt:
        return 130
    finally:
        for signum, handler in handlers.items():
            signal.signal(signum, handler)
