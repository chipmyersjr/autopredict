"""Controlled basketball dispatch and shared admission regressions."""
import asyncio

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ProviderCallReservation, ProviderQuotaPeriod, RefreshRun
from test_refresh import setup, service


def handler_for(requests, failure=None):
    def handler(request):
        if request.url.host == "api.collegebasketballdata.com":
            if request.url.path == "/games":
                return httpx.Response(200, json=[])
            return httpx.Response(200, json={"date": request.url.params["date"],
                "selection": "explicit", "coverage": {}, "games": [], "nextCursor": None})
        requests.append(request)
        stage = request.url.path.rsplit("/", 1)[-1]
        assert request.url.path == "/v4/sports/basketball_ncaab/" + stage
        if stage == failure:
            return httpx.Response(500, headers={"x-requests-last": "2"})
        rows = [] if stage != "events" else [{
            "id": "basketball-1", "home_team": "Duke", "away_team": "Kentucky",
            "commence_time": "2026-11-15T23:00:00Z"}]
        return httpx.Response(200, json=rows,
            headers={"x-requests-last": str({"events": 0, "scores": 2, "odds": 1}[stage])})
    return handler


@pytest.mark.parametrize("failure", [None, "events", "scores", "odds"])
def test_basketball_stages_costs_and_partial_failure(setup, failure):
    engine, _ = setup
    requests = []
    result = asyncio.run(service(setup, handler_for(requests, failure), cbbd_api_key="fake").run(league="ncaab"))
    assert result.body["league"] == "ncaab"
    assert result.body["reason"] == ("refreshed" if failure is None else "partial_failure")
    assert set(result.body["stage_outcomes"]) == {"schedule_results", "odds"}
    assert result.body["stage_outcomes"]["schedule_results"]["outcome"] == "empty"
    assert set(result.body["stage_outcomes"]["odds"]["feeds"]) == {"events", "scores", "odds"}
    assert result.body["remaining_refreshes"] == 19
    assert [r.url.path.rsplit("/", 1)[-1] for r in requests] == ["events", "scores", "odds"]
    assert requests[1].url.params["daysFrom"] == "3"
    assert {key: requests[2].url.params[key] for key in ("regions", "markets", "oddsFormat")} == {
        "regions": "us", "markets": "spreads", "oddsFormat": "decimal"}
    with Session(engine) as session:
        run = session.get(RefreshRun, result.body["run_id"])
        assert run.league == "ncaab" and run.stage_outcomes == result.body["stage_outcomes"]
        calls = session.scalars(select(ProviderCallReservation).where(
            ProviderCallReservation.endpoint.like("basketball/%"))).all()
        assert {c.endpoint: c.estimated_cost for c in calls} == {
            "basketball/events": 0, "basketball/scores": 2, "basketball/odds": 1}
        assert all(c.actual_cost is not None for c in calls)
        assert all(value == 0 for value in session.scalars(select(ProviderQuotaPeriod.reserved)))
    # League switches share the same cooldown.
    blocked = asyncio.run(service(setup, lambda r: pytest.fail("cooldown HTTP")).run())
    assert blocked.http_status == 429 and blocked.body["reason"] == "cooldown"


@pytest.mark.parametrize("interrupt", ["deadline", "cancel"])
def test_cross_league_concurrency_and_interruption(setup, monkeypatch, interrupt):
    engine, _ = setup
    if interrupt == "deadline":
        monkeypatch.setattr("app.refresh_admission.REFRESH_SECONDS", 0.05)

    async def execute():
        entered = asyncio.Event()

        async def handler(request):
            entered.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(service(setup, handler).run(league="ncaab"))
        await entered.wait()
        blocked = await service(setup, lambda r: pytest.fail("concurrent HTTP")).run()
        assert blocked.http_status == 409
        if interrupt == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            result = await task
            assert result.body["reason"] == "provider_failure"
            assert set(result.body["stage_outcomes"]) == {"schedule_results", "odds"}
        with Session(engine) as session:
            call = session.scalar(select(ProviderCallReservation))
            assert call.estimated_cost == 0 and call.status == "unknown"
            assert session.scalar(select(RefreshRun.status)) == "failed"
    asyncio.run(execute())


def test_zero_cost_actual_usage_blocks_paid_stages(setup):
    engine, _ = setup
    requests = []
    base = handler_for(requests)

    def handler(request):
        response = base(request)
        response.headers.update({"x-requests-used": "450", "x-requests-remaining": "50"})
        return response

    result = asyncio.run(service(setup, handler).run(league="ncaab"))
    assert len(requests) == 1
    assert result.body["reason"] == "partial_failure"
    assert result.body["stage_outcomes"]["odds"]["feeds"]["scores"]["reason"] == "provider_budget"
    with Session(engine) as session:
        assert session.scalar(select(ProviderQuotaPeriod.used)) == 450


def test_invalid_service_league_dispatches_nothing(setup):
    with pytest.raises(ValueError, match="invalid_league"):
        asyncio.run(service(setup, lambda r: pytest.fail("invalid HTTP")).run(league="nba"))
