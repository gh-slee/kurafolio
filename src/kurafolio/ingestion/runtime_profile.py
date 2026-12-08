"""The launcher runtime profile and its content-free readiness receipt."""
from __future__ import annotations

import json
import os
import re
import stat

from . import codec
from .contracts import IngestionError
from .launcher_engine import (ENTRY, ENVIRONMENT, EXECUTION_LIMIT, JOIN_TIMEOUT,
                              PROFILE, REAP_TIMEOUT, REMOVE_TIMEOUT, SETUP_TIMEOUT)

RUNTIME_PROFILE = {
    'version': 1,
    'profile': list(PROFILE),
    'environment': list(ENVIRONMENT),
    'entry': list(ENTRY),
    'limits': {
        'setup_seconds': SETUP_TIMEOUT, 'execution_seconds': EXECUTION_LIMIT,
        'reap_seconds': REAP_TIMEOUT, 'join_seconds': JOIN_TIMEOUT,
        'remove_seconds': REMOVE_TIMEOUT,
    },
}
CONTROLS = ('network', 'read_only_root', 'user', 'capabilities', 'no_new_privileges',
            'ipc', 'pids', 'memory', 'cpu_quota', 'cpu_time', 'nofile', 'core', 'tmpfs',
            'environment', 'docker_socket', 'output_limits', 'wall_clock', 'descendants')
RECEIPT_MAX_AGE_SECONDS = 3600
RECEIPT_LIMIT = 65536
RECEIPT_KEYS = frozenset({'version', 'instance_id', 'credential_epoch', 'runtime_profile_digest',
                          'image_digests', 'engine', 'controls', 'checked_at', 'ok'})
_DIGEST = re.compile(r'[0-9a-f]{64}')
_ENGINE_VERSION = re.compile(r'[0-9]+\.[0-9]+\.[0-9]+([-+~][0-9A-Za-z.]{1,32})?')
_EPOCH = re.compile(r'(0|[1-9][0-9]{0,18})')


class ReceiptError(ValueError):
    def __init__(self):
        super().__init__('invalid_receipt')


def runtime_profile_digest() -> str:
    return codec.digest(RUNTIME_PROFILE)


def _matches(value, pattern):
    return type(value) is str and pattern.fullmatch(value) is not None


def validate_receipt(value) -> dict:
    if type(value) is not dict or value.keys() != RECEIPT_KEYS:
        raise ReceiptError()
    if type(value['version']) is not int or value['version'] != 1:
        raise ReceiptError()
    if (not _matches(value['credential_epoch'], _EPOCH)
            or not _matches(value['runtime_profile_digest'], _DIGEST)):
        raise ReceiptError()

    images = value['image_digests']
    if (type(images) is not list or not images
            or not all(_matches(image, _DIGEST) for image in images)
            or any(left >= right for left, right in zip(images, images[1:]))):
        raise ReceiptError()

    engine = value['engine']
    if (type(engine) is not dict or engine.keys() != {'version', 'os', 'architecture'}
            or not _matches(engine['version'], _ENGINE_VERSION)
            or engine['os'] != 'linux' or engine['architecture'] not in ('amd64', 'arm64')):
        raise ReceiptError()

    controls = value['controls']
    if (type(controls) is not dict or controls.keys() != set(CONTROLS)
            or any(state not in ('verified', 'failed') for state in controls.values())
            or type(value['ok']) is not bool
            or value['ok'] != all(state == 'verified' for state in controls.values())):
        raise ReceiptError()
    try:
        codec.validate(value['instance_id'], 'UUID')
        instant = codec.validate(value['checked_at'], 'Instant')
    except IngestionError:
        raise ReceiptError() from None
    if instant['tag'] != 'instant':
        raise ReceiptError()
    return value


def _load_canonical(data: bytes, limit: int):
    """Read closed-form canonical JSON before the caller checks the shape."""
    if not 0 < len(data) <= limit:
        raise ReceiptError()

    def pairs(items):
        result = {}
        for key, item in items:
            if key in result:
                raise ReceiptError()
            result[key] = item
        return result

    def reject_number(_):
        raise ReceiptError()

    try:
        value = json.loads(data.decode('utf-8'), object_pairs_hook=pairs,
                           parse_float=reject_number, parse_constant=reject_number)
        if codec.encode(value) != data:
            raise ReceiptError()
        return value
    except (UnicodeError, ValueError, RecursionError, IngestionError):
        raise ReceiptError() from None


def _receipt_file(info):
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= RECEIPT_LIMIT


def read_receipt(path) -> dict:
    try:
        before = os.lstat(path)
        if not _receipt_file(before):
            raise ReceiptError()
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            opened = os.fstat(stream.fileno())
            if not _receipt_file(opened) or not os.path.samestat(before, opened):
                raise ReceiptError()
            data = stream.read(RECEIPT_LIMIT + 1)
        return validate_receipt(_load_canonical(data, RECEIPT_LIMIT))
    except (OSError, ValueError, TypeError, IngestionError):
        raise ReceiptError() from None
