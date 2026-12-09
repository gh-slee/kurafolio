"""Validate trusted operator activation inputs without opening a database."""
import hashlib
import re

from . import codec
from .contracts import IngestionError
from .runtime_profile import (CONTROLS, RECEIPT_MAX_AGE_SECONDS, ReceiptError,
                              read_receipt, runtime_profile_digest)
from .worker_config import ConfigError, read_profiles_file

_NIL_UUID = '00000000-0000-0000-0000-000000000000'


def wrapper_catalog(profiles):
    digests = set()
    pairs = set()
    for profile in profiles:
        digest = profile['profile_digest']
        formats = {(profile['installation_id'], version) for version in profile['format_versions']}
        if digest in digests or pairs & formats:
            raise IngestionError('invalid_config')
        digests.add(digest)
        pairs.update(formats)
    raw = codec.encode(sorted(profiles, key=lambda p: (p['installation_id'], p['profile_digest'])))
    assert len(raw) <= 4194304
    return raw, codec.sha256(raw)


def worker_peer_identity(instance_id):
    try:
        codec.validate(instance_id, 'UUID')
    except IngestionError:
        raise IngestionError('invalid_input') from None
    return f'urn:wealth-ledger:instance:{instance_id}:peer:worker'


def check_worker(worker_id, credential_epoch):
    try:
        codec.validate(worker_id, 'UUID')
    except IngestionError:
        raise IngestionError('invalid_input') from None
    if (worker_id == _NIL_UUID or not isinstance(credential_epoch, str)
            or not re.fullmatch(r'[1-9][0-9]{0,17}', credential_epoch)):
        raise IngestionError('invalid_input')


def check_receipt(receipt, *, instance_id, credential_epoch, image_digests):
    if (receipt['ok'] is not True
            or any(receipt['controls'].get(control) != 'verified' for control in CONTROLS)
            or receipt['instance_id'] != instance_id
            or receipt['credential_epoch'] != credential_epoch
            or receipt['runtime_profile_digest'] != runtime_profile_digest()
            or not set(image_digests).issubset(receipt['image_digests'])):
        raise IngestionError('native_readiness_failed')


def read_activation_inputs(args, private_bytes):
    try:
        profiles = read_profiles_file(args.wrapper_profiles_file)
    except (ConfigError, IngestionError):
        raise IngestionError('invalid_config') from None
    catalog_bytes, catalog_digest = wrapper_catalog(profiles)
    runtime_digest = runtime_profile_digest()
    peer_identity = worker_peer_identity(args.instance_id)
    check_worker(args.worker_id, args.credential_epoch)
    try:
        key = private_bytes(args.key_file, 32)
    except ValueError:
        raise IngestionError('invalid_config') from None
    if len(key) != 32:
        raise IngestionError('invalid_config')
    key_digest = hashlib.sha256(key).hexdigest()
    try:
        receipt = read_receipt(args.native_readiness_file)
    except ReceiptError:
        raise IngestionError('native_readiness_failed') from None
    check_receipt(receipt, instance_id=args.instance_id, credential_epoch=args.credential_epoch,
                  image_digests={p['image_digest'] for p in profiles})
    return dict(key_digest=key_digest, catalog_bytes=catalog_bytes, catalog_digest=catalog_digest,
                runtime_digest=runtime_digest, installation_ids={p['installation_id'] for p in profiles},
                worker_id=args.worker_id, peer_identity=peer_identity,
                credential_epoch=int(args.credential_epoch), readiness=receipt)
