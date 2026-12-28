"""Market refresh request and per-user status routes."""
from fastapi import Request, Response
from pydantic import ValidationError

from kurafolio.persistence.context import RequestDatabase, execute
from kurafolio.persistence.errors import PersistenceError
from kurafolio.persistence.identity import IdentityError
from kurafolio.projection.accepted import ProjectionUnavailable, read_accepted_state
from kurafolio.projection.held import held_listings

from . import schemas
from .analysis import _timestamp
from .auth import RequestError


class MarketService:
    def __init__(self, database_of, reader):
        self._database_of = database_of
        self._reader = reader

    def status(self, principal) -> dict:
        try:
            context = principal.context
            database = RequestDatabase(self._database_of(), principal)
            with database.transaction(context, readonly=True) as unit:
                state = read_accepted_state(unit.connection, context)
                held = held_listings(state)
                raw = self._reader.status(unit.connection, held, state)
            listings = []
            for item in raw["listings"]:
                listings.append({
                    **item,
                    "as_of": None if item["as_of"] is None else _timestamp(item["as_of"]),
                    "checked_at": None if item["checked_at"] is None else _timestamp(item["checked_at"]),
                })
            return {
                "as_of": None if raw["as_of"] is None else _timestamp(raw["as_of"]),
                "last_checked_at": (None if raw["last_checked_at"] is None
                                    else _timestamp(raw["last_checked_at"])),
                "running": raw["running"],
                "refresh_available": raw["refresh_available"],
                "completed_round": str(raw["completed_round"]),
                "listings": listings,
            }
        except ProjectionUnavailable as error:
            if error.code in ('restore_required', 'projection_schema_unsupported'):
                raise IdentityError() from None
            if error.code in ('projection_reference_missing', 'projection_head_inconsistent'):
                raise RequestError('analysis_unavailable', 503) from None
            raise RequestError('internal_error', 500) from None
        except PersistenceError:
            raise IdentityError() from None
        except ValidationError:
            raise RequestError('internal_error', 500) from None

    def refresh(self, principal) -> tuple[int, dict]:
        try:
            database = self._database_of()
            with database.transaction(principal.context) as unit:
                value = execute(unit.connection, "SELECT wl_market.request_refresh_v1()").scalar_one()
            if isinstance(value, dict) and value.get("ok") is False:
                if value.get("code") == "restore_required":
                    raise IdentityError()
                raise RequestError("internal_error", 500)
            if not isinstance(value, dict) or value.get("outcome") not in (
                    "queued", "joined", "recent", "unavailable"):
                raise RequestError("internal_error", 500)
            outcome = value["outcome"]
            round_value = value.get("round")
            payload = {
                "outcome": outcome,
                "round": None if round_value is None else str(int(round_value)),
                "checked_at": value.get("checked_at"),
                "running": bool(value.get("running")),
            }
            return (202 if outcome in ("queued", "joined") else 200), payload
        except (RequestError, IdentityError):
            raise
        except PersistenceError:
            raise IdentityError() from None


def install_routes(app, service_of, errors) -> None:
    def status(request: Request):
        return service_of(request).status(request.state.principal)

    def refresh(body: schemas.MarketRefreshRequest, request: Request, response: Response):
        code, payload = service_of(request).refresh(request.state.principal)
        response.status_code = code
        return payload

    app.add_api_route('/api/v2/market/status', status, methods=['GET'],
                      response_model=schemas.MarketStatus, responses=errors)
    app.add_api_route('/api/v2/market/refresh', refresh, methods=['POST'],
                      response_model=schemas.MarketRefresh, responses=errors)
