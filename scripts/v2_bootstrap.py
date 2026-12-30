"""Private one-shot provisioning operations inside the V2 operator image."""

import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
SECRETS = Path("/run/kurafolio")
OPERATOR = SECRETS / "operator"
DATABASE = "kurafolio_v2"
ROLES = ("kf_operator", "kf_runtime", "kf_identity", "kf_worker", "kf_market")
CONFIGS = ("operator", "runtime", "identity", "worker", "market")
CONFIG_DIRECTORIES = ("operator", "api", "api", "worker", "market")
MARKET_REVISIONS = ("0009_market_prices", "0010_import_scale", "0011_competing_streams",
                    "0012_market_fx")
TARGET = "kurafolio.source_builtin:import_registrations"
NAMES = {"bullbitcoin": "Bull Bitcoin orders", "wealthsimple": "Wealthsimple holdings"}
BACKUP_FILES = ("ingestion.dump", "manifest.json", "receipt.json")
BACKUP_ROOT = Path("/var/lib/kurafolio-backups")


def temporary_path(path):
    path = Path(path)
    return path.with_name("." + path.name + ".tmp")


def clear_temporary(path):
    try:
        os.unlink(temporary_path(path))
    except FileNotFoundError:
        pass


def private(path, data, *, unchanged=False):
    path = Path(path)
    temp = temporary_path(path)
    clear_temporary(path)
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temp, path)
        except FileExistsError:
            if not unchanged or read_private(path, len(data)) != data:
                raise
            return
    finally:
        temp.unlink(missing_ok=True)


def owned_secrets_path(path):
    path = Path(path)
    if ".." in path.parts:
        raise ValueError("invalid_private_file")
    try:
        path.relative_to(SECRETS)
    except ValueError:
        raise ValueError("invalid_private_file") from None
    if path == SECRETS:
        raise ValueError("invalid_private_file")
    return path


def read_owned_private(path, maximum):
    path = owned_secrets_path(path)
    clear_temporary(path)
    return read_private(path, maximum)


def read_private(path, maximum):
    path = Path(path)
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_size > maximum):
            raise ValueError("invalid_private_file")
        data = stream.read(maximum + 1)
        if len(data) > maximum:
            raise ValueError("invalid_private_file")
        return data


def json_bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def read_state():
    return json.loads(read_owned_private(OPERATOR / "state.json", 65536))


