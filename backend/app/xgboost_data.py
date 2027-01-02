"""Freeze canonical basketball inputs for point-in-time feature replay."""

from datetime import datetime
import math
from uuid import UUID

from sqlalchemy import case, func, select
from sqlalchemy.orm import Session, aliased

from app.elo_data import basketball_candidate, basketball_candidates_statement
from app.models import Game, GameResultChange, TeamGameStat
from app.xgboost_features import BoxScore, FeatureRow, build_feature_rows


def _stat_values(payload: dict | None) -> tuple[float, ...]:
    stats = {"".join(c for c in key.lower() if c.isalnum()): value
             for key, value in (payload or {}).items()}

    def number(*keys):
        for key in keys:
            value = stats.get(key)
            if type(value) in (int, float) and 0 <= value <= 1e6:
                return float(value)
        return math.nan

    def count(group, part, *keys):
        nested = stats.get(group)
        value = nested.get(part) if isinstance(nested, dict) else None
        if type(value) in (int, float) and 0 <= value <= 1e6:
            return float(value)
        return number(*keys)

    made = count("fieldgoals", "made", "fieldgoalsmade", "fgm")
    attempts = count("fieldgoals", "attempted", "fieldgoalsattempted", "fga")
    threes = count("threepointfieldgoals", "made", "threepointfieldgoalsmade", "threepointsmade", "fg3m")
    effective_fg = (made + 0.5 * threes) / attempts if 0 < attempts and threes <= made <= attempts else math.nan
    turnovers = count("turnovers", "total", "turnovers", "totalturnovers", "teamturnovers")
    rebounds = count("rebounds", "total", "rebounds", "totalrebounds")
    possessions = number("possessions")
    if math.isnan(possessions):
        offensive_rebounds = count("rebounds", "offensive", "offensiverebounds")
        free_throws = count("freethrows", "attempted", "freethrowsattempted", "fta")
        estimate = attempts - offensive_rebounds + turnovers + 0.475 * free_throws
        possessions = estimate if estimate > 0 else math.nan
    efficiency = number("offensiverating", "offensiveefficiency")
    if math.isnan(efficiency) and possessions > 0:
        efficiency = 100 * number("points", "teamscore") / possessions
    return effective_fg, turnovers, rebounds, possessions, efficiency


def load_xgboost_features(
    session: Session, *, start_season: int, cutoff: datetime, end_season: int | None = None,
    prediction_id: UUID | None = None,
) -> tuple[FeatureRow, ...]:
    """Load history and the requested canonical fixture in a single database statement."""
    statement, _ = basketball_candidates_statement(start_season=start_season, end_season=end_season)
    audit = GameResultChange
    # Untimed bulk finals use the next-day replay boundary. Refresh observations
    # and later changes without an original publication time use their fetch time.
    known = case(
        (audit.old_status == "completed", func.greatest(audit.fetched_at, audit.source_timestamp)),
        (audit.run_id.is_not(None), func.greatest(audit.fetched_at, audit.source_timestamp)),
        else_=audit.source_timestamp,
    )
    finals = (
        select(audit.game_id, func.max(known).label("known_at"))
        .where(audit.new_status == "completed").group_by(audit.game_id).subquery()
    )
    statement = statement.add_columns(finals.c.known_at).outerjoin(finals, finals.c.game_id == Game.id)
    for team_id in (Game.home_team_id, Game.away_team_id):
        stat = aliased(TeamGameStat)
        # A revised payload may contain facts absent from its original release.
        available = case(
            (stat.updated_at > stat.created_at, func.greatest(stat.available_at, stat.updated_at)),
            else_=func.coalesce(stat.available_at, stat.observed_at),
        )
        statement = statement.add_columns(stat.stats, available).outerjoin(
            stat, (stat.game_id == Game.id) & (stat.team_id == team_id),
        )
    eligible = (Game.status == "completed") & ((Game.start_time < cutoff) | Game.start_time.is_(None))
    statement = statement.where(eligible if prediction_id is None else eligible | (Game.id == prediction_id))
    candidates, times, boxes = [], {}, {}
    for row in session.execute(statement):
        game = basketball_candidate(*row[:13])
        candidates.append(game)
        known_at, home_stats, home_known, away_stats, away_known = row[13:]
        if known_at is not None:
            times[game.id] = known_at
        for team, payload, known in (
            (game.home_id, home_stats, home_known), (game.away_id, away_stats, away_known),
        ):
            if team and payload and known is not None:
                boxes[game.id, team] = BoxScore(known, _stat_values(payload))
    rows = build_feature_rows(candidates, cutoff=cutoff, result_times=times, boxes=boxes,
                              prediction_ids=() if prediction_id is None else (str(prediction_id),))
    return rows if prediction_id is None else tuple(row for row in rows if row.game_id == str(prediction_id))
