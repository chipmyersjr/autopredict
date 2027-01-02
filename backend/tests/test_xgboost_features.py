from dataclasses import replace
from datetime import UTC, datetime, timedelta
import math

import pytest
from sqlalchemy.orm import Session

from app.elo import PACIFIC, GameCandidate, freeze_snapshot, replay
from app.models import Game, Team, TeamGameStat, TeamSeason
from app.xgboost_data import _stat_values, load_xgboost_features
from app.xgboost_features import BoxScore, FEATURE_COLUMNS, FeatureSchema, build_feature_rows


TIP = datetime(2024, 11, 2, 20, tzinfo=UTC)
DAY = timedelta(days=1)


def fixture(key, tip=TIP, **overrides):
    game = GameCandidate(key, 2025, tip.astimezone(PACIFIC).date(), tip,
                         "home", "away", 80, 70, True, True, True)
    return replace(game, **overrides)


def columns(row):
    return dict(zip(FEATURE_COLUMNS, row.values, strict=True))


def test_late_results_and_same_day_cannot_enter_form_or_elo():
    games = [
        fixture("old"), fixture("same", TIP + timedelta(hours=3), home_score=110),
        fixture("next", TIP + DAY), fixture("later", TIP + 2 * DAY),
    ]
    times = {"old": games[2].tip}
    rows = build_feature_rows(games, cutoff=TIP + 4 * DAY, result_times=times)
    rows = {row.game_id: columns(row) for row in rows}
    assert rows["same"]["elo_difference"] == 0
    assert math.isnan(rows["same"]["home_margin"])
    assert rows["next"]["home_margin"] == 40
    assert rows["next"]["home_season_games"] == 1
    assert rows["later"]["home_margin"] == 20
    assert rows["later"]["home_season_games"] == 3
    assert rows["later"]["home_rest_days"] == 0


def test_date_only_history_neutral_courts_and_deterministic_elo():
    games = [replace(fixture("old"), tip=None),
             fixture("neutral", TIP + DAY), fixture("home", TIP + 2 * DAY, neutral=False)]
    cutoff = TIP + 4 * DAY
    rows = build_feature_rows(games, cutoff=cutoff)
    assert rows == build_feature_rows(reversed(games), cutoff=cutoff)
    assert [row.game_id for row in rows] == ["neutral", "home"]
    elo_rows, _ = replay(freeze_snapshot(games, cutoff))
    assert [columns(row)["elo_difference"] for row in rows] == pytest.approx(
        [row.difference for row in elo_rows[1:]]
    )
    assert [columns(row)["neutral_site"] for row in rows] == [1, 0]
    assert columns(rows[0])["home_win_rate"] == 1
    assert columns(rows[0])["away_win_rate"] == 0


def test_box_availability_and_fit_only_schema_align_with_inference():
    old, fit, held_out = (fixture("old"), fixture("fit", TIP + DAY), fixture("held", TIP + 2 * DAY))
    boxes = {
        ("old", "home"): BoxScore(fit.tip, (0.5, 12, 32, 70, 110)),
        ("held", "home"): BoxScore(fit.tip, (0.9, 0, 55, 90, 120)),
    }
    rows = build_feature_rows([old, fit, held_out], cutoff=TIP + 4 * DAY, boxes=boxes)
    assert math.isnan(columns(rows[1])["home_effective_fg_pct"])
    assert columns(rows[2])["home_effective_fg_pct"] == 0.5
    schema = FeatureSchema.fit(rows[:2])
    assert "home_effective_fg_pct" not in schema.columns
    published = FeatureSchema.fit(rows)
    assert "home_effective_fg_pct" in published.columns
    assert math.isnan(published.align(rows[1])[published.columns.index("home_effective_fg_pct")])
    scheduled = replace(held_out, home_score=None, away_score=None, completed=False)
    inference = build_feature_rows([old, fit, scheduled], cutoff=scheduled.tip, boxes=boxes,
                                   prediction_ids=["held"])[-1]
    assert inference.margin is None
    assert schema.align(inference) == schema.align(rows[2])
    assert published.align(inference) == published.align(rows[2])
    # A result or stat timestamped after an earlier inference cutoff is hidden.
    early = build_feature_rows([old, fit, scheduled], cutoff=fit.tip, boxes=boxes,
                               prediction_ids=["held"])[-1]
    assert math.isnan(columns(early)["home_effective_fg_pct"])
    assert columns(early)["home_season_games"] == 1


def test_box_score_normalization_preserves_missing_values():
    values = _stat_values({
        "fieldGoals": {"made": 28, "attempted": 60},
        "threePointFieldGoals": {"made": 10},
        "rebounds": {"total": 32, "offensive": 10},
        "freeThrows": {"attempted": 20},
        "turnovers": {"total": 12},
        "points": 80,
    })
    assert values == pytest.approx((0.55, 12, 32, 71.5, 8000 / 71.5))
    assert all(math.isnan(value) for value in _stat_values({"turnovers": True, "rebounds": -2}))


@pytest.mark.parametrize("invalid", [
    {"home_id": None}, {"tip": None}, {"division_i": None}, {"conflicted": True},
    {"away_id": "home"}, {"tip": TIP.replace(tzinfo=None)},
])
def test_prediction_requires_verified_identity_and_exact_tip(invalid):
    game = replace(fixture("target"), **invalid)
    assert build_feature_rows([game], cutoff=TIP, prediction_ids=[game.id]) == ()


def test_unavailable_final_excludes_fit_row():
    game = fixture("target")
    assert build_feature_rows([game], cutoff=TIP + 2 * DAY,
                              result_times={game.id: TIP + 3 * DAY}) == ()
    assert build_feature_rows([replace(game, away_score=None)], cutoff=TIP + 2 * DAY) == ()


def test_load_canonical_finals_and_scheduled_target(migrated_database):
    engine, _ = migrated_database
    with Session(engine) as session, session.begin():
        home, away = (Team(league="ncaab", name=name) for name in ("Home", "Away"))
        session.add_all([home, away])
        session.flush()
        for team in (home, away):
            session.add(TeamSeason(team_id=team.id, league="ncaab", season=2025, division="Division I"))
        shared = dict(league="ncaab", season=2025, home_team="Home", away_team="Away",
                      home_team_id=home.id, away_team_id=away.id)
        old = Game(**shared, start_time=TIP, status="completed", home_score=80, away_score=70)
        target = Game(**shared, start_time=TIP + 2 * DAY, status="scheduled", neutral_site=True)
        session.add_all([old, target])
        session.flush()
        session.add(TeamGameStat(game_id=old.id, team_id=home.id, source="hoopr",
                                 available_at=TIP + DAY, stats={"turnovers": 12, "total_rebounds": 32}))
        session.flush()
        rows = load_xgboost_features(session, start_season=2025, cutoff=target.start_time)
        assert [(row.game_id, row.margin) for row in rows] == [(str(old.id), 10)]
        row, = load_xgboost_features(session, start_season=2025, cutoff=target.start_time,
                                     prediction_id=target.id)
        assert row.game_id == str(target.id)
        assert row.margin is None
        assert columns(row)["neutral_site"] == 1
        assert columns(row)["home_margin"] == 10
        assert columns(row)["home_turnovers"] == 12
        assert columns(row)["home_rebounds"] == 32