def replace_private(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def write_state(value):
    replace_private(OPERATOR / "state.json", json_bytes(value))


def init_directories(uid, gid):
    for name in ("api", "worker", "launcher", "operator", "readiness", "postgres", "market"):
        directory = SECRETS / name
        directory.mkdir(mode=0o700)
        os.chown(directory, uid if name == "postgres" else 10001,
                 gid if name == "postgres" else 10001)
    value = secrets.token_urlsafe(32).encode()
    for name, owner, group in (("postgres", uid, gid), ("operator", 10001, 10001)):
        target = SECRETS / name / "bootstrap.secret"
        private(target, value)
        os.chown(target, owner, group)


def market_directory():
    directory = SECRETS / "market"
    try:
        info = os.lstat(directory)
    except FileNotFoundError:
        temporary = SECRETS / ".market.tmp"
        try:
            os.rmdir(temporary)
        except FileNotFoundError:
            pass
        temporary.mkdir(mode=0o700)
        os.chmod(temporary, 0o700)
        os.chown(temporary, 10001, 10001)
        temporary.rename(directory)
        return
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != 10001
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError("market_directory_invalid")


def import_key(key):
    if len(key) != 32:
        raise ValueError("invalid_instance_key")
    for directory in (OPERATOR, SECRETS / "api"):
        private(directory / "instance.key", key)


def init_secrets(settings, *, restore):
    from psycopg.conninfo import make_conninfo

    address = str(ipaddress.IPv4Address(settings["postgres_ip"]))
    for name, role, directory in zip(CONFIGS, ROLES, CONFIG_DIRECTORIES, strict=True):
        credential = secrets.token_urlsafe(32)
        value = make_conninfo(host=address, port=5432, dbname=DATABASE, user=role,
                              sslmode="disable", password=credential)
        private(SECRETS / directory / (name + ".conninfo"), value.encode())
    private(SECRETS / "market/market.json", json_bytes({"provider": "none"}))
    private(SECRETS / "market/refresh.json", json_bytes({}))
    if not restore:
        import_key(secrets.token_bytes(32))
        tls(settings["instance_id"])
        launcher = dict(version=1, instance_id=settings["instance_id"],
                        credential_epoch=settings["credential_epoch"], bind_address="0.0.0.0",
                        bind_port=9444, journal_directory="/var/lib/kurafolio-launcher",
                        profiles_file=str(SECRETS / "launcher/profiles.json"), server_tls=peer(
                            "launcher", "server", "import-worker"))
        private(SECRETS / "launcher/launcher.json", json_bytes(launcher))
    private(OPERATOR / "state.json", json_bytes(dict(
        settings=settings, migrated=False, setup_armed=False, ingestion_installed=False,
        activated=False, quarantined=restore, realm_digest=None, schema_step=None,
        market_provisioned=True)))


def superuser_options(state):
    return dict(host=state["settings"]["postgres_ip"], port=5432, sslmode="disable",
                user="postgres", password=read_owned_private(OPERATOR / "bootstrap.secret", 128).decode(),
                dbname="postgres", connect_timeout=5)


def create_role(connection, role, credential):
    from psycopg import sql
    connection.execute(sql.SQL(
        "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE"
    ).format(sql.Identifier(role), sql.Literal(credential)))


def create_roles():
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict

    state = read_state()
    with psycopg.connect(**superuser_options(state), autocommit=True) as connection:
        for name, role, directory in zip(CONFIGS, ROLES, CONFIG_DIRECTORIES, strict=True):
            credential = conninfo_to_dict(read_owned_private(SECRETS / directory / (name + ".conninfo"), 4096).decode())
            create_role(connection, role, credential["password"])
        connection.execute(sql.SQL("CREATE DATABASE {} OWNER {} ENCODING 'UTF8' TEMPLATE template0").format(
            sql.Identifier(DATABASE), sql.Identifier(ROLES[0])))
        connection.execute(sql.SQL("REVOKE CONNECT, TEMPORARY ON DATABASE {} FROM PUBLIC").format(
            sql.Identifier(DATABASE)))
        if not state["quarantined"]:
            connection.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                sql.Identifier(DATABASE), sql.SQL(", ").join(map(sql.Identifier, ROLES[1:]))))


def market_provision():
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    state = read_state()
    directory = SECRETS / "market"
    for name, value in (("market.json", {"provider": "none"}), ("refresh.json", {})):
        try:
            private(directory / name, json_bytes(value))
        except FileExistsError:
            pass
    role = ROLES[4]
    path = directory / "market.conninfo"

    def check_login(*args, **options):
        try:
            with psycopg.connect(*args, **options) as verified:
                row = verified.execute("SELECT current_user").fetchone()
        except psycopg.OperationalError as error:
            text = str(error)
            if ("password authentication failed for user" in text
                    or "is not permitted to log in" in text):
                raise ValueError("migration_role_required") from None
            raise ValueError("market_login_unavailable") from None
        except Exception:
            raise ValueError("operator_bootstrap_failed") from None
        if not row or row[0] != role:
            raise ValueError("migration_role_required")

    with psycopg.connect(**superuser_options(state), autocommit=True) as connection:
        exists = connection.execute(
            "SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = %s", (role,)).fetchone() is not None
        try:
            credential = conninfo_to_dict(read_owned_private(path, 4096).decode())
        except FileNotFoundError:
            if exists:
                raise ValueError("migration_role_required") from None
            role_secret = secrets.token_urlsafe(32)
            value = make_conninfo(host=state["settings"]["postgres_ip"], port=5432, dbname=DATABASE,
                                  user=role, sslmode="disable", password=role_secret)
            private(path, value.encode())
            credential = conninfo_to_dict(value)
        else:
            role_secret = credential.get("password")
            if not isinstance(role_secret, str) or not role_secret:
                raise ValueError("migration_role_required")
        if not exists:
            create_role(connection, role, role_secret)
        if not state["quarantined"]:
            if credential.get("user") != role or credential.get("dbname") != DATABASE:
                raise ValueError("migration_role_required")
            options = dict(credential)
            options["dbname"] = "postgres"
            options["connect_timeout"] = 5
            check_login(**options)
            connection.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                sql.Identifier(DATABASE), sql.Identifier(role)))
    if not state["quarantined"]:
        stored = read_owned_private(path, 4096).decode()
        check_login(stored, connect_timeout=5)
    write_state(state | {"market_provisioned": True})


