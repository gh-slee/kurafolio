"""GET /api/v2/currencies: the twelve display currencies and rate availability."""
from datetime import timezone

from fastapi import Request
from pydantic import ValidationError

from kurafolio.market import fx_paths
from kurafolio.market.currencies import CURRENCY_NAMES, DISPLAY_CURRENCIES, MINOR_DIGITS
from kurafolio.persistence.context import RequestDatabase
from kurafolio.persistence.errors import PersistenceError
from kurafolio.persistence.identity import IdentityError
from kurafolio.projection.references import NoReferences

from . import schemas
from .auth import RequestError
from .fx_rates import resolve_rates


class CurrenciesService:
    def __init__(self, database_of, reader, references):
        self._database_of = database_of
        self._reader = reader
        self._references = references
        self._no_references = NoReferences()

    @staticmethod
    def _reason(source, stored_checks, outcomes, attempted):
        if source in attempted:
            outcome = outcomes.get(source)
            if outcome == 'failed':
                return 'provider_error'
            if outcome in ('ok', 'no_data'):
                return 'rate_expired'
        check = stored_checks.get(source)
        if check is not None:
            if check.get('status') == 'failed':
                if check.get('reason') == 'no_data':
                    return 'rate_expired'
                return 'provider_error'
            if check.get('status') == 'fresh':
                return 'rate_expired'
        return 'not_checked'

    def read(self, principal) -> dict:
        try:
            try:
                snapshot = self._references.snapshot()
            except Exception:
                snapshot = self._no_references.snapshot()
            day = snapshot.valuation_time.astimezone(timezone.utc).date()
            context = principal.context
            database = RequestDatabase(self._database_of(), principal)
            with database.transaction(context, readonly=True) as unit:
                stored_fx = self._reader.fx(unit.connection, day) if self._reader is not None else None
            required = set()
            for target in DISPLAY_CURRENCIES:
                start = 'CAD' if target == 'USD' else 'USD'
                for source, base, quote, _ in fx_paths.path(start, target):
                    required.add((source, base, quote))
            resolved = resolve_rates(self._references, snapshot, stored_fx, required,
                                     day, snapshot.valuation_time)
            stored_checks = stored_fx.checks if stored_fx is not None else {}
            items = []
            for code in DISPLAY_CURRENCIES:
                start = 'CAD' if code == 'USD' else 'USD'
                legs = fx_paths.path(start, code)
                dates = []
                missing = None
                for source, base, quote, _ in legs:
                    rate = resolved.by_key.get((source, base, quote))
                    if rate is None:
                        missing = source
                        break
                    dates.append(rate.effective_date)
                if missing is None:
                    status, rate_date, reason = 'available', min(dates).isoformat(), None
                else:
                    status, rate_date = 'unavailable', None
                    reason = self._reason(missing, stored_checks, resolved.outcomes, resolved.attempted)
                items.append({
                    'code': code,
                    'names': dict(CURRENCY_NAMES[code]),
                    'digits': MINOR_DIGITS[code],
                    'status': status,
                    'rate_date': rate_date,
                    'reason': reason,
                })
            return {'items': items}
        except (RequestError, IdentityError):
            raise
        except PersistenceError:
            raise IdentityError() from None
        except ValidationError:
            raise RequestError('internal_error', 500) from None


def install_routes(app, service_of, errors) -> None:
    @app.get('/api/v2/currencies', response_model=schemas.Currencies, responses=errors)
    def currencies(request: Request):
        return service_of(request).read(request.state.principal)
