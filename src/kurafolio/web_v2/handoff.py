"""Send one bounded upload frame to the configured, verified worker."""
from __future__ import annotations

import http.client
import io
import json
import re
import socket
import ssl
import time

from kurafolio.ingestion import codec
from kurafolio.ingestion.contracts import ERROR_STATUS, IngestionError
from kurafolio.persistence.identity import IdentityError

from .auth import RequestError
from .config import HandoffSettings

CONNECT_SECONDS = 5.0   # TCP connect and TLS handshake, each
IDLE_SECONDS = 5.0      # one send chunk with no progress
TOTAL_SECONDS = 20.0    # whole hand-off, from the start of the connection
MAX_RESPONSE = 16384
CHUNK_BYTES = 65536     # same chunk size the worker reads (handoff_server.py:151)
PASS_THROUGH = frozenset({'import_reupload_required', 'import_expired', 'import_stale',
                          'session_changed', 'credentials_changed'})

# Bound nesting before the JSON decoder; only an object with one string key
# and one string value can pass the refusal mapping.
_JSON_STRING = rb'"(?:[^"\\\x00-\x1f]|\\.)*"'
_REFUSAL = re.compile(rb'\s*\{\s*' + _JSON_STRING + rb'\s*:\s*' + _JSON_STRING + rb'\s*\}\s*')


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError()
    return remaining


def _timeout(deadline, cap):
    return min(cap, _remaining(deadline))


def _send(sock, data, deadline):
    view = memoryview(data)
    for offset in range(0, len(view), CHUNK_BYTES):
        sock.settimeout(_timeout(deadline, IDLE_SECONDS))
        sock.sendall(view[offset:offset + CHUNK_BYTES])
    _remaining(deadline)


class _DeadlineReader(io.RawIOBase):
    def __init__(self, sock, deadline):
        self.sock = sock
        self.deadline = deadline

    def readable(self):
        return True

    def readinto(self, buffer):
        self.sock.settimeout(_remaining(self.deadline))
        return self.sock.recv_into(buffer)

    def makefile(self, mode):
        # HTTPResponse bounds each read, including buffered header reads,
        # by the remaining handoff budget only.
        return io.BufferedReader(self)


def post_handoff(settings: HandoffSettings, metadata: dict, frame: bytes) -> dict:
    """Send one frame; return the validated HandoffAck or a stable error."""
    from .api import unique_object

    deadline = time.monotonic() + TOTAL_SECONDS
    sock = wrapped = None
    try:
        tls = settings.peer_tls()
        context = tls.context()
        sock = socket.create_connection((settings.host, settings.port),
                                        timeout=_timeout(deadline, CONNECT_SECONDS))
        wrapped = context.wrap_socket(sock, server_hostname=settings.peer_dns,
                                      do_handshake_on_connect=False)
        wrapped.settimeout(_timeout(deadline, CONNECT_SECONDS))
        wrapped.do_handshake()
        tls.verify_peer(wrapped)

        head = ('POST /internal/v1/handoffs HTTP/1.1\r\n'
                f'Host: {settings.peer_dns}\r\n'
                'Content-Type: application/octet-stream\r\n'
                f'Content-Length: {len(frame)}\r\n\r\n').encode('ascii')
        _send(wrapped, head, deadline)
        _send(wrapped, frame, deadline)

        with http.client.HTTPResponse(_DeadlineReader(wrapped, deadline)) as response:
            response.begin()
            lengths = response.headers.get_all('Content-Length', [])
            if (len(lengths) != 1 or not re.fullmatch(r'[0-9]+', lengths[0])
                    or response.headers.get_all('Transfer-Encoding')):
                raise ValueError()
            length = int(lengths[0])
            if length > MAX_RESPONSE:
                raise ValueError()
            # The private worker closes after its response. Read one extra byte
            # so a mismatched wire length is rejected rather than truncated.
            body = response.fp.read(length + 1)
            if len(body) != length:
                raise ValueError()
            _remaining(deadline)
            status = response.status
        if status == 202:
            ack = codec.decode(body, 'HandoffAck', limit=MAX_RESPONSE)
            if any(ack[key] != metadata[key] for key in ('job_id', 'member_id', 'fence')):
                raise ValueError()
            if ack['outcome'] == 'reupload_required':
                raise RequestError('import_reupload_required', 409)
            if ack['outcome'] in {'owned', 'already_owned', 'stage_already_admitted'}:
                return ack
        elif _REFUSAL.fullmatch(body):
            code = json.loads(body, object_pairs_hook=unique_object).get('code')
            if code in PASS_THROUGH and status == ERROR_STATUS[code]:
                if code in {'session_changed', 'credentials_changed'}:
                    raise IdentityError(code)
                raise RequestError(code, ERROR_STATUS[code])
    except (OSError, ssl.SSLError, http.client.HTTPException, ValueError, IngestionError, TimeoutError):
        raise RequestError('import_runner_unavailable', 503) from None
    finally:
        if wrapped is not None:
            wrapped.close()
        if sock is not None:
            sock.close()
    raise RequestError('import_runner_unavailable', 503)
