"""Weekly live API contracts exercised with disposable data and fake HTTP."""

from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.basketball_schedule import cbbd_record, date_spans
from app.ingress import PACIFIC, current_week, next_seven_days
from app.main import app
from app.models import Game, GameResultChange, ProviderCallReservation, ProviderGameLink, QuoteObservation
from app.refresh import RefreshService
from app.seed_strategy import RANDOM_STRATEGY_ID, seed_strategy
from app.seed_user import seed_user
from app.settings import Settings
from test_basketball_import import event, spread
from test_runs import drain, post


def schedule(game_id, day, **values):
    return {"gameId": game_id, "season": 2027, "basketballDate": day.isoformat(),
            "tipoff": f"{day}T22:00:00Z", "startTimeTbd": False, "status": "scheduled",
            "home": {"teamId": 101, "school": "Duke Blue Devils"},
            "away": {"teamId": 102, "school": "Kentucky Wildcats"}, "venue": {"name": "Fixture Arena"},
            **values}


def final(game_id, tip, **values):
    return {"id": game_id, "season": 2027, "startDate": tip, "startTimeTbd": False,
            "status": "final", "homeTeamId": 101, "awayTeamId": 102, "homeTeam": "Duke Blue Devils",
            "awayTeam": "Kentucky Wildcats", "homePoints": 80, "awayPoints": 70, **values}


@pytest.mark.parametrize("now,hours", [
    (datetime(2026, 3, 8, 7, 59, tzinfo=UTC), 167),
    (datetime(2026, 11, 1, 6, 59, tzinfo=UTC), 169),
])
def test_rolling_range_uses_pacific_days_across_dst(now, hours):
    assert (next_seven_days(now).end - next_seven_days(now).start).total_seconds() == hours * 3600
    assert current_week(now).start.astimezone(PACIFIC).weekday() == 0


def test_source_date_normalization_and_sparse_ranges():
    sunday = date(2026, 11, 15)
    monday = sunday + timedelta(days=1)
    row = schedule(1, monday, tipoff="2026-11-16T05:00:00Z")
    assert cbbd_record(row, monday).identity.game_date == sunday
    record = cbbd_record({**row, "startTimeTbd": True}, monday)
    assert record.identity.game_date == monday and record.identity.start_time is None
    assert list(date_spans({sunday, monday, monday + timedelta(days=3)})) == [
        (sunday, monday + timedelta(days=1)), (monday + timedelta(days=3), monday + timedelta(days=4))]


class Feeds:
    def __init__(self):
        self.schedule = {}
        self.results = []
        self.odds = []
        self.failures = {}
        self.calls = []

    def __call__(self, request):
        path = request.url.path
        provider = "cbbd" if request.url.host == "api.collegebasketballdata.com" else "odds"
        self.calls.append((provider, path, request.url.params))
        status = self.failures.get((provider, path), self.failures.get(provider))
        if status:
            return httpx.Response(status, text="fixture-secret-body", headers={"Retry-After": "30"})
        if path == "/games/schedule":
            day = date.fromisoformat(request.url.params["date"])
            pages = self.schedule.get(day, [[]])
            index = int(request.url.params.get("cursor", 0))
            return httpx.Response(200, json={"date": day.isoformat(), "selection": "explicit",
                "games": pages[index], "coverage": {},
                "nextCursor": str(index + 1) if index + 1 < len(pages) else None})
        if path == "/games":
            first = datetime.fromisoformat(request.url.params["startDateRange"])
            last = datetime.fromisoformat(request.url.params["endDateRange"])
            return httpx.Response(200, json=[row for row in self.results
                if first <= datetime.fromisoformat(row["startDate"]) <= last])
        assert provider == "odds"
        return httpx.Response(200, json=self.odds if path.endswith("/odds") else [])


@pytest.fixture
def weekly_api(migrated_database, monkeypatch):
    engine, _ = migrated_database
    clock = [datetime(2026, 11, 15, 19, tzinfo=UTC)]
    feeds, keys = Feeds(), {"cbbd_api_key": "fixture-cbbd-key", "odds_api_key": "fixture-odds-key"}
    monkeypatch.setattr("app.main.create_database_engine", lambda settings: engine)
    monkeypatch.setattr("app.routes.utc_now", lambda: clock[0])
    monkeypatch.setattr("app.runs.utc_now", lambda: clock[0])
    monkeypatch.setattr("app.run_worker.db_now", lambda session: clock[0])
    monkeypatch.setattr("app.routes.RefreshService", lambda engine, settings: RefreshService(
        engine, Settings(_env_file=None, **keys), clock=lambda: clock[0], transport=httpx.MockTransport(feeds)))
    with TestClient(app) as client:
        yield client, engine, clock, feeds, keys


