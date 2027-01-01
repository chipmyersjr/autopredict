"""CBBD HTTP contracts using only fixed fixtures and fake credentials."""

import asyncio
import logging
from datetime import UTC, date, datetime, timedelta
from unittest.mock import Mock

import httpx
import pytest

from app import cbbd
from app.cbbd import CBBDAdapter, CBBDError
from app.ingress import ProviderClients, college_quota_metadata
from app.settings import Settings

NOW = datetime(2026, 12, 27, tzinfo=UTC)
DAY = date(2026, 12, 26)


def exercise(handler, operation, *, key="fake-cbbd-key", clock=lambda: 0):
    admission = Mock()
    admission.clock.return_value = NOW
    admission.start_call.side_effect = range(1, 30)
    admission.finish_call.return_value = datetime(2027, 1, 1, tzinfo=UTC)

    async def run():
        async with ProviderClients(Settings(_env_file=None, cbbd_api_key=key),
                                   transport=httpx.MockTransport(handler), clock=clock) as clients:
            await operation(CBBDAdapter(clients, admission), admission)

    asyncio.run(run())
    return admission


async def collect(stream):
    return [batch async for batch in stream]


def schedule_fixture(games, **overrides):
    return {"date": DAY.isoformat(), "selection": "explicit", "coverage": {"unresolvedGames": 1},
            "assembledAt": NOW.isoformat(), "games": games, "nextCursor": None, **overrides}


@pytest.mark.parametrize("key", ["", " ", "\t\n"])
def test_key_preflight_skips_admission_and_http(key):
    async def operation(adapter, admission):
        with pytest.raises(CBBDError, match="missing_credentials") as error:
            await collect(adapter.schedule_pages(DAY))
        assert error.value.required_env == "CBBD_API_KEY"
        admission.start_call.assert_not_called()
        admission.finish_call.assert_not_called()

    exercise(lambda _: pytest.fail("Unexpected HTTP dispatch"), operation, key=key)


def test_expired_deadline_skips_admission():
    ticks = iter([0, 45])

    async def operation(adapter, admission):
        with pytest.raises(CBBDError, match="deadline_exceeded"):
            await collect(adapter.schedule_pages(DAY))
        admission.start_call.assert_not_called()

    exercise(lambda _: pytest.fail("Unexpected HTTP dispatch"), operation, clock=lambda: next(ticks))


def test_schedule_cursor_each_page_admitted_and_redacted(caplog):
    caplog.set_level(logging.INFO, logger="httpx")
    requests = []

    def handler(request):
        requests.append(request)
        assert request.url.host == "api.collegebasketballdata.com"
        assert request.url.path == "/games/schedule"
        assert request.headers["Authorization"] == "Bearer fake-cbbd-key"
        assert request.url.params["date"] == DAY.isoformat()
        if len(requests) == 1:
            assert "cursor" not in request.url.params
            return httpx.Response(200, json=schedule_fixture(
                [{"gameId": 10, "startTimeTbd": True}], nextCursor="private-cursor"))
        assert request.url.params["cursor"] == "private-cursor"
        return httpx.Response(200, json=schedule_fixture([{"gameId": 11, "status": "final"}]),
                              headers={"X-CallLimit-Remaining": "899"})

    async def operation(adapter, admission):
        pages = await collect(adapter.schedule_pages(DAY))
        assert [page.games for page in pages] == [
            [{"gameId": 10, "startTimeTbd": True}], [{"gameId": 11, "status": "final"}],
        ]
        assert pages[0].coverage == {"unresolvedGames": 1} and pages[0].assembled_at == NOW.isoformat()
        assert [call.args for call in admission.start_call.call_args_list] == [
            ("cbbd", "games/schedule"), ("cbbd", "games/schedule"),
        ]
        admission.finish_call.assert_called_with(2, succeeded=True, remaining=899)

    exercise(handler, operation, key=" fake-cbbd-key ")
    assert "fake-cbbd-key" not in caplog.text
    assert "private-cursor" not in caplog.text


@pytest.mark.parametrize("cursor", ["repeat", "changing"])
def test_nonterminating_schedule_never_reports_complete(cursor, monkeypatch):
    monkeypatch.setattr(cbbd, "MAX_SCHEDULE_PAGES", 3)
    requests = []

    def handler(request):
        requests.append(request)
        token = cursor if cursor == "repeat" else str(len(requests))
        return httpx.Response(200, json=schedule_fixture([], nextCursor=token))

    async def operation(adapter, _):
        with pytest.raises(CBBDError, match="incomplete_slice"):
            await collect(adapter.schedule_pages(DAY))

    exercise(handler, operation)
    assert len(requests) == (2 if cursor == "repeat" else 3)


def test_empty_schedule_keeps_provider_coverage_state():
    async def operation(adapter, _):
        page, = await collect(adapter.schedule_pages(DAY))
        assert page.day == DAY and page.selection == "none" and page.games == []

    exercise(lambda _: httpx.Response(200, json=schedule_fixture([], date=None, selection="none")), operation)


