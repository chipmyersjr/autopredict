"""On-demand provider primitives; no calls, caches, or jobs run on import.

Admission and durable call reservations belong to the refresh service. It must
reserve each call before invoking these methods, including calendar and info.
"""

import asyncio
import logging
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from email.utils import format_datetime, parsedate_to_datetime
from time import monotonic
from typing import Literal
from zoneinfo import ZoneInfo

import httpx

from app.settings import Settings

PACIFIC = ZoneInfo("America/Los_Angeles")
WEEKLY_ATTEMPTS = 20
SUNDAY_RESERVED = 2
COOLDOWN_SECONDS = 60
CFBD_FREE_CALLS = 1000
ODDS_FREE_CREDITS = 500
PROVIDER_RESERVE = Decimal("0.10")
REFRESH_SECONDS = 45


def aware(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("An aware timestamp is required")
    return value


@dataclass(frozen=True)
class WeekWindow:
    start: datetime
    end: datetime

    def contains(self, kickoff: datetime) -> bool:
        return self.start <= aware(kickoff) < self.end

    @property
    def calendar_years(self) -> tuple[int, ...]:
        # Prior season is a calendar lookup candidate, never an inferred season.
        first = self.start.astimezone(PACIFIC).year
        last = (self.end.astimezone(PACIFIC) - timedelta(microseconds=1)).year
        return tuple(range(first - 1, last + 1))


def current_week(now: datetime) -> WeekWindow:
    local = aware(now).astimezone(PACIFIC)
    monday = local.date() - timedelta(days=local.weekday())
    return pacific_days(monday, monday + timedelta(days=7))


def pacific_days(first: date, end: date) -> WeekWindow:
    return WeekWindow(
        datetime.combine(first, time.min, PACIFIC).astimezone(UTC),
        datetime.combine(end, time.min, PACIFIC).astimezone(UTC),
    )


def next_seven_days(now: datetime) -> WeekWindow:
    today = aware(now).astimezone(PACIFIC).date()
    return pacific_days(today, today + timedelta(days=7))


@dataclass(frozen=True)
class CalendarWeek:
    season: int
    season_type: Literal["regular", "postseason"]
    week: int
    start: datetime
    end: datetime

    def __post_init__(self):
        if (self.season_type not in {"regular", "postseason"} or self.week < 1
                or aware(self.start) >= aware(self.end)):
            raise ValueError("Invalid provider calendar week")


def overlapping_weeks(window: WeekWindow, calendar: list[CalendarWeek]) -> list[CalendarWeek]:
    """Select explicit provider windows; callers still filter individual kickoffs."""
    return sorted(
        {entry for entry in calendar if entry.start < window.end and entry.end > window.start},
        key=lambda entry: (entry.season, entry.season_type, entry.week),
    )


class ProviderError(Exception):
    """Safe failure without request URLs, response bodies, or underlying errors."""

    def __init__(self, reason: str, status: int | None = None, *, quota=None):
        self.reason = reason
        self.status = status
        self.quota = quota or {}
        super().__init__(reason)


def quota_count(value):
    if isinstance(value, str) and len(value) <= 10 and value.isascii() and value.isdecimal():
        value = int(value)
    return value if type(value) is int and 0 <= value < 2**31 else None


def retry_after_date(value):
    if 0 < len(value) <= 64:
        try:
            return aware(parsedate_to_datetime(value)).astimezone(UTC)
        except (TypeError, ValueError, OverflowError):
            pass
    return None


def college_quota_metadata(headers, now, account=None):
    metadata = {}
    if isinstance(account, dict):
        for source, target in (("usedCalls", "used"), ("remainingCalls", "remaining"),
                               ("monthlyAllowance", "allowance"), ("monthlyLimit", "allowance")):
            value = quota_count(account.get(source))
            if value is not None and (value or target != "allowance"):
                metadata[target] = value
        reset = account.get("resetAt") or account.get("resetDate")
        if isinstance(reset, str) and len(reset) <= 64:
            try:
                metadata["resets_at"] = aware(datetime.fromisoformat(reset))
            except ValueError:
                pass
    remaining = quota_count(headers.get("x-calllimit-remaining"))
    if remaining is not None:
        metadata["remaining"] = min(remaining, metadata.get("remaining", remaining))
    retry = headers.get("retry-after")
    if retry is not None:
        seconds = quota_count(retry)
        if seconds is not None:
            metadata["retry_at"] = now + timedelta(seconds=seconds)
        elif (retry_at := retry_after_date(retry)) is not None:
            metadata["retry_at"] = retry_at
    return metadata


class _CredentialFilter(logging.Filter):
    def filter(self, record):
        message = record.getMessage()
        message = re.sub(r"(?i)((?:apiKey|cursor)=)[^&\s\"']+", r"\1[REDACTED]", message)
        message = re.sub(r"(?i)(Bearer\s+)[^\s\"']+", r"\1[REDACTED]", message)
        record.msg, record.args = message, ()
        return True


# HTTPX logs request URLs at INFO, including the Odds API query credential.
logging.getLogger("httpx").addFilter(_CredentialFilter())
logging.getLogger("httpcore").addFilter(_CredentialFilter())


class ProviderClients:
    """Fixed free-access endpoints, no redirects/retries, one shared deadline.

    Use as an async context manager inside an admitted refresh. Calendar caching
    is owned by the later persistence/service layer, never by startup/read code.
    """

    def __init__(self, settings: Settings, *, transport=None, clock=monotonic, deadline=REFRESH_SECONDS):
        self._settings = settings
        self._clock = clock
        self._expires = clock() + deadline if deadline is not None else None
        self._client = httpx.AsyncClient(
            transport=transport or httpx.AsyncHTTPTransport(retries=0),
            follow_redirects=False, trust_env=False, timeout=10,
        )

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        await self._client.aclose()

    @property
    def cfbd_configured(self):
        return bool(self._settings.cfbd_api_key.get_secret_value().strip())

    @property
    def cbbd_configured(self):
        return bool(self._settings.cbbd_api_key.get_secret_value().strip())

    @property
    def college_refresh_reserve_calls(self):
        return self._settings.college_refresh_reserve_calls

    @property
    def odds_configured(self):
        return bool(self._settings.odds_api_key.get_secret_value().strip())

    async def _get(self, provider: str, path: str, params: dict, *, before_request=None):
        host, secret = {
            "cfbd": ("https://api.collegefootballdata.com", self._settings.cfbd_api_key),
            "cbbd": ("https://api.collegebasketballdata.com", self._settings.cbbd_api_key),
            "odds": ("https://api.the-odds-api.com", self._settings.odds_api_key),
        }[provider]
        key = secret.get_secret_value().strip()
        if not key:
            raise ProviderError("configuration_error")
        remaining = self._expires - self._clock() if self._expires is not None else 10
        if remaining <= 0:
            raise ProviderError("deadline_exceeded")
        headers = {}
        params = dict(params)
        if provider == "odds":
            params["apiKey"] = key
        else:
            headers["Authorization"] = f"Bearer {key}"
        reason = None
        status = None
        quota = {}
        if before_request is not None:
            before_request()
        try:
            async with asyncio.timeout(remaining):
                response = await self._client.get(
                    host + path, params=params, headers=headers,
                    timeout=httpx.Timeout(min(10, remaining), connect=min(3, remaining)),
                )
                status = response.status_code
                # Error responses can carry authoritative spending and throttle
                # metadata too. Retain only these headers, never the response.
                if provider == "odds":
                    quota = {name: response.headers[name] for name in (
                        "x-requests-remaining", "x-requests-used", "x-requests-last", "retry-after",
                    ) if name in response.headers}
                else:
                    names = ("x-calllimit-remaining",)
                    if provider == "cfbd":
                        names += ("x-requests-remaining", "x-requests-used", "x-requests-last")
                    for name in names:
                        if (count := quota_count(response.headers.get(name))) is not None:
                            quota[name] = str(count)
                    retry = response.headers.get("retry-after", "")
                    if (seconds := quota_count(retry)) is not None:
                        quota["retry-after"] = str(seconds)
                    elif (retry_at := retry_after_date(retry)) is not None:
                        quota["retry-after"] = format_datetime(retry_at, usegmt=True)
                if status in {401, 403}:
                    reason = "configuration_error"
                elif status == 429:
                    reason = "provider_budget" if quota.get("x-calllimit-remaining") == "0" else "provider_rate_limit"
                elif not 200 <= status < 300:
                    reason = "provider_failure"
                else:
                    return response.json(parse_float=Decimal), quota
        except (httpx.HTTPError, TimeoutError, ValueError):
            reason = "provider_failure"
        # Raise outside the handler so chained transport exceptions cannot leak keys.
        raise ProviderError(reason, status, quota=quota)

    async def cbbd_get(self, path, params, *, before_request):
        return await self._get("cbbd", path, params, before_request=before_request)

    async def calendar(self, season: int):
        rows, quota = await self._get("cfbd", "/calendar", {"year": season})
        try:
            calendar = [CalendarWeek(
                season=season, season_type=row["seasonType"], week=row["week"],
                start=datetime.fromisoformat(row["startDate"]),
                end=datetime.fromisoformat(row["endDate"]),
            ) for row in rows]
        except (KeyError, TypeError, ValueError):
            calendar = None
        if calendar is None:
            raise ProviderError("invalid_calendar")
        return calendar, quota

    async def info(self):
        return await self._get("cfbd", "/info", {})

    async def schedule(self, week: CalendarWeek):
        # Schedule and historical /games payloads differ: normalization must not
        # assume schedule carries historical classification/final-score fields.
        payload, quota = await self._get("cfbd", "/games/schedule", {
            "year": week.season, "seasonType": week.season_type, "week": week.week,
        })
        if not isinstance(payload, dict) or not isinstance(payload.get("games"), list):
            raise ProviderError("invalid_schedule", quota=quota)
        rows = []
        for game in payload["games"]:
            if isinstance(game, dict):
                game = dict(game)
                for side in ("home", "away"):
                    team = game.get(side + "Team")
                    if isinstance(team, dict):
                        game[side + "Id"] = team.get("id")
                        game[side + "Team"] = team.get("name")
            rows.append(game)
        return rows, quota

    async def season_games(self, season: int):
        return await self._get("cfbd", "/games", {"year": season})

    async def odds(self, window: WeekWindow):
        return await self._get("odds", "/v4/sports/americanfootball_ncaaf/odds", {
            "regions": "us", "markets": "spreads", "oddsFormat": "decimal",
            "dateFormat": "iso",
            "commenceTimeFrom": window.start.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "commenceTimeTo": window.end.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        })

    async def basketball(self, stage, window: WeekWindow):
        if stage not in {"events", "scores", "odds"}:
            raise ValueError("invalid_stage")
        params = {"dateFormat": "iso"}
        if stage == "scores":
            params["daysFrom"] = 3
        elif stage == "odds":
            params.update(regions="us", markets="spreads", oddsFormat="decimal",
                commenceTimeFrom=window.start.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                commenceTimeTo=window.end.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
        return await self._get("odds", "/v4/sports/basketball_ncaab/" + stage, params)
