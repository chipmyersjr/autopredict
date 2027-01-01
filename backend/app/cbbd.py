"""Budgeted CBBD fetches for one refresh or historical sync provider stage.

Yield bounded batches of source records. Canonical identity, result handling
and historical checkpoints belong to the callers.
"""

from asyncio import CancelledError
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from app.ingress import ProviderError, aware, college_quota_metadata
from app.refresh_admission import AdmissionRejected, CollegeBackfillAdmission, OwnershipLost

DATED_FEEDS = {
    "games": ("/games", 3000),
    "lines": ("/lines", 3000),
    "team_stats": ("/games/teams", 3000),
    "player_stats": ("/games/players", 1000),
}
MAX_SLICE = timedelta(days=7)
TIME_STEP = timedelta(milliseconds=1)
MAX_SCHEDULE_PAGES = 16
SCHEDULE_PAGE_CAP = 500

MESSAGES = {
    "missing_credentials": "CBBD_API_KEY is missing. Add it to your private runtime.env and recreate backend and worker.",
    "rejected_credentials": "CBBD_API_KEY was rejected or access was denied. Verify the key and free-plan access, then recreate backend and worker.",
    "provider_budget": "CollegeBasketballData allowance reached. Retry after the quota resets.",
    "provider_rate_limit": "CollegeBasketballData temporarily limited requests. Retry later.",
    "provider_failure": "CollegeBasketballData could not complete the request. Retry later.",
    "deadline_exceeded": "CollegeBasketballData exceeded the fetch deadline. Retry the remaining work later.",
    "invalid_response": "CollegeBasketballData returned an unexpected response. Coverage is incomplete.",
    "incomplete_slice": "CollegeBasketballData reached a result limit. Coverage is incomplete.",
}


class CBBDError(ProviderError):
    provider = "cbbd"

    def __init__(self, reason, *, status=None, retry_at=None):
        super().__init__(reason, status)
        self.retry_at = retry_at
        self.message = MESSAGES[reason]
        self.required_env = "CBBD_API_KEY" if reason in {"missing_credentials", "rejected_credentials"} else None


@dataclass(frozen=True)
class SchedulePage:
    day: date
    selection: str
    games: list
    coverage: dict
    assembled_at: str | None


class CBBDAdapter:
    def __init__(self, clients, admission):
        self.clients = clients
        self.admission = admission
        self._stopped = None

    @classmethod
    def for_backfill(cls, clients, engine, historical_run_id, **admission_options):
        admission = CollegeBackfillAdmission(
            engine, historical_run_id, refresh_reserve=clients.college_refresh_reserve_calls, **admission_options)
        return cls(clients, admission)

    async def _read(self, path, params):
        if not self.clients.cbbd_configured:
            raise CBBDError("missing_credentials")
        if self._stopped is not None:
            reason, status, retry_at = self._stopped
            raise CBBDError(reason, status=status, retry_at=retry_at)
        call = None

        def before_request():
            nonlocal call
            call = self.admission.start_call("cbbd", path.lstrip("/"))

        try:
            payload, headers = await self.clients.cbbd_get(path, params, before_request=before_request)
        except AdmissionRejected as error:
            reason = error.reason if error.reason in MESSAGES else "provider_failure"
            failure = CBBDError(reason, retry_at=error.retry_at)
        except ProviderError as error:
            reason = "rejected_credentials" if error.reason == "configuration_error" else error.reason
            metadata = (college_quota_metadata(error.quota, self.admission.clock())
                        if reason != "rejected_credentials" else {})
            reset = None
            if call is not None:
                reset = self.admission.finish_call(call, succeeded=False, http_status=error.status, **metadata)
            retry_at = reset if reason == "provider_budget" else metadata.get("retry_at")
            if reason in {"rejected_credentials", "provider_budget", "provider_rate_limit"}:
                self._stopped = (reason, error.status, retry_at)
            failure = CBBDError(reason, status=error.status, retry_at=retry_at)
        except CancelledError:
            if call is not None:
                try:
                    self.admission.finish_call(call, succeeded=False)
                except OwnershipLost:
                    # Refresh cleanup or recovery owns the fenced call now.
                    pass
            raise
        else:
            self.admission.finish_call(call, succeeded=True, **college_quota_metadata(headers, self.admission.clock()))
            return payload
        raise failure

    async def schedule_pages(self, day: date):
        """Fetch an explicit Eastern calendar day and follow its opaque cursor."""
        if type(day) is not date:
            raise ValueError("An Eastern calendar date is required")
        params = {"date": day.isoformat()}
        seen = set()
        for _ in range(MAX_SCHEDULE_PAGES):
            payload = await self._read("/games/schedule", params)
            if not isinstance(payload, dict):
                raise CBBDError("invalid_response")
            games = payload.get("games")
            coverage = payload.get("coverage")
            selection = payload.get("selection")
            if (not isinstance(games, list) or len(games) > SCHEDULE_PAGE_CAP
                    or not isinstance(coverage, dict) or selection not in ("today", "next", "explicit", "none")):
                raise CBBDError("invalid_response")
            cursor = payload.get("nextCursor")
            response_day = payload.get("date")
            if response_day != params["date"] and not (
                    response_day is None and selection == "none" and not games and cursor is None):
                raise CBBDError("invalid_response")
            if cursor is not None and (not isinstance(cursor, str) or not cursor or len(cursor) > 1024):
                raise CBBDError("invalid_response")
            assembled_at = payload.get("assembledAt")
            if assembled_at is not None and not isinstance(assembled_at, str):
                raise CBBDError("invalid_response")
            if cursor in seen:
                raise CBBDError("incomplete_slice")
            yield SchedulePage(day, selection, games, coverage, assembled_at)
            if cursor is None:
                return
            seen.add(cursor)
            params["cursor"] = cursor
        raise CBBDError("incomplete_slice")

    async def dated_batches(self, dataset: str, start: datetime, end: datetime, *, season: int | None = None):
        """Yield results/enrichment from half-open, millisecond-aligned UTC slices."""
        async for _, rows in self.dated_slices(dataset, start, end, season=season):
            yield rows

    async def dated_slices(self, dataset: str, start: datetime, end: datetime, *, season: int | None = None):
        """Yield each completed slice's exclusive end together with its rows."""
        path, cap = DATED_FEEDS[dataset]
        start, end = aware(start).astimezone(UTC), aware(end).astimezone(UTC)
        if start >= end or start.microsecond % 1000 or end.microsecond % 1000:
            raise ValueError("Invalid CBBD date range")
        if season is not None and (type(season) is not int or not 1 <= season <= 9999):
            raise ValueError("Invalid ending-year season")
        while start < end:
            stop = start + min(MAX_SLICE, end - start)
            async for rows in self._dated_slice(path, cap, start, stop, season):
                yield rows
            start = stop

    async def _dated_slice(self, path, cap, start, end, season):
        # The provider includes both endpoints. Split on the millisecond grid
        # so adjacent slices query every instant exactly once.
        params = {"startDateRange": start.isoformat(timespec="milliseconds"),
                  "endDateRange": (end - TIME_STEP).isoformat(timespec="milliseconds")}
        if season is not None:
            params["season"] = season
        rows = await self._read(path, params)
        if not isinstance(rows, list):
            raise CBBDError("invalid_response")
        if len(rows) < cap:
            yield end, rows
            return
        half = (end - start) // TIME_STEP // 2
        if not half:
            raise CBBDError("incomplete_slice")
        middle = start + half * TIME_STEP
        for left, right in ((start, middle), (middle, end)):
            async for batch in self._dated_slice(path, cap, left, right, season):
                yield batch