def market_config():
    from kurafolio.market.config import MarketSettings, build_quote_service
    from kurafolio.market.contract import DelayClass
    from kurafolio.market.refresh_config import RefreshSettings

    try:
        payload = json.load(sys.stdin)
        if not isinstance(payload, dict) or set(payload) != {"market", "refresh"}:
            raise ValueError()
        texts = {}
        for key, name in (("market", "market.json"), ("refresh", "refresh.json")):
            value = payload[key]
            if value is None:
                value = read_owned_private(SECRETS / "market" / name, 4096).decode()
            elif not isinstance(value, str):
                raise ValueError()
            texts[name] = value
        with tempfile.TemporaryDirectory() as temporary:
            candidates = Path(temporary)
            market_candidate = candidates / "market.json"
            refresh_candidate = candidates / "refresh.json"
            for path, text in ((market_candidate, texts["market.json"]),
                               (refresh_candidate, texts["refresh.json"])):
                private(path, text.encode())
            market_settings = MarketSettings.from_file(market_candidate)
            service = build_quote_service(market_settings)
            provider = service.provider
            delay_class = (getattr(provider, "delay_class", DelayClass.REAL_TIME)
                           if provider is not None else DelayClass.REAL_TIME)
            RefreshSettings.from_file(refresh_candidate, delay_class=delay_class)
            for key, name in (("market", "market.json"), ("refresh", "refresh.json")):
                if payload[key] is not None:
                    replace_private(SECRETS / "market" / name, texts[name].encode())
    except Exception:
        raise ValueError("invalid_config") from None


def readiness_clear():
    directory = SECRETS / "readiness"
    try:
        info = os.lstat(directory)
    except FileNotFoundError:
        raise ValueError("readiness_receipt_invalid") from None
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError("readiness_receipt_invalid")
    receipt = directory / "receipt.json"
    try:
        info = os.lstat(receipt)
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError("readiness_receipt_invalid")
    os.unlink(receipt)


def peer(service, name, dns):
    directory = SECRETS / service
    return dict(ca_file=str(directory / "ca.crt"), cert_file=str(directory / (name + ".crt")),
                key_file=str(directory / (name + ".key")), peer_dns=dns)


