"""Canonical identity and retained history with fictional providers and disposable PostgreSQL."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from alembic import command
from sqlalchemy import func, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from app.basketball_import import BasketballImporter
from app.historical_identity import (
    BasketballIdentity, basketball_crosswalk_aliases, link_odds_basketball_fixture,
    record_historical_final, resolve_basketball_game,
)
from app.ingress import current_week
from app.models import (
    Game, GameResultChange, HistoricalConflict, HistoricalLine, HistoricalRecord, HistoricalSyncPartition, HistoricalSyncRun,
    Market, ProviderGameLink, ProviderTeamLink, QuoteObservation, RefreshRun, Selection, Team, WeeklyRefreshBucket,
)
from app.refresh_admission import RefreshAdmission
from app.routes import game_view
from app.strategies import resolve_candidates
from test_basketball_initialization import snapshot
from test_runs import NOW as RUN_NOW, api, body, finished_post


NOW = datetime(2026, 11, 14, 20, tzinfo=UTC)
TIP = datetime(2026, 11, 16, 3, tzinfo=UTC)
DAY = date(2026, 11, 15)
FIXTURE = BasketballIdentity(
    provider="espn", external_id="espn-event", season=2027,
    home_identity="home-1", away_identity="away-1", home_name="State", away_name="Visitors",
    game_date=DAY, venue="North Arena",
)


def teams(session):
    home = Team(league="ncaab", name="State")
    other = Team(league="ncaab", name="State")
    away = Team(league="ncaab", name="Visitors")
    football = Team(league="ncaaf", name="State")
    session.add_all([home, other, away, football])
    session.flush()
    session.add_all([
        ProviderTeamLink(team_id=team.id, league=team.league, provider=provider, external_id=external)
        for team, provider, external in [
            (home, "espn", "home-1"), (other, "espn", "home-2"), (away, "espn", "away-1"),
            (football, "espn", "home-1"), (home, "cbbd", "cb-home"), (away, "cbbd", "cb-away"),
            (home, "odds", "State live"), (away, "odds", "Visitors live"),
        ]
    ])
    return home, other, away


def test_odds_only_fixture_links_to_crosswalk_after_schedule_arrives(migrated_database):
    engine, _ = migrated_database
    with Session(engine) as session, session.begin():
        home, _, away = teams(session)
        odds = replace(FIXTURE, provider="odds", external_id="odds-event",
                       home_identity="State St Owls", away_identity="Visitors Eagles",
                       home_name="State St Owls", away_name="Visitors Eagles", start_time=TIP, venue=None)
        game, link, _ = resolve_basketball_game(session, odds, fetched_at=NOW, allow_legacy_odds=True)
        for team, location, display in [
            (home, "State", "State State Owls"), (away, "Visitors", "Visitors Eagles"),
        ]:
            session.add(HistoricalRecord(
                league="ncaab", provider="hoopr", dataset="team_crosswalk", season=2027,
                source_key=str(team.id), team_id=team.id, content_hash="0" * 64,
                payload={"espn_location": location, "espn_display_name": display},
            ))
        aliases = basketball_crosswalk_aliases(session, 2027)
        assert not link_odds_basketball_fixture(session, game, aliases)
        schedule, _, _ = resolve_basketball_game(session, replace(FIXTURE, start_time=TIP), fetched_at=NOW)
        assert schedule.id != game.id
        assert link_odds_basketball_fixture(session, game, aliases)
        assert (game.home_team_id, game.away_team_id) == (home.id, away.id)
        assert link.game_id == game.id
        assert not link_odds_basketball_fixture(session, game, aliases)


@pytest.mark.parametrize("order", [("espn", "cbbd"), ("cbbd", "espn")])
def test_duplicate_finals_are_verified_only_when_unique_and_scores_agree(migrated_database, order):
    engine, _ = migrated_database
    with Session(engine) as session, session.begin():
        home, _, away = teams(session)
        for team in (home, away):
            session.add(HistoricalRecord(
                league="ncaab", provider="hoopr", dataset="team_crosswalk", season=2027,
                source_key=str(team.id), team_id=team.id, content_hash="0" * 64,
                payload={"espn_location": team.name, "espn_display_name": team.name + " Owls"},
            ))
        games = {}
        for source in order:
            suffix = " Owls" if source == "espn" else ""
            game = Game(league="ncaab", season=2027, home_team=home.name + suffix,
                        away_team=away.name + suffix, home_team_id=home.id, away_team_id=away.id,
                        status="completed", start_time=TIP, home_score=80, away_score=60)
            session.add(game)
            session.flush()
            session.add(ProviderGameLink(game_id=game.id, provider=source, league="ncaab",
                        season=2027, external_id="fixture", home_identity="home", away_identity="away",
                        fetched_at=NOW))
            games[source] = game
        session.flush()
        pairs = text("SELECT canonical_id, source_id, status FROM basketball_fixture_pairs")
        assert session.execute(pairs).all() == [(games["espn"].id, games["cbbd"].id, "verified")]
        games["cbbd"].home_score += 1
        session.flush()
        assert session.execute(pairs).one().status == "conflicting_score"
        games["cbbd"].start_time += timedelta(hours=1)
        session.flush()
        assert session.execute(pairs).all() == []


def test_provider_identity_day_precision_and_live_link(migrated_database):
    engine, _ = migrated_database
    with Session(engine) as session, session.begin():
        home, other, away = teams(session)
        original, link, created = resolve_basketball_game(session, FIXTURE, fetched_at=NOW)
        assert created and original.home_team_id == home.id and original.away_team_id == away.id
        assert original.start_time is None and original.date_precision == "day"
        assert link.source_kickoff is None and link.source_game_date == DAY
        assert game_view(original, NOW).model_dump(mode="json")["game_date"] == DAY.isoformat()
        replay, _, created = resolve_basketball_game(session, FIXTURE, fetched_at=NOW)
        assert replay.id == original.id and not created
        same_name, _, created = resolve_basketball_game(session, replace(
            FIXTURE, external_id="other-event", home_identity="home-2",
        ), fetched_at=NOW)
        assert created and same_name.id != original.id and same_name.home_team_id == other.id
        matched, _, created = resolve_basketball_game(session, replace(
            FIXTURE, provider="cbbd", external_id="cb-event", home_identity="cb-home", away_identity="cb-away",
            home_name="State University", start_time=TIP,
        ), fetched_at=NOW)
        assert matched.id == original.id and not created and matched.home_team == "State"
        assert resolve_basketball_game(session, replace(FIXTURE, external_id="duplicate-espn"),
                                       fetched_at=NOW) is None
        original_id = original.id
    with RefreshAdmission(engine, clock=lambda: NOW).acquire(league="ncaab") as owner:
        result = BasketballImporter(owner).apply([{
            "id": "live-event", "home_team": "State live", "away_team": "Visitors live",
            "commence_time": TIP.isoformat(), "venue": "North Arena",
        }], current_week(NOW))
        assert result["applied"] == 1
    with Session(engine) as session:
        saved = session.get(Game, original_id)
        assert saved.home_team == "State" and saved.game_date == DAY
        assert saved.start_time == TIP and saved.date_precision == "exact"
        assert session.scalar(select(func.count()).select_from(Game)) == 2
        assert session.scalar(select(ProviderGameLink.game_id).where(
            ProviderGameLink.external_id == "live-event")) == original_id
        assert session.scalar(select(HistoricalConflict.reason)) == "multiple_provider_event_ids"


def test_ambiguous_match_and_verified_legacy_crosswalk(migrated_database):
    engine, _ = migrated_database
    with Session(engine) as session, session.begin():
        home, _, away = teams(session)
        games = [Game(league="ncaab", season=2027, home_team="State", away_team="Visitors",
                      start_time=TIP, status="scheduled", venue="North Arena")
                 for _ in range(2)]
        session.add_all(games)
        session.flush()
        for _ in range(2):
            assert resolve_basketball_game(session, FIXTURE, fetched_at=NOW) is None
        conflict = session.scalars(select(HistoricalConflict)).one()
        assert conflict.reason == "ambiguous_game_identity"
        assert conflict.evidence["candidates"] == sorted(str(game.id) for game in games)
        assert session.scalar(select(func.count()).select_from(ProviderGameLink)) == 0
        matched, _, created = resolve_basketball_game(
            session, FIXTURE, verified_game_id=games[0].id, fetched_at=NOW,
        )
        assert not created and matched.id == games[0].id
        assert (matched.home_team_id, matched.away_team_id) == (home.id, away.id)
        assert games[1].home_team_id is None
        assert resolve_basketball_game(session, FIXTURE, verified_game_id=games[1].id,
                                       fetched_at=NOW) is None


def test_research_only_lines_and_audited_historical_finals(migrated_database):
    engine, config = migrated_database
    with Session(engine) as session, session.begin():
        teams(session)
        run = HistoricalSyncRun(league="ncaab", request_id=uuid4())
        session.add(run)
        session.flush()
        game, link, _ = resolve_basketball_game(session, FIXTURE, fetched_at=NOW, sync_run_id=run.id)
        line = HistoricalLine(
            game_id=game.id, provider="cbbd", book="Fixture Book", line_kind="reported",
            home_spread="-4.5", content_hash="a" * 64, payload={"spread": -4.5},
        )
        partition = HistoricalSyncPartition(
            league="ncaab", source="hoopr", dataset="schedule", season=2027, slice_key="season",
            checkpoint={"row": 1}, counts={"games": 1}, last_run_id=run.id,
        )
        session.add_all([line, partition])
        with pytest.raises(IntegrityError), session.begin_nested():
            game.start_time = TIP
            session.flush()  # Day-only records cannot carry invented exact times.
        assert resolve_candidates(game, NOW, session)[1].reason == "spread_unavailable"
        exact, _, _ = resolve_basketball_game(session, replace(
            FIXTURE, external_id="next-day", game_date=DAY + timedelta(days=1),
            start_time=TIP + timedelta(days=1),
        ), fetched_at=NOW)
        session.add(HistoricalLine(
            game_id=exact.id, provider="cbbd", book=line.book, line_kind="opening",
            home_spread="-3.5", home_price="1.95", away_price="1.95", known_at=NOW,
            content_hash="b" * 64, payload={"openingSpread": -3.5},
        ))
        assert resolve_candidates(exact, NOW, session)[1].reason == "spread_unavailable"
        assert game_view(exact, NOW).markets == []
        assert record_historical_final(session, game, link, scores=(83, 72), sync_run_id=run.id, fetched_at=NOW)
        assert not record_historical_final(session, game, link, scores=(84, 72),
                                           sync_run_id=run.id, fetched_at=NOW + timedelta(days=1))
        assert game.home_score == 83 and game.away_score == 72
    with Session(engine) as session:
        line = session.scalars(select(HistoricalLine).where(HistoricalLine.line_kind == "reported")).one()
        assert line.home_price is line.away_price is line.known_at is None
        audit = session.scalars(select(GameResultChange)).one()
        partition = session.scalars(select(HistoricalSyncPartition)).one()
        assert audit.run_id is None and audit.historical_sync_run_id == partition.last_run_id
        assert session.get(ProviderGameLink, audit.provider_game_link_id).external_id == FIXTURE.external_id
        assert partition.checkpoint == {"row": 1}
        conflict = session.scalars(select(HistoricalConflict)).one()
        assert conflict.reason == "contradictory_result"
        assert conflict.evidence == {"saved": ["completed", 83, 72], "reported": ["completed", 84, 72]}
        for model in (RefreshRun, QuoteObservation, Market, Selection):
            assert session.scalar(select(func.count()).select_from(model)) == 0
    with pytest.raises(DBAPIError, match="retained historical data"):
        command.downgrade(config, "0018")


def test_upgrade_preserves_games_quotes_settled_bets_and_prediction_evidence(api, migrated_database):
    client, engine, games = api
    _, config = migrated_database
    with Session(engine) as session, session.begin():
        game = session.get(Game, games[0].id)
        market = game.markets[0]
        sides = {selection.side: selection for selection in market.selections}
        home = sides[game.home_team]
        away = sides[game.away_team]
        bucket = WeeklyRefreshBucket(week_start=RUN_NOW, week_end=RUN_NOW + timedelta(days=7))
        session.add(bucket)
        session.flush()
        refresh = RefreshRun(bucket_id=bucket.id, started_at=RUN_NOW, deadline_at=RUN_NOW + timedelta(seconds=45))
        session.add(refresh)
        session.flush()
        quote = QuoteObservation(
            game_id=game.id, market_id=market.id, run_id=refresh.id, external_event_id="fixture",
            bookmaker="Fixture Book", home_line=home.line, away_line=away.line,
            home_price=home.price, away_price=away.price, fetched_at=RUN_NOW - timedelta(minutes=1),
            content_hash="b" * 64, is_current=True,
        )
        session.add(quote)
        session.flush()
        quote_id = quote.id
    saved = finished_post(client, body(games[:1])).json()
    assert UUID(saved["bets"][0]["quote_provenance"]["observation_id"]) == quote_id
    with Session(engine) as session, session.begin():
        game = session.get(Game, games[0].id)
        game.status, game.home_score, game.away_score = "completed", 24, 10
    path = f'/api/runs/{saved["run"]["id"]}'
    settled = client.post(path + "/settle").json()
    bet, = settled["bets"]
    assert bet["status"] == bet["result"] and bet["result"] in {"won", "lost"}
    assert bet["settled_at"] is not None
    command.downgrade(config, "0018")
    retained = snapshot(engine, ("games", "markets", "selections", "quote_observations", "runs",
                                 "run_games", "bets", "predictions", "prediction_outcomes"))
    command.upgrade(config, "head")
    actual = snapshot(engine, retained)
    for row in actual["games"]:
        assert row.pop("date_precision") == "exact"
        for column in ("game_date", "home_team_id", "away_team_id", "neutral_site"):
            assert row.pop(column) is None
    assert actual == retained
    assert client.get(path + "/bets").json() == settled["bets"]
    command.check(config)
