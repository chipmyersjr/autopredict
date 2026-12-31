from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
import json

import pytest
from sqlalchemy.orm import Session

from app.elo import (
    EloParameters, GameCandidate, MarketLine, fit_calibration, freeze_snapshot, rating_delta,
    replay, spread_probabilities,
)
from app.elo_data import load_elo_snapshot
from app.elo_evaluation import evaluate_elo
from app.models import (
    Game, HistoricalConflict, HistoricalLine, Market, QuoteObservation, RefreshRun, Team, TeamSeason,
    WeeklyRefreshBucket,
)


TIP = datetime(2026, 11, 16, 3, tzinfo=UTC)
DAY = date(2026, 11, 15)
CUTOFF = TIP + timedelta(days=90)


def game(index, margin=2, **changes):
    days = timedelta(days=index)
    row = GameCandidate(str(index), 2027, DAY + days, TIP + days, "home", "away", 70 + margin, 70,
                        True, True, True)
    return replace(row, **changes)


def test_mov_home_advantage_and_season_carry():
    assert rating_delta(0, 2, 20) == 5
    assert rating_delta(0, 20, 20) == pytest.approx(12.7, abs=0.01)
    assert rating_delta(0, -20, 20) == pytest.approx(-12.7, abs=0.01)
    assert rating_delta(0, 2, 20, use_mov=False) == 10
    assert rating_delta(400, 20, 20) < rating_delta(0, 20, 20)
    later = game(1, season=2029, neutral=False)
    snapshot = freeze_snapshot([later, game(0)], CUTOFF)
    pregame, ratings = replay(snapshot)
    assert pregame[1].difference == 60 + 10 * 0.75**2
    assert sum(ratings.values()) == pytest.approx(3000)
    assert replay(snapshot, EloParameters(carry=0))[0][1].difference == 60


def test_uncertain_day_and_tied_tips_batch_without_input_order_leakage():
    a = game(0, 20)
    b = game(1, -2, day=DAY, tip=None)
    c = game(2, day=DAY, tip=TIP + timedelta(hours=1))
    next_day = game(3)
    snapshot = freeze_snapshot([a, b, c, next_day], CUTOFF)
    shuffled = freeze_snapshot([c, next_day, b, a], CUTOFF)
    assert snapshot == shuffled
    pregame, ratings = replay(snapshot)
    assert (pregame, ratings) == replay(shuffled)
    assert [row.difference for row in pregame[:3]] == [0, 0, 0]
    assert pregame[-1].difference == pytest.approx(2 * rating_delta(0, 20, 20))

    known = freeze_snapshot([a, replace(b, tip=TIP), c], CUTOFF)
    known_pregame, _ = replay(known)
    assert [row.difference for row in known_pregame[:2]] == [0, 0]
    assert known_pregame[2].difference > 0


def test_snapshot_skips_invalid_unresolved_and_future_games():
    frozen = freeze_snapshot([
        game(0), game(1, completed=False), game(2, conflicted=True), game(3, away_id=None),
        game(4, division_i=False), game(5, division_i=None), game(6, 0),
        game(7, day=None, tip=None), game(95), game(90, tip=None),
    ], CUTOFF)
    assert [row.id for row in frozen.games] == ["0"]
    assert dict(frozen.skipped) == {
        "not_final": 1, "unresolved_conflict": 1, "unresolved_team": 1, "outside_division_i": 1,
        "unknown_division": 1, "invalid_final": 1, "unknown_date": 1, "after_cutoff": 2,
    }
    assert frozen.fingerprint == freeze_snapshot([game(0)], CUTOFF).fingerprint
    assert frozen.fingerprint != freeze_snapshot(
        [game(0, home_score=73, away_score=71)], CUTOFF).fingerprint


@pytest.mark.parametrize("line", [-3, 3, -3.5, 3.5])
def test_signed_cover_probabilities(line):
    p = spread_probabilities(3, 2, line)
    assert p.home + p.away + p.push == pytest.approx(1)
    assert p.home_decisive + p.away_decisive == pytest.approx(1)
    assert p.home_decisive == pytest.approx(p.home / (1 - p.push))
    assert (p.push > 0) == (line == int(line))
    if line == -3:
        assert p.home == pytest.approx(p.away)
        assert p.home_decisive == 0.5
    assert (p.home_decisive >= 0.5) == (line >= -3)