def refresh(client):
    response = client.post("/api/games/refresh", json={"league": "ncaab"})
    assert response.status_code == 200, response.text
    assert "fixture-secret-body" not in response.text and "fixture-cbbd-key" not in response.text
    assert "fixture-odds-key" not in response.text
    result = response.json()
    assert set(result["stage_outcomes"]) == {"schedule_results", "odds"}
    assert all({"provider", "outcome", "reason", "message"} <= stage.keys()
               for stage in result["stage_outcomes"].values())
    return result


def games(client, window):
    response = client.get("/api/games", params={"league": "ncaab", "window": window})
    assert response.status_code == 200, response.text
    return response.json()


def test_seven_days_pagination_eastern_boundary_and_replay(weekly_api):
    client, engine, clock, feeds, _ = weekly_api
    today = clock[0].astimezone(PACIFIC).date()
    for i in range(7):
        day = today + timedelta(days=i)
        feeds.schedule[day] = [[schedule(100 + i, day, startTimeTbd=i == 3)]]
    monday = today + timedelta(days=1)
    feeds.schedule[monday].append([schedule(200, monday, tipoff="2026-11-16T05:00:00Z",
                                          home={"teamId": 103, "school": "Boundary School"})])
    edge = today + timedelta(days=7)
    feeds.schedule[edge] = [[schedule(201, edge, tipoff=f"{edge}T05:00:00Z",
                                     home={"teamId": 103, "school": "Boundary School"}),
                             schedule(202, edge, tipoff=f"{edge}T08:00:00Z")]]
    feeds.failures["odds"] = 500
    result = refresh(client)
    assert result["data_changed"] and result["reason"] == "partial_failure"
    assert result["stage_outcomes"]["schedule_results"]["outcome"] == "updated"
    assert result["stage_outcomes"]["odds"]["outcome"] == "failed"
    with Session(engine) as session:
        ids = {link.external_id: str(link.game_id) for link in session.scalars(select(ProviderGameLink))}
    assert set(ids) == {str(i) for i in range(100, 107)} | {"200", "201"}
    current = {row["id"] for row in games(client, "current")}
    assert current == {ids["100"], ids["200"]}
    rolling = {row["id"]: row for row in games(client, "next_7_days")}
    assert rolling.keys() == set(ids.values())
    assert rolling[ids["103"]]["date_precision"] == "day" and rolling[ids["103"]]["start_time"] is None
    assert all(row["markets"] == [] for row in rolling.values())
    clock[0] += timedelta(minutes=5)
    assert refresh(client)["data_changed"] is False
    assert {row["id"] for row in games(client, "next_7_days")} == set(ids.values())
    clock[0] = datetime(2026, 11, 16, 8, tzinfo=UTC)
    assert {row["id"] for row in games(client, "current")} == set(ids.values()) - current


@pytest.mark.parametrize("key", [None, "", " \t", "rejected"])
@pytest.mark.parametrize("unavailable", ["cbbd", "odds", "both"])
def test_independent_credentials_and_restoration(weekly_api, key, unavailable):
    client, engine, clock, feeds, keys = weekly_api
    today = clock[0].astimezone(PACIFIC).date()
    feeds.schedule[today] = [[schedule(80, today)]]
    feeds.odds = [event(bookmakers=[spread()])]
    disabled = {"odds", "cbbd"} if unavailable == "both" else {unavailable}
    original = keys.copy()
    for provider in disabled:
        if key is None:
            keys.pop(provider + "_api_key")
        elif key == "rejected":
            feeds.failures[provider] = 401
        else:
            keys[provider + "_api_key"] = key
    result = refresh(client)
    assert result["reason"] == ("configuration_error" if unavailable == "both" else "partial_failure")
    for provider in disabled:
        value = result["stage_outcomes"]["schedule_results" if provider == "cbbd" else "odds"]
        assert value["required_env"] == provider.upper() + "_API_KEY"
        assert value["reason"] == ("rejected_credentials" if key == "rejected" else "missing_credentials")
        assert sum(call[0] == provider for call in feeds.calls) == (key == "rejected")
    assert len(games(client, "next_7_days")) == (unavailable != "both")
    with Session(engine) as session:
        assert len(list(session.scalars(select(ProviderCallReservation)))) == len(feeds.calls)
        assert bool(session.scalar(select(QuoteObservation.id))) == ("odds" not in disabled)
    keys.update(original)
    feeds.failures.clear()
    # Match restored CBBD to a separate, non-overlapping fixture matchup.
    if "cbbd" in disabled:
        feeds.schedule[today][0][0]["home"] = {"teamId": 103, "school": "Another School"}
    if "odds" in disabled:
        feeds.odds[0]["home_team"] = "Another Odds School"
        feeds.odds[0]["bookmakers"][0]["markets"][0]["outcomes"][0]["name"] = "Another Odds School"
    clock[0] += timedelta(minutes=5)
    assert refresh(client)["success"]
    assert len(games(client, "next_7_days")) == 2


