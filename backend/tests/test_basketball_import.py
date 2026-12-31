"""Controlled Odds API discovery fixtures; no credentials or live requests."""
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.basketball_import import BasketballImporter, completed_scores, normalize
from app.ingress import ProviderError, current_week
from app.models import (Game, GameResultChange, HistoricalConflict, Market, ProviderGameLink,
                        QuoteObservation, RefreshRun, Selection, TeamAlias)
from app.odds_import import OddsImporter
from app.refresh_admission import OwnershipLost, RefreshAdmission


def event(**changes):
    return {"id": "basketball-1", "sport_key": "basketball_ncaab",
            "home_team": "Duke Blue Devils", "away_team": "Kentucky Wildcats",
            "commence_time": "2026-11-15T23:00:00Z", **changes}


def spread(key="alpha", point=-4.5):
    return {"key": key, "last_update": "2026-11-14T19:00:00Z", "markets": [
        {"key": "spreads", "outcomes": [
            {"name": "Duke Blue Devils", "point": point, "price": 1.91},
            {"name": "Kentucky Wildcats", "point": -point, "price": 1.95}]}]}


def final(**changes):
    return event(**{"completed": True, "scores": [
        {"name": "Kentucky Wildcats", "score": "70"},
        {"name": "Duke Blue Devils", "score": "80"}], **changes})


@pytest.mark.parametrize("scores", [None, [], [{"name": "Duke Blue Devils", "score": "80"}],
    [{"name": "Duke Blue Devils", "score": True}, {"name": "Kentucky Wildcats", "score": "70"}],
    [{"name": "Duke Blue Devils", "score": "80.5"}, {"name": "Kentucky Wildcats", "score": "70"}]])
def test_reject_incomplete_or_invalid_final(scores):
    with pytest.raises((ValueError, TypeError)):
        completed_scores(final(scores=scores))


def test_scores_require_explicit_completion_and_team_order_is_irrelevant():
    assert completed_scores(final()) == (80, 70)
    assert completed_scores(final(completed=False)) is None
    assert completed_scores(final(completed="true")) is None


@pytest.mark.parametrize("tipoff,season", [
    ("2026-07-01T06:59:59Z", 2026), ("2026-07-01T07:00:00Z", 2027),
    ("2027-01-01T08:00:00Z", 2027), ("2026-11-15T23:00:00Z", 2027),
])
def test_ending_season_uses_pacific_july_boundary(tipoff, season):
    assert normalize(event(commence_time=tipoff))["season"] == season


@pytest.mark.parametrize("changes", [
    {"id": ""}, {"id": True}, {"home_team": "TBD"},
    {"away_team": "Duke Blue Devils"}, {"commence_time": None},
    {"commence_time": "2026-11-15T23:00:00"}, {"sport_key": "americanfootball_ncaaf"},
])
def test_invalid_identity_and_tipoff(changes):
    with pytest.raises((ValueError, TypeError)):
        normalize(event(**changes))


@pytest.fixture
def context(migrated_database):
    engine, _ = migrated_database
    clock = [datetime(2026, 11, 14, 20, tzinfo=UTC)]
    return engine, clock, RefreshAdmission(engine, clock=lambda: clock[0])


def test_duplicates_odds_only_discovery_replay_and_missing_events(context):
    engine, clock, admission = context
    with admission.acquire() as owner:
        importer = BasketballImporter(owner)
        window = current_week(clock[0])
        assert importer.apply([event(), event(), event(id="odds-only", bookmakers=[])], window)["applied"] == 2
        with Session(engine) as session:
            ids = set(session.scalars(select(Game.id)))
            assert session.scalar(select(func.count()).select_from(Market)) == 0
            assert session.scalar(select(func.count()).select_from(TeamAlias)) == 0
        clock[0] += timedelta(seconds=1)
        importer.apply([event()], window)
        importer.apply([], window)
        with Session(engine) as session:
            assert set(session.scalars(select(Game.id))) == ids
            assert set(session.scalars(select(Game.status))) == {"scheduled"}
            assert set(session.scalars(select(Game.league))) == {"ncaab"}
            assert set(session.scalars(select(Game.week))) == {None}
            assert set(session.scalars(select(Game.season))) == {2027}
            assert session.scalar(select(func.count()).select_from(ProviderGameLink)) == 2


def test_conflicts_are_quarantined_before_creation_and_against_saved_identity(context):
    engine, clock, admission = context
    with admission.acquire() as owner:
        importer = BasketballImporter(owner)
        window = current_week(clock[0])
        result = importer.apply([event(), event(away_team="Gonzaga Bulldogs")], window)
        assert result["quarantined"] == 2 and result["applied"] == 0
        importer.apply([event()], window)
        clock[0] += timedelta(seconds=1)
        result = importer.apply([event(home_team="Kentucky Wildcats", away_team="Duke Blue Devils")], window)
        assert result["quarantined"] == 1
        with Session(engine) as session:
            assert session.scalar(select(Game.home_team)) == "Duke Blue Devils"
            assert len(session.get(RefreshRun, owner.run_id).item_failures) == 3


