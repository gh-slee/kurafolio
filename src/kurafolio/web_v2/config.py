"""Explicit private connection/key files for a single direct PostgreSQL target."""
from dataclasses import dataclass, field
import os
import re
from pathlib import Path
import stat
from urllib.parse import urlsplit


def private_bytes(path,maximum):
    descriptor=None
    try:
        descriptor=os.open(Path(path),os.O_RDONLY|os.O_NOFOLLOW)
        meta=os.fstat(descriptor)
        if not stat.S_ISREG(meta.st_mode) or meta.st_mode&0o077 or meta.st_size>maximum:
            raise ValueError()
        raw=os.read(descriptor,maximum+1)
        if len(raw)>maximum:
            raise ValueError()
        return raw
    except Exception:
        raise ValueError('Invalid private configuration') from None
    finally:
        if descriptor is not None:os.close(descriptor)


def connection_options(config):
    from psycopg.conninfo import conninfo_to_dict
    values=conninfo_to_dict(config.conninfo)
    allowed={'host','hostaddr','port','dbname','user','password','sslmode','sslrootcert','sslcert','sslkey','connect_timeout','application_name'}
    if (not set(values)<=allowed or any(not values.get(k) for k in ['host','port','dbname','user','password','sslmode'])
            or any(',' in values.get(k,'') for k in ['host','hostaddr','port'])
            or not values['port'].isascii() or not values['port'].isdigit() or not 1<=int(values['port'])<=65535
            or values['sslmode'] not in {'disable','allow','prefer','require','verify-ca','verify-full'}):
        raise ValueError('Invalid direct database configuration')
    return values


@dataclass(frozen=True, slots=True)
class HandoffSettings:
    url: str
    peer_dns: str
    instance_id: str
    ca_file: Path = field(repr=False)
    cert_file: Path = field(repr=False)
    key_file: Path = field(repr=False)

    def __post_init__(self):
        from kurafolio.ingestion import codec

        try:
            if (not isinstance(self.url, str)
                    or any(c.isspace() or ord(c) < 32 or 127 <= ord(c) <= 159 for c in self.url)
                    or '?' in self.url or '#' in self.url):
                raise ValueError()
            url = urlsplit(self.url)
            if (url.scheme != 'https' or not url.hostname or url.port is None or not 1 <= url.port <= 65535
                    or not re.fullmatch(r'(?:\[[^\[\]]+\]|[^:\[\]\\]+):[0-9]+', url.netloc)
                    or url.username is not None or url.password is not None or url.path):
                raise ValueError()
            if not isinstance(self.peer_dns, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]{0,252}', self.peer_dns):
                raise ValueError()
            if codec.validate(self.instance_id, 'UUID') != self.instance_id:
                raise ValueError()
            if not all(isinstance(path, Path) for path in (self.ca_file, self.cert_file, self.key_file)):
                raise ValueError()
            self.peer_tls().context()
        except (ValueError, OSError):
            raise ValueError('Invalid explicit identity configuration') from None

    @property
    def host(self) -> str:
        return urlsplit(self.url).hostname

    @property
    def port(self) -> int:
        return urlsplit(self.url).port

    def peer_tls(self):
        from kurafolio.ingestion.runner_client import PeerTLS

        return PeerTLS(self.ca_file, self.cert_file, self.key_file, self.peer_dns, self.instance_id, 'worker')


@dataclass(frozen=True,slots=True)
class Settings:
    identity: object=field(repr=False)
    financial: object=field(repr=False)
    key: bytes=field(repr=False)
    origin: str
    schema_profile: str="identity"
    source_catalog: object=field(default=None,repr=False)

    worker_role: str | None=field(default=None,kw_only=True)
    market_role: str | None=field(default=None,kw_only=True)
    handoff: HandoffSettings | None = field(default=None, kw_only=True, repr=False)

    def __post_init__(self):
        try:
            if self.schema_profile not in {'identity','sources','ingestion'}:
                raise ValueError()
            if self.schema_profile in {'sources','ingestion'}:
                from kurafolio.data_sources.catalog_v1 import validate_catalog
                validate_catalog(self.source_catalog)
            elif self.source_catalog is not None:
                raise ValueError()
            if self.schema_profile == 'ingestion':
                if type(self.worker_role) is not str or not re.fullmatch(r'[a-z][a-z0-9_]{0,62}', self.worker_role):
                    raise ValueError()
                if type(self.market_role) is not str or not re.fullmatch(r'[a-z][a-z0-9_]{0,62}', self.market_role):
                    raise ValueError()
                if self.market_role == self.worker_role:
                    raise ValueError()
            elif self.worker_role is not None or self.market_role is not None:
                raise ValueError()
            if self.handoff is not None and (self.schema_profile != 'ingestion'
                                             or not isinstance(self.handoff, HandoffSettings)):
                raise ValueError()
            if any(name.startswith('PG') and value for name,value in os.environ.items()):
                raise ValueError()
            left=connection_options(self.identity);right=connection_options(self.financial)
            target=lambda d:{k:v for k,v in d.items() if k not in {'user','password','application_name'}}
            if target(left)!=target(right) or left['user']==right['user'] or type(self.key) is not bytes or len(self.key)!=32:
                raise ValueError()
            origin=urlsplit(self.origin)
            if (origin.scheme not in {'http','https'} or not origin.hostname or origin.username or origin.password
                    or origin.path or origin.query or origin.fragment or any(c.isspace() or ord(c)<32 for c in self.origin)
                    or origin.scheme=='http' and origin.hostname not in {'127.0.0.1','localhost','::1'}):
                raise ValueError()
            origin.port
        except Exception:
            raise ValueError('Invalid explicit identity configuration') from None

    @classmethod
    def from_files(cls,identity_file,financial_file,key_file,origin,*,pool_size=5,schema_profile="identity",source_catalog_file=None,worker_role=None,handoff=None,market_role=None):
        from kurafolio.persistence.config import PostgresConfig
        if (schema_profile in {'sources','ingestion'}) != (source_catalog_file is not None):
            raise ValueError('Explicit source catalog/profile required')
        from kurafolio.data_sources.catalog_v1 import read_catalog_file
        catalog=read_catalog_file(source_catalog_file) if source_catalog_file is not None else None
        return cls(PostgresConfig.from_secret_file(identity_file,pool_size=pool_size),
                   PostgresConfig.from_secret_file(financial_file,pool_size=pool_size),private_bytes(key_file,32),origin,schema_profile,catalog,worker_role=worker_role,handoff=handoff,market_role=market_role)

    @property
    def host(self):
        return urlsplit(self.origin).netloc.lower()

    @property
    def secure(self):
        return urlsplit(self.origin).scheme=='https'

    @property
    def cookie_name(self):
        return '__Host-wealth_v2_session' if self.secure else 'wealth_v2_session'
