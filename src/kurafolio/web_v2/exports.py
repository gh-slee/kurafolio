"""In-memory on-demand V2 export jobs and their routes."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import logging
from pathlib import Path
import tempfile
from threading import Lock
import uuid

from kurafolio.analysis_export.render import FORMATS, render_export
from kurafolio.projection.references import utc_now
from .auth import RequestError
from . import schemas

LOGGER = logging.getLogger(__name__)


def _timestamp(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


@dataclass
class _Job:
    id: str
    owner: tuple
    calculation_id: str
    format: str
    currency: str
    locale: str
    valuation_time: str
    created_at: datetime
    status: str = 'queued'
    finished_at: datetime | None = None
    expires_at: datetime | None = None
    attempt: int = 1
    error_code: str | None = None
    file: object | None = None


class ExportService:
    """Bounded in-memory job registry rendered by one worker thread."""

    def __init__(self, analysis_of, *, clock=utc_now, renderer=render_export,
                 max_pending=8, max_pending_per_owner=2, files_per_owner=4,
                 max_bytes=256 * 1024 * 1024, retention_seconds=900):
        self._analysis_of = analysis_of
        self._clock = clock
        self._renderer = renderer
        self._max_pending = max_pending
        self._max_pending_per_owner = max_pending_per_owner
        self._files_per_owner = files_per_owner
        self._max_bytes = max_bytes
        self._retention_seconds = retention_seconds
        self._lock = Lock()
        self._jobs: dict[str, _Job] = {}
        self._executor: ThreadPoolExecutor | None = None
        self._closed = False

    @staticmethod
    def _owner_key(principal):
        context = principal.context
        return (principal.user_id, context.tenant_id, context.portfolio_id)

    def _drop_expired_locked(self) -> None:
        now = self._clock()
        expired = [
            job.id for job in self._jobs.values()
            if job.status in ('succeeded', 'failed')
            and job.expires_at is not None and now >= job.expires_at
        ]
        for job_id in expired:
            self._jobs.pop(job_id, None)

    def _find_job_locked(self, owner, key):
        for job in self._jobs.values():
            if (job.owner == owner
                    and (job.calculation_id, job.format, job.currency, job.locale) == key):
                return job
        return None

    def _pending_locked(self):
        return [job for job in self._jobs.values() if job.status in ('queued', 'running')]

    def _check_limits_locked(self, owner) -> None:
        pending = self._pending_locked()
        if (sum(job.owner == owner for job in pending) >= self._max_pending_per_owner
                or len(pending) >= self._max_pending):
            raise RequestError('export_busy', 429)

    def _remove_job_locked(self, job: _Job) -> None:
        self._jobs.pop(job.id, None)

    def _enforce_limits_locked(self, owner) -> None:
        owned = sorted(
            (job for job in self._jobs.values()
             if job.owner == owner and job.status == 'succeeded' and job.file is not None),
            key=lambda job: (job.finished_at or job.created_at, job.id))
        while len(owned) > self._files_per_owner:
            victim = owned.pop(0)
            self._remove_job_locked(victim)
        finished = sorted(
            (job for job in self._jobs.values()
             if job.status == 'succeeded' and job.file is not None),
            key=lambda job: (job.finished_at or job.created_at, job.id))
        total = sum(len(job.file.data) for job in finished)
        while total > self._max_bytes and finished:
            victim = finished.pop(0)
            total -= len(victim.file.data)
            self._remove_job_locked(victim)

    def _job_dict_locked(self, job: _Job) -> dict:
        file = None
        if job.file is not None:
            file = {
                'name': job.file.name,
                'media_type': job.file.media_type,
                'bytes': len(job.file.data),
                'sha256': job.file.sha256,
            }
        return {
            'id': job.id,
            'status': job.status,
            'calculation_id': job.calculation_id,
            'format': job.format,
            'currency': job.currency,
            'locale': job.locale,
            'valuation_time': job.valuation_time,
            'created_at': _timestamp(job.created_at),
            'finished_at': _timestamp(job.finished_at) if job.finished_at is not None else None,
            'expires_at': _timestamp(job.expires_at) if job.expires_at is not None else None,
            'attempt': job.attempt,
            'error_code': job.error_code,
            'file': file,
        }

    def _start_locked(self, job_id, documents, fmt, locale) -> None:
        if self._executor is None:
            self._executor = ThreadPoolExecutor(max_workers=1,
                                                thread_name_prefix='kurafolio-export')
        self._executor.submit(self._run, job_id, documents, fmt, locale)

    def submit(self, principal, request: dict) -> dict:
        calculation_id = request['calculation_id']
        fmt = request['format']
        currency = request['currency']
        locale = request['locale']
        pin = self._analysis_of().pin(principal, calculation_id)
        if pin is None:
            raise RequestError('export_calculation_expired', 409)
        if pin.currency != currency:
            raise RequestError('invalid_input', 422)
        owner = self._owner_key(principal)
        key = (calculation_id, fmt, currency, locale)
        with self._lock:
            if self._closed:
                raise RequestError('instance_not_ready', 503)
            self._drop_expired_locked()
            existing = self._find_job_locked(owner, key)
            if existing is not None:
                if existing.status in ('queued', 'running', 'succeeded'):
                    return self._job_dict_locked(existing)
                if existing.status == 'failed' and existing.attempt >= 3:
                    return self._job_dict_locked(existing)
            else:
                self._check_limits_locked(owner)
        documents = self._analysis_of().pinned_documents(principal, pin)
        with self._lock:
            if self._closed:
                raise RequestError('instance_not_ready', 503)
            self._drop_expired_locked()
            existing = self._find_job_locked(owner, key)
            if existing is not None:
                if existing.status in ('queued', 'running', 'succeeded'):
                    return self._job_dict_locked(existing)
                if existing.status == 'failed' and existing.attempt >= 3:
                    return self._job_dict_locked(existing)
                self._check_limits_locked(owner)
                existing.status = 'queued'
                existing.attempt += 1
                existing.finished_at = None
                existing.expires_at = None
                existing.error_code = None
                existing.file = None
                job = existing
            else:
                self._check_limits_locked(owner)
                job = _Job(
                    id=str(uuid.uuid4()), owner=owner, calculation_id=calculation_id,
                    format=fmt, currency=currency, locale=locale,
                    valuation_time=_timestamp(pin.snapshot.valuation_time),
                    created_at=self._clock())
                self._jobs[job.id] = job
            self._start_locked(job.id, documents, fmt, locale)
            return self._job_dict_locked(job)

    def _run(self, job_id, documents, fmt, locale) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.status = 'running'
        try:
            with tempfile.TemporaryDirectory(prefix='kurafolio-export-') as directory:
                rendered = self._renderer(documents, fmt, locale, Path(directory))
            documents = None
        except Exception:
            LOGGER.warning('export_render_failed %s', job_id)
            with self._lock:
                job = self._jobs.get(job_id)
                if job is None:
                    return
                now = self._clock()
                job.status = 'failed'
                job.error_code = 'export_render_failed'
                job.finished_at = now
                job.expires_at = now + timedelta(seconds=self._retention_seconds)
                job.file = None
            return
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            now = self._clock()
            job.status = 'succeeded'
            job.error_code = None
            job.finished_at = now
            job.expires_at = now + timedelta(seconds=self._retention_seconds)
            job.file = rendered
            self._enforce_limits_locked(job.owner)

    def _lookup_locked(self, owner, export_id):
        job = self._jobs.get(export_id)
        if job is None or job.owner != owner:
            return None
        return job

    def status(self, principal, export_id: str) -> dict:
        owner = self._owner_key(principal)
        with self._lock:
            self._drop_expired_locked()
            job = self._lookup_locked(owner, export_id)
            if job is None:
                raise RequestError('not_found', 404)
            return self._job_dict_locked(job)

    def download(self, principal, export_id: str):
        owner = self._owner_key(principal)
        with self._lock:
            self._drop_expired_locked()
            job = self._lookup_locked(owner, export_id)
            if job is None:
                raise RequestError('not_found', 404)
            if job.status != 'succeeded' or job.file is None:
                raise RequestError('export_not_ready', 409)
            return job.file

    def close(self) -> None:
        with self._lock:
            self._closed = True
            executor = self._executor
            self._executor = None
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)


def install_export_routes(app, service_of, errors) -> None:
    from fastapi import Request, Response

    binary = {'type': 'string', 'format': 'binary'}
    file_content = {media_type: {'schema': binary} for media_type, _ in FORMATS.values()}
    export_errors = {status: {**payload, 'model': schemas.ExportError}
                     for status, payload in errors.items()}

    @app.post('/api/v2/exports', status_code=202, response_model=schemas.ExportJob,
              responses=export_errors)
    def create(body: schemas.ExportRequest, request: Request):
        return service_of(request).submit(request.state.principal, body.model_dump())

    @app.get('/api/v2/exports/{export_id}', response_model=schemas.ExportJob,
             responses=export_errors)
    def read(export_id: str, request: Request):
        from .api import checked_uuid
        return service_of(request).status(request.state.principal, checked_uuid(export_id))

    @app.get('/api/v2/exports/{export_id}/file', response_class=Response,
             responses={**export_errors, 200: {'description': 'Successful Response',
                                               'content': file_content}})
    def file(export_id: str, request: Request):
        from .api import checked_uuid
        rendered = service_of(request).download(request.state.principal, checked_uuid(export_id))
        return Response(content=rendered.data, media_type=rendered.media_type,
                        headers={'Content-Disposition':
                                 f'attachment; filename="{rendered.name}"'})