@pytest.mark.parametrize("now", ["2026-03-08T20:00:00+00:00", "2026-11-01T20:00:00+00:00"])
def test_local_week_filter_at_both_dst_transitions(context, now):
    engine, clock, admission = context
    clock[0] = datetime.fromisoformat(now)
    window = current_week(clock[0])
    with admission.acquire() as owner:
        result = BasketballImporter(owner).apply([
            event(id="start", commence_time=window.start.isoformat()),
            event(id="end", commence_time=window.end.isoformat()),
            event(id="before", commence_time=(window.start - timedelta(microseconds=1)).isoformat()),
            event(id="sunday", commence_time=(window.end - timedelta(microseconds=1)).isoformat()),
        ], window)
        assert result["applied"] == 2 and result["excluded"] == 2
        with Session(engine) as session:
            assert set(session.scalars(select(ProviderGameLink.external_id))) == {"start", "sunday"}


def test_reschedule_preserves_identity_results_and_withdraws_old_projection(context):
    engine, clock, admission = context
    with admission.acquire() as owner:
        importer = BasketballImporter(owner)
        window = current_week(clock[0])
        importer.apply([event()], window)
        with owner.transaction() as (session, _):
            game = session.scalar(select(Game))
            original = game.id
            game.status, game.home_score, game.away_score = "completed", 80, 70
            market = Market(game_id=game.id, type="spread", status="active")
            session.add(market)
            session.flush()
            session.add(Selection(market_id=market.id, side="home", line=0, price=2, is_active=True))
        clock[0] += timedelta(seconds=1)
        importer.apply([event(commence_time="2027-07-02T20:00:00Z")], window)
        importer.apply([event()], window, fetched_at=clock[0] - timedelta(seconds=1))
        with Session(engine) as session:
            game = session.get(Game, original)
            assert game.start_time == datetime(2027, 7, 2, 20, tzinfo=UTC)
            assert game.season == 2028
            assert (game.status, game.home_score, game.away_score) == ("completed", 80, 70)
            assert session.scalar(select(Selection.is_active)) is False
            assert session.scalar(select(Market.status)) == "closed"
            assert session.scalar(select(func.count()).select_from(Game)) == 1


def test_invalid_response_and_lost_ownership_do_not_write(context):
    engine, clock, admission = context
    with admission.acquire() as owner:
        importer = BasketballImporter(owner)
        with pytest.raises(ProviderError):
            importer.apply({}, current_week(clock[0]))
        owner.generation += 1
        with pytest.raises(OwnershipLost):
            importer.apply([event()], current_week(clock[0]))
        owner.generation -= 1
        with Session(engine) as session:
            assert session.scalar(select(func.count()).select_from(Game)) == 0


def test_provider_ids_are_league_scoped(context):
    engine, clock, admission = context
    with admission.acquire() as owner:
        with owner.transaction() as (session, _):
            football = Game(league="ncaaf", season=2026, week=11, home_team="USC", away_team="UCLA",
                            start_time=clock[0], status="scheduled")
            session.add(football)
            session.flush()
            session.add(ProviderGameLink(provider="odds", league="ncaaf", external_id="basketball-1",
                        game_id=football.id, season=2026, week=11, home_identity="USC",
                        away_identity="UCLA", fetched_at=clock[0]))
        assert BasketballImporter(owner).apply([event()], current_week(clock[0]))["applied"] == 1
        with Session(engine) as session:
            games = {game.league: game for game in session.scalars(select(Game))}
            assert games["ncaaf"].home_team == "USC" and games["ncaaf"].week == 11
            assert games["ncaab"].home_team == "Duke Blue Devils"
            assert session.scalar(select(func.count()).select_from(ProviderGameLink)) == 2


@pytest.mark.parametrize("missing", [[], [event(bookmakers=[])], [event(bookmakers=[spread(point=0)])]])
def test_basketball_quotes_retain_book_fallback_and_invalidate(context, missing):
    engine, clock, admission = context
    with admission.acquire() as owner:
        with owner.transaction() as (_, run):
            run.league = "ncaab"
        importer = OddsImporter(owner, None, league="ncaab")
        window = current_week(clock[0])
        importer.apply([event(bookmakers=[spread("beta"), spread()])], window)
        with Session(engine) as session:
            ids = set(session.scalars(select(Selection.id)))
        for books in ([spread("aaa"), spread()], [spread("beta")]):
            clock[0] += timedelta(seconds=1)
            importer.apply([event(bookmakers=books)], window)
        with Session(engine) as session:
            assert set(session.scalars(select(Selection.id))) == ids
            assert session.scalar(select(QuoteObservation.bookmaker).where(QuoteObservation.is_current)) == "beta"
            assert session.scalar(select(func.count()).select_from(QuoteObservation)) == 2
        # A malformed response is a failed snapshot, preserving current data.
        with pytest.raises(ProviderError):
            importer.apply({}, window)
        with Session(engine) as session:
            assert session.scalar(select(Market.status)) == "active"
        if missing:
            if missing[0]["bookmakers"]:
                missing[0]["bookmakers"][0]["markets"][0]["outcomes"].pop()
        clock[0] += timedelta(seconds=1)
        importer.apply(missing, window)
        importer.apply([event(bookmakers=[spread()])], window, fetched_at=clock[0] - timedelta(seconds=1))
        with Session(engine) as session:
            assert session.scalar(select(Market.status)) == "closed"
            assert not any(session.scalars(select(Selection.is_active)))
            assert not any(session.scalars(select(QuoteObservation.is_current)))
            assert session.scalar(select(func.count()).select_from(QuoteObservation)) == 2