def test_schedule_for_another_day_is_an_explicit_gap():
    async def operation(adapter, _):
        with pytest.raises(CBBDError, match="invalid_response"):
            await collect(adapter.schedule_pages(DAY))

    exercise(lambda _: httpx.Response(200, json=schedule_fixture([], date="2026-12-27")), operation)


@pytest.mark.parametrize("dataset,path,cap", [
    ("games", "/games", 3000), ("lines", "/lines", 3000),
    ("team_stats", "/games/teams", 3000), ("player_stats", "/games/players", 1000),
])
def test_capped_ranges_split_without_losing_boundary_rows(dataset, path, cap):
    requests = []
    start = NOW
    middle = start + timedelta(days=3, hours=12)
    boundary = start + timedelta(days=7)
    end = boundary + timedelta(days=1)
    rows = [
        (start, {"id": 1}),
        (middle - timedelta(milliseconds=1), {"id": 2}),
        (middle, {"id": 3}),
        (boundary, {"id": 4}),
    ]

    def handler(request):
        assert request.url.path == path
        assert request.url.params["season"] == "2027"
        left = datetime.fromisoformat(request.url.params["startDateRange"])
        right = datetime.fromisoformat(request.url.params["endDateRange"])
        requests.append((left, right))
        if len(requests) == 1:
            return httpx.Response(200, json=[{"capped": True}] * cap)
        return httpx.Response(200, json=[row for instant, row in rows if left <= instant <= right])

    async def operation(adapter, _):
        assert await collect(adapter.dated_batches(dataset, start, end, season=2027)) == [
            [{"id": 1}, {"id": 2}], [{"id": 3}], [{"id": 4}],
        ]

    admission = exercise(handler, operation)
    assert admission.start_call.call_count == len(requests) == 4


def test_unsplittable_cap_is_an_explicit_gap():
    async def operation(adapter, _):
        with pytest.raises(CBBDError, match="incomplete_slice"):
            await collect(adapter.dated_batches("player_stats", NOW, NOW + timedelta(milliseconds=1)))

    admission = exercise(lambda _: httpx.Response(200, json=[{}] * 1000), operation)
    assert admission.start_call.call_count == 1


@pytest.mark.parametrize("status,headers,reason", [
    (401, {"X-CallLimit-Remaining": "0"}, "rejected_credentials"),
    (403, {}, "rejected_credentials"),
    (429, {"Retry-After": "30"}, "provider_rate_limit"),
    (429, {"X-CallLimit-Remaining": "0"}, "provider_budget"),
])
def test_auth_and_quota_errors_stop_only_provider_stage(status, headers, reason, caplog):
    caplog.set_level(logging.INFO, logger="httpx")

    def handler(request):
        return httpx.Response(status, headers=headers | {"Secret-Header": "fake-cbbd-key"},
                              text=f"private body: {request.headers['Authorization']}")

    async def operation(adapter, admission):
        for fetch in (adapter.schedule_pages(DAY), adapter.dated_batches("lines", NOW, NOW + timedelta(days=1))):
            with pytest.raises(CBBDError, match=reason) as error:
                await collect(fetch)
            assert error.value.status == status
            assert error.value.__context__ is None
            assert "fake-cbbd-key" not in repr(vars(error.value))
            if status in {401, 403}:
                assert error.value.required_env == "CBBD_API_KEY"
                admission.finish_call.assert_called_once_with(1, succeeded=False, http_status=status)
            elif reason == "provider_budget":
                assert error.value.retry_at == datetime(2027, 1, 1, tzinfo=UTC)
            else:
                assert error.value.retry_at == NOW + timedelta(seconds=30)
        assert admission.start_call.call_count == admission.finish_call.call_count == 1

    exercise(handler, operation)
    assert "fake-cbbd-key" not in caplog.text
    assert "private body" not in caplog.text


def test_transport_failure_retains_unknown_dispatch_and_safe_reason():
    def handler(request):
        raise httpx.ReadTimeout("fake-cbbd-key", request=request)

    async def operation(adapter, admission):
        with pytest.raises(CBBDError, match="provider_failure") as error:
            await collect(adapter.schedule_pages(DAY))
        assert error.value.__context__ is None
        admission.finish_call.assert_called_once_with(1, succeeded=False, http_status=None)

    exercise(handler, operation)


def test_college_account_metadata_uses_documented_fields_and_filters_values():
    assert college_quota_metadata({"x-calllimit-remaining": "650", "retry-after": "fake-key"}, NOW, {
        "monthlyLimit": 1000, "remainingCalls": 700, "usedCalls": 300,
        "resetAt": "2027-01-01T00:00:00Z",
    }) == {"allowance": 1000, "used": 300, "remaining": 650, "resets_at": datetime(2027, 1, 1, tzinfo=UTC)}