def tls(instance_id):
    def run(work, *args):
        subprocess.run(["openssl", *args], cwd=work, check=True,
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    with tempfile.TemporaryDirectory() as work:
        directory = Path(work)
        run(work, "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
            "-noenc", "-sha256", "-days", "825", "-subj", "/CN=Kurafolio V2",
            "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign", "-keyout", "ca.key", "-out", "ca.crt")
        for serial, (service, name, dns, role, purpose) in enumerate((
            ("api", "client", "api", "api", "clientAuth"),
            ("worker", "server", "import-worker", "worker", "serverAuth"),
            ("worker", "client", "import-worker", "worker", "clientAuth"),
            ("launcher", "server", "import-launcher", "launcher", "serverAuth"),
        ), 1):
            run(work, "req", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                "-noenc", "-sha256", "-subj", "/CN=" + dns, "-keyout", "leaf.key", "-out", "leaf.csr")
            (directory / "extensions").write_text(
                "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature\n"
                f"extendedKeyUsage={purpose}\nsubjectAltName=DNS:{dns},"
                f"URI:urn:wealth-ledger:instance:{instance_id}:peer:{role}\n", encoding="ascii")
            run(work, "x509", "-req", "-in", "leaf.csr", "-CA", "ca.crt", "-CAkey", "ca.key",
                "-set_serial", str(serial), "-days", "825", "-sha256", "-extfile", "extensions",
                "-out", "leaf.crt")
            private(SECRETS / service / "ca.crt", (directory / "ca.crt").read_bytes(), unchanged=True)
            for suffix in ("key", "crt"):
                private(SECRETS / service / (name + "." + suffix), (directory / ("leaf." + suffix)).read_bytes())


def proof_inputs(manifest, child_id, root=ROOT):
    from kurafolio.data_sources.catalog_v1 import validate_catalog
    from kurafolio.data_sources.compatibility_v1 import import_descriptors
    from kurafolio.data_sources.contract_v1 import (
        Availability, CatalogSnapshot, Definition, canonical, installation_id, primitive,
    )
    from kurafolio.ingestion import codec
    from kurafolio.ingestion.activation_inputs import wrapper_catalog

    if not re.fullmatch(r"sha256:[a-f0-9]{64}", child_id):
        raise ValueError("invalid_child_id")
    root = root.resolve()
    file_hashes = json.loads(manifest.read_bytes())["files"]
    files = []
    for name, expected in sorted(file_hashes.items()):
        if not name.startswith("src/kurafolio/"):
            continue
        path = root / name
        if (".." in Path(name).parts or not path.resolve().is_relative_to(root / "src/kurafolio")
                or path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != expected):
            raise ValueError("invalid_context_manifest")
        files.append(dict(path=name[4:], sha256=expected))
    metadata = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    digest = child_id.removeprefix("sha256:")
    artifact = canonical(dict(format="source-content-v1", package_distribution=metadata["name"],
                              package_version=metadata["version"], files=files, entry_points=[
                                  dict(name=name, target=TARGET) for name in
                                  ("wealthsimple.holdings", "bullbitcoin.orders")]))
    descriptors = tuple(sorted(import_descriptors(
        package_distribution=metadata["name"], package_version=metadata["version"],
        artifact_sha256=hashlib.sha256(artifact).hexdigest(), execution_image_digest=digest,
        entry_point_target=TARGET), key=installation_id))
    catalog = validate_catalog(CatalogSnapshot(
        1, "1", tuple(Definition(name, name, title, "Kurafolio built-in", None)
                      for name, title in sorted(NAMES.items())), descriptors,
        tuple(Availability(installation_id(item), "ACTIVE", "1") for item in descriptors)))
    profiles = []
    for item in descriptors:
        profile = dict(version=1, installation_id=installation_id(item), image_digest=digest,
                       distribution=item.package_distribution, entry_point=item.entry_point_target,
                       format_versions=list(item.format_versions), projection="parser2-minimal-v1",
                       identity_policy=("provider_scoped_stable" if item.provider_id == "bullbitcoin"
                                        else "snapshot_semantic"),
                       wrapper_sha256=file_hashes["src/kurafolio/ingestion/runner_child.py"])
        profiles.append(codec.validate(profile | {"profile_digest": codec.digest(profile)}, "WrapperProfile"))
    profiles_bytes, _ = wrapper_catalog(profiles)
    proof = canonical(dict(format="source-proof-input-v1", installations=[
        dict(installation_id=installation_id(item), artifact_file="source-content.json", image_root="/app/src")
        for item in descriptors]))
    return artifact, catalog, canonical(primitive(catalog)), profiles_bytes, proof


def prepare_proof(manifest):
    from kurafolio.data_sources.catalog_v1 import verify_installation

    artifact, catalog, catalog_bytes, profiles, proof = proof_inputs(
        manifest, read_state()["settings"]["images"]["child"]["id"])
    for item in catalog.installations:
        verify_installation(item, artifact, image_root="/app/src")
    for name, data in (("source-content.json", artifact), ("source-catalog.json", catalog_bytes),
                       ("profiles.json", profiles), ("source-proof.json", proof)):
        private(OPERATOR / name, data, unchanged=True)


def publish_catalog():
    for name, readers in (("source-catalog.json", ("api", "worker")), ("profiles.json", ("worker", "launcher"))):
        value = read_owned_private(OPERATOR / name, 4 * 1024 * 1024)
        for reader in readers:
            private(SECRETS / reader / name, value, unchanged=True)


def realm():
    import psycopg
    from kurafolio.persistence.identity_schema import realm as realm_sql

    with psycopg.connect(read_owned_private(OPERATOR / "operator.conninfo", 4096).decode()) as connection:
        return connection.execute(
            "SELECT pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1("
            + realm_sql() + ")), 'hex') FROM wl_pg.instance_state AS st WHERE id=1"
        ).fetchone()[0]


def revision():
    import psycopg

    with psycopg.connect(read_owned_private(OPERATOR / "operator.conninfo", 4096).decode()) as connection:
        connection.read_only = True
        rows = connection.execute("SELECT version_num FROM wl_pg.alembic_version").fetchmany(2)
        if len(rows) != 1 or not isinstance(rows[0][0], str):
            raise ValueError("Unexpected schema revision result.")
        return rows[0][0]


def prepare_worker():
    state = read_state()
    settings = state["settings"]
    observed = realm()
    if state["realm_digest"] not in (None, observed):
        raise ValueError("realm_mismatch")
    config = dict(version=1, instance_id=settings["instance_id"], worker_id=settings["worker_id"],
                  credential_epoch=settings["credential_epoch"], realm_digest=observed,
                  database=dict(secret_file=str(SECRETS / "worker/worker.conninfo"), pool_size=2),
                  api_tls=peer("worker", "server", "api"),
                  launcher_tls=peer("worker", "client", "import-launcher"), launcher_host="import-launcher",
                  launcher_port=9444, bind_address="0.0.0.0", bind_port=9443,
                  journal_directory="/var/lib/kurafolio-worker", catalog_file=str(SECRETS / "worker/source-catalog.json"),
                  profiles_file=str(SECRETS / "worker/profiles.json"))
    path = SECRETS / "worker/worker.json"
    data = json_bytes(config)
    try:
        existing = read_owned_private(path, len(data))
    except FileNotFoundError:
        private(path, data, unchanged=True)
    else:
        if existing == data:
            pass
        elif data.startswith(existing):
            replace_private(path, data)
        else:
            private(path, data, unchanged=True)
    write_state(state | {"realm_digest": observed})


def verify_key():
    import psycopg
    import hmac

    expected = hashlib.sha256(read_owned_private(OPERATOR / "instance.key", 32)).hexdigest()
    with psycopg.connect(read_owned_private(OPERATOR / "operator.conninfo", 4096).decode()) as connection:
        actual = connection.execute("SELECT key_digest FROM wl_identity.instance_auth_state WHERE id=1").fetchone()[0]
    if not hmac.compare_digest(expected, actual):
        raise ValueError("restore_key_mismatch")


def web_command(*parts):
    from kurafolio.web_v2.__main__ import parser
    from kurafolio.web_v2.operator import execute_command

    args = parser().parse_args([*parts, "--secret-file", str(OPERATOR / "operator.conninfo")])
    return execute_command(args)


def migrate_proven_sources(manifest):
    prepare_proof(manifest)
    catalog_flags = ("--source-catalog-file", str(OPERATOR / "source-catalog.json"),
                     "--source-proof-file", str(OPERATOR / "source-proof.json"),
                     "--key-file", str(OPERATOR / "instance.key"), "--identity-role", ROLES[2],
                     "--runtime-role", ROLES[1])
    web_command("operator", "migrate-sources", *catalog_flags)


def arm():
    with tempfile.TemporaryDirectory() as temporary:
        output = Path(temporary) / "setup-token"
        web_command("setup", "arm", "--schema-profile", "sources", "--output", str(output))
        token = read_private(output, 256).decode().strip()
        if not re.fullmatch(r"[A-Za-z0-9_-]+", token):
            raise ValueError("invalid_setup_token")
        return token


def pack_backup(directory, destination):
    with tarfile.open(fileobj=destination, mode="w|") as archive:
        for name in BACKUP_FILES:
            fd = os.open(directory / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as member:
                info = os.fstat(member.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    raise ValueError("invalid_backup")
                header = tarfile.TarInfo(name)
                header.size = info.st_size
                header.mode = 0o600
                archive.addfile(header, member)


def unpack_backup(source, directory):
    import shutil
    seen = set()
    with tarfile.open(fileobj=source, mode="r|") as archive:
        for member in archive:
            if member.name not in BACKUP_FILES or member.name in seen or not member.isreg():
                raise ValueError("invalid_backup")
            if member.name == "receipt.json" and member.size > 256:
                raise ValueError("invalid_backup")
            fd = os.open(directory / member.name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as output, archive.extractfile(member) as data:
                shutil.copyfileobj(data, output)
            seen.add(member.name)
    if seen != set(BACKUP_FILES):
        raise ValueError("invalid_backup")


def backup_receipt(directory):
    encoded = read_private(directory / "receipt.json", 256)
    receipt = json.loads(encoded)
    value = receipt.get("manifest_sha256")
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{64}", value):
        raise ValueError("invalid_backup")
    if value != hashlib.sha256(read_private(directory / "manifest.json", 1048576)).hexdigest():
        raise ValueError("backup_manifest_mismatch")
    return value


def backup_arguments(directory, revision):
    arguments = ["--runtime-role", ROLES[1], "--identity-role", ROLES[2], "--worker-role", ROLES[3],
                 "--backup-directory", str(directory)]
    if revision in MARKET_REVISIONS:
        arguments += ["--market-role", ROLES[4]]
    return tuple(arguments)


def backup_stream():
    with tempfile.TemporaryDirectory(dir=BACKUP_ROOT) as temporary:
        directory = Path(temporary)
        receipt = web_command("operator", "backup-ingestion", *backup_arguments(directory, revision()))
        private(directory / "receipt.json", json_bytes(receipt))
        pack_backup(directory, sys.stdout.buffer)


def restore_stream():
    with tempfile.TemporaryDirectory(dir=BACKUP_ROOT) as temporary:
        directory = Path(temporary)
        unpack_backup(sys.stdin.buffer, directory)
        digest = backup_receipt(directory)
        manifest = json.loads(read_private(directory / "manifest.json", 1048576))
        if not isinstance(manifest, dict) or not isinstance(manifest.get("revision"), str):
            raise ValueError("invalid_backup")
        result = web_command("operator", "restore-ingestion",
                             *backup_arguments(directory, manifest["revision"]),
                             "--manifest-sha256", digest)
        verify_key()
        print(json.dumps(result))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("directories", "secrets", "roles", "proof", "catalog", "profiles",
                                            "realm", "tls", "state", "set-state", "worker",
                                            "export-key", "import-key", "verify-key", "arm", "migrate-proven",
                                            "backup-stream", "restore-stream", "revision",
                                            "market-directory", "market-provision", "market-config",
                                            "readiness-clear"))
    parser.add_argument("--pg-uid", type=int)
    parser.add_argument("--pg-gid", type=int)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--restore", action="store_true")
    args = parser.parse_args(argv)
    try:
        match args.command:
            case "directories":
                init_directories(args.pg_uid, args.pg_gid)
            case "secrets":
                init_secrets(json.load(sys.stdin), restore=args.restore)
            case "roles":
                create_roles()
            case "proof":
                prepare_proof(args.manifest)
            case "migrate-proven":
                migrate_proven_sources(args.manifest)
            case "catalog" | "profiles":
                publish_catalog()
            case "realm":
                print(json.dumps({"realm_digest": realm()}))
            case "revision":
                print(json.dumps({"schema_revision": revision()}))
            case "tls":
                tls(read_state()["settings"]["instance_id"])
            case "state":
                print(json.dumps(read_state()))
            case "set-state":
                write_state(read_state() | json.load(sys.stdin))
            case "worker":
                prepare_worker()
            case "export-key":
                sys.stdout.buffer.write(read_owned_private(OPERATOR / "instance.key", 32))
            case "import-key":
                import_key(sys.stdin.buffer.read(33))
            case "verify-key":
                verify_key()
            case "arm":
                print(json.dumps({"token": arm()}))
            case "backup-stream":
                backup_stream()
            case "restore-stream":
                restore_stream()
            case "market-directory":
                market_directory()
            case "market-provision":
                market_provision()
            case "market-config":
                market_config()
            case "readiness-clear":
                readiness_clear()
    except Exception as error:
        code = "operator_bootstrap_failed" if args.command == "revision" else str(error)
        if code not in {"invalid_instance_key", "realm_mismatch", "restore_key_mismatch",
                        "schema_unsupported", "invalid_config", "restore_required", "setup_required",
                        "migration_role_required", "market_login_unavailable",
                        "readiness_receipt_invalid"}:
            code = "operator_bootstrap_failed"
        print(code, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