def test_extreme_push_and_degenerate_calibration():
    p = spread_probabilities(3, 0.001, -3.0)
    assert (p.home, p.away, p.push, p.home_decisive) == (0, 0, 1, 0.5)
    with pytest.raises(ValueError, match="positive residual scale"):
        spread_probabilities(3, 0, -3)
    snapshot = freeze_snapshot([game(i, 2, home_id=f"h{i}", away_id=f"a{i}") for i in range(10)], CUTOFF)
    features, _ = replay(snapshot)
    with pytest.raises(ValueError, match="degenerate"):
        fit_calibration(features[:5], features[5:])
    with pytest.raises(ValueError, match="distinct game days"):
        evaluate_elo(freeze_snapshot([game(0)], CUTOFF))
    varied = freeze_snapshot([game(i, i + 2, home_id=f"h{i}", away_id=f"a{i}") for i in range(10)], CUTOFF)
    assert evaluate_elo(varied).calibration.slope == 0


def test_holdout_and_market_metrics_are_chronological_and_provenance_aware():
    margins = (3, 12, -4, 5, -9, 8, -6, 21, -5, 4, 2, -4, 3, 6, -5)
    rows = [game(i, margin) for i, margin in enumerate(margins)]
    lines = {
        "12": [MarketLine("priced", "odds", "book", "reported", -3, 2.0, 1.9,
                          rows[12].tip - timedelta(minutes=1))],
        "13": [MarketLine("timed", "cbbd", "book", "reported", -1.5,
                          known_at=rows[13].tip - timedelta(minutes=1))],
        "14": [
            MarketLine("postgame", "odds", "book", "reported", 1, 9, 9, rows[14].tip),
            MarketLine("untimed", "cbbd", "book", "reported", 1.5, 2, 2),
        ],
    }
    snapshot = freeze_snapshot(rows, CUTOFF, lines)
    evaluation = evaluate_elo(snapshot)
    later_change = rows[:-1] + [replace(rows[-1], home_score=99)]
    changed = evaluate_elo(freeze_snapshot(later_change, CUTOFF, lines))
    assert evaluation.calibration == changed.calibration
    assert evaluation.report["baseline_calibration"] == changed.report["baseline_calibration"]
    assert evaluation.test_forecasts[:-1] == changed.test_forecasts[:-1]
    assert evaluation.test_forecasts[-1].mean_margin == changed.test_forecasts[-1].mean_margin
    assert evaluation.ratings != changed.ratings
    first_test_change = rows[:12] + [replace(rows[12], home_score=40)] + rows[13:]
    walked = evaluate_elo(freeze_snapshot(first_test_change, CUTOFF, lines))
    assert evaluation.test_forecasts[0].mean_margin == walked.test_forecasts[0].mean_margin
    assert evaluation.test_forecasts[1].mean_margin != walked.test_forecasts[1].mean_margin
    assert [row.game.line.id for row in evaluation.test_forecasts] == ["priced", "timed", "untimed"]
    report = evaluation.report
    assert [report["splits"][part]["games"] for part in ("training", "calibration", "test")] == [9, 3, 3]
    assert report["splits"]["test"]["priced_pregame_games"] == 1
    for model in ("mov", "win_loss"):
        metrics = report["metrics"][model]
        assert metrics["win"]["games"] == 3
        assert metrics["ats"]["games"] == 2
        assert metrics["ats"]["pushes"] == 1
        assert 0 <= metrics["ats"]["brier"] <= 1
        assert sum(item["games"] for item in metrics["ats"]["calibration"]) == 2
        assert metrics["pregame_ats"]["games"] == 1
        assert metrics["roi"]["bets"] == 1
        assert metrics["roi"]["realized_roi"] == 0
        assert metrics["roi"]["expected_roi"] is not None
    assert report["metrics"]["market"]["no_vig_pregame_ats"]["pushes"] == 1
    assert report["metrics"]["market"]["spread_implied_margin"]["games"] == 3
    assert evaluate_elo(freeze_snapshot(rows, CUTOFF)).report["metrics"]["mov"]["roi"] == {
        "bets": 0, "realized_roi": None, "expected_roi": None,
    }
    json.dumps(report, allow_nan=False)