def test_previous_week_finals_corrections_missing_scores_and_no_automatic_settlement(context):
    engine, clock, admission = context
    with admission.acquire() as owner:
        with owner.transaction() as (_, run):
            run.league = "ncaab"
        importer = BasketballImporter(owner)
        OddsImporter(owner, None, league="ncaab").apply(
            [event(bookmakers=[spread()]), event(id="unresolved")], current_week(clock[0]))
    clock[0] += timedelta(days=2)
    with admission.acquire() as owner:
        importer = BasketballImporter(owner)
        with owner.transaction() as (_, run):
            run.league = "ncaab"
        assert not current_week(clock[0]).contains(datetime(2026, 11, 15, 23, tzinfo=UTC))
        importer.apply_scores([final(), final(), final(id="unknown"), final(id="unresolved", completed=False)])
        clock[0] += timedelta(seconds=1)
        importer.apply_scores([final()])
        clock[0] += timedelta(seconds=1)
        corrected = final(scores=[{"name": "Duke Blue Devils", "score": "81"},
                                  {"name": "Kentucky Wildcats", "score": "70"}])
        importer.apply_scores([corrected])
        clock[0] += timedelta(seconds=1)
        importer.apply_scores([final(scores=None), final(completed=False)])
        importer.apply_scores([])
        importer.apply_scores([final()], fetched_at=clock[0] - timedelta(seconds=2))
        with Session(engine) as session:
            games = list(session.scalars(select(Game).order_by(Game.home_team)))
            assert len(games) == 2
            assert sorted((g.status, g.home_score or 0) for g in games) == [("completed", 81), ("scheduled", 0)]
            assert session.scalar(select(func.count()).select_from(GameResultChange)) == 2
            conflict = session.scalars(select(HistoricalConflict)).one()
            assert conflict.reason == "contradictory_result" and conflict.refresh_run_id == owner.run_id
            assert conflict.evidence == {"saved": ["completed", 80, 70], "reported": ["completed", 81, 70]}
            assert not any(session.scalars(select(Selection.is_active)))
            assert not any(session.scalars(select(QuoteObservation.is_current)))


def test_scores_conflicts_stale_source_and_football_isolation(context):
    engine, clock, admission = context
    with admission.acquire() as owner:
        importer = BasketballImporter(owner)
        importer.apply([event()], current_week(clock[0]))
        with owner.transaction() as (session, _):
            football = Game(league="ncaaf", season=2026, week=11, home_team="USC", away_team="UCLA",
                            start_time=clock[0] + timedelta(hours=1), status="scheduled")
            session.add(football)
            session.flush()
            market = Market(game_id=football.id, type="spread", status="active")
            session.add(market)
            session.flush()
            session.add(Selection(market_id=market.id, side="home", line=0, price=2, is_active=True))
            football_id = football.id
        result = importer.apply_scores([final(home_team="Gonzaga Bulldogs")])
        assert result["quarantined"] == 1
        importer.apply_scores([final(last_update="2026-11-16T01:00:00Z")])
        clock[0] += timedelta(seconds=1)
        importer.apply_scores([final(last_update="2026-11-16T00:00:00Z")])
        OddsImporter(owner, None, league="ncaab").apply([event(bookmakers=[spread()])], current_week(clock[0]))
        with Session(engine) as session:
            assert session.get(Game, football_id).status == "scheduled"
            assert session.scalar(select(Selection.is_active).join(Market).where(Market.game_id == football_id))
            assert session.scalar(select(func.count()).select_from(QuoteObservation)) == 0
            assert session.scalar(select(func.count()).select_from(GameResultChange)) == 1


def test_past_tipoff_never_activates_and_failed_scores_preserve_state(context):
    engine, clock, admission = context
    with admission.acquire() as owner:
        with owner.transaction() as (_, run):
            run.league = "ncaab"
        importer = OddsImporter(owner, None, league="ncaab")
        importer.apply([event(commence_time=clock[0].isoformat(), bookmakers=[spread()])],
                       current_week(clock[0]))
        scores = BasketballImporter(owner)
        scores.apply_scores([final(completed=False), final(id="unknown")])
        with pytest.raises(ProviderError):
            scores.apply_scores({})
        owner.generation += 1
        with pytest.raises(OwnershipLost):
            scores.apply_scores([final()])
        owner.generation -= 1
        with Session(engine) as session:
            game = session.scalar(select(Game))
            assert (game.status, game.home_score, game.away_score) == ("scheduled", None, None)
            assert session.scalar(select(func.count()).select_from(QuoteObservation)) == 0
            assert session.scalar(select(func.count()).select_from(GameResultChange)) == 0