def test_reschedule_cancel_missed_dates_and_older_settlement(weekly_api):
    client, engine, clock, feeds, _ = weekly_api
    seed_user(engine)
    seed_strategy(engine)
    today = clock[0].astimezone(PACIFIC).date()
    tip = "2026-11-15T23:00:00Z"
    feeds.odds = [event(bookmakers=[spread()])]
    assert refresh(client)["success"]
    old, = games(client, "current")
    game_id = UUID(old["id"])
    # A verified game crosswalk lets both feeds share the existing quote.
    with Session(engine) as session, session.begin():
        session.add(ProviderGameLink(provider="cbbd", league="ncaab", external_id="77",
            game_id=game_id, season=2027, home_identity="101", away_identity="102", fetched_at=clock[0]))
    feeds.schedule[today] = [[schedule(77, today, tipoff=tip)]]
    clock[0] += timedelta(minutes=5)
    assert refresh(client)["success"]
    merged, = games(client, "current")
    assert merged["id"] == old["id"]
    assert all(selection["is_active"] and selection["quote_provenance"]
               for selection in merged["markets"][0]["selections"])
    run = post(client, {"strategy_id": str(RANDOM_STRATEGY_ID),
                       "game_ids": [old["id"]], "starting_bankroll": "30", "stake_per_bet": "10"})
    assert run.status_code == 201, run.text
    run_id = run.json()["run"]["id"]
    drain(engine)
    clock[0] += timedelta(days=16)
    current = clock[0].astimezone(PACIFIC).date()
    feeds.failures["odds"] = 500
    feeds.results = [final(77, tip), final(88, "2026-11-19T20:00:00Z")]
    feeds.schedule[current] = [[schedule(100, current, startTimeTbd=True)]]
    assert refresh(client)["data_changed"]
    saved = client.get(f"/api/games/{game_id}").json()
    assert saved["status"] == "completed" and saved["result_available"]
    first = client.post(f"/api/runs/{run_id}/settle")
    assert first.status_code == 200, first.text
    settled = client.get(f"/api/runs/{run_id}/bets").json()
    assert len(settled) == 1 and settled[0]["status"] in {"won", "lost", "pushed"}
    tbd, = games(client, "next_7_days")
    assert tbd["date_precision"] == "day"
    next_day = current + timedelta(days=1)
    feeds.schedule = {next_day: [[schedule(100, next_day)]]}
    clock[0] += timedelta(minutes=5)
    refresh(client)
    moved, = games(client, "next_7_days")
    assert moved["id"] == tbd["id"] and moved["game_date"] == str(next_day)
    assert moved["date_precision"] == "exact"
    feeds.schedule[next_day] = [[schedule(100, next_day, status="postponed")]]
    clock[0] += timedelta(minutes=5)
    assert refresh(client)["data_changed"]
    postponed, = games(client, "next_7_days")
    assert postponed["id"] == moved["id"] and postponed["start_time"] is None
    feeds.schedule[next_day] = [[schedule(100, next_day, status="cancelled")]]
    feeds.results[0]["homePoints"] = 99
    clock[0] += timedelta(minutes=5)
    refresh(client)
    canceled, = games(client, "next_7_days")
    assert canceled["id"] == tbd["id"] and canceled["status"] == "canceled"
    assert client.post(f"/api/runs/{run_id}/settle").status_code == 200
    assert client.get(f"/api/runs/{run_id}/bets").json() == settled
    with Session(engine) as session:
        assert session.get(Game, game_id).home_score == 80
        assert session.scalar(select(Game.status).join(ProviderGameLink).where(
            ProviderGameLink.provider == "cbbd", ProviderGameLink.external_id == "88")) == "completed"
        changes = list(session.scalars(select(GameResultChange).where(GameResultChange.game_id == game_id)))
        assert len(changes) == 1 and changes[0].run_id is not None
        assert session.get(ProviderGameLink, changes[0].provider_game_link_id).provider == "cbbd"
        assert not any(session.scalars(select(QuoteObservation.is_current)))