def test_date_only_market_needs_evidence_from_before_the_pacific_day():
    line = MarketLine("same-day", "cbbd", "book", "opening", -2, 2, 2, TIP - timedelta(hours=1))
    prior = replace(line, id="prior-day", known_at=TIP - timedelta(days=1))
    snapshot = freeze_snapshot([game(0, tip=None)], CUTOFF, {"0": [line, prior]})
    assert snapshot.games[0].line == prior
    assert snapshot.games[0].line.priced


def test_canonical_snapshot_freezes_division_conflicts_and_research_line(migrated_database):
    engine, _ = migrated_database
    with Session(engine) as session, session.begin():
        home, away = (Team(name=label, league="ncaab") for label in ("Fictional State", "Fictional Tech"))
        session.add_all([home, away])
        session.flush()
        session.add_all([TeamSeason(team_id=home.id, league="ncaab", season=2027, division="NCAA D-I"),
                         TeamSeason(team_id=away.id, league="ncaab", season=2027, division="Division I")])
        eligible = Game(league="ncaab", season=2027, home_team=home.name, away_team=away.name,
                        home_team_id=home.id, away_team_id=away.id, start_time=TIP, date_precision="exact",
                        status="completed", home_score=78, away_score=70)
        conflicted = Game(league="ncaab", season=2027, home_team=home.name, away_team=away.name,
                          home_team_id=home.id, away_team_id=away.id, game_date=DAY, date_precision="day",
                          status="completed", home_score=84, away_score=70)
        session.add_all([eligible, conflicted])
        session.flush()
        session.add_all([
            HistoricalLine(game_id=eligible.id, provider="cbbd", book="Fictional book", line_kind=kind,
                           home_spread=spread, content_hash=kind, payload={})
            for kind, spread in (("opening", -4), ("reported", -3.5))
        ])
        conflict = HistoricalConflict(league="ncaab", provider="cbbd", external_id="fake-game",
                                      reason="contradictory_result", evidence={}, content_hash="test",
                                      game_id=conflicted.id)
        session.add(conflict)
        snapshot = load_elo_snapshot(session, start_season=2027, cutoff=CUTOFF)
        assert dict(snapshot.skipped) == {"unresolved_conflict": 1}
        only = snapshot.games[0]
        assert only.id == str(eligible.id)
        assert only.day == DAY
        assert only.line.home_spread == -3.5
        assert only.line.known_at is None and not only.line.priced
        bucket = WeeklyRefreshBucket(week_start=TIP - timedelta(days=3), week_end=TIP + timedelta(days=4))
        market = Market(game_id=eligible.id, type="spread", status="closed")
        session.add_all([bucket, market])
        session.flush()
        refresh = RefreshRun(bucket_id=bucket.id, league="ncaab", started_at=TIP - timedelta(hours=3),
                             deadline_at=TIP + timedelta(hours=3))
        session.add(refresh)
        session.flush()
        for hours, handicap, content in ((-1, -4.5, "a" * 64), (1, -5.5, "b" * 64)):
            session.add(QuoteObservation(
                market_id=market.id, game_id=eligible.id, run_id=refresh.id, external_event_id="fixture",
                bookmaker="Fictional book", home_line=handicap, away_line=-handicap,
                home_price=2, away_price=1.9, source_timestamp=TIP - timedelta(hours=2),
                fetched_at=TIP + timedelta(hours=hours), content_hash=content, is_current=False,
            ))
        eligible.home_score = 80
        conflict.resolved_at = CUTOFF
        updated = load_elo_snapshot(session, start_season=2027, cutoff=CUTOFF)
        assert snapshot.games[0].margin == 8
        assert len(updated.games) == 2
        accepted = next(row.line for row in updated.games if row.id == str(eligible.id))
        assert accepted.home_spread == -4.5
        assert accepted.known_at == TIP - timedelta(hours=1)
        assert accepted.priced
        assert snapshot.fingerprint != updated.fingerprint
        assert not load_elo_snapshot(session, start_season=2028, cutoff=CUTOFF).games
