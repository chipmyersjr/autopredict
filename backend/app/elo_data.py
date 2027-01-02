"""Read canonical NCAA basketball results and market evidence for Elo."""

from collections import defaultdict
from datetime import datetime

from sqlalchemy import column, func, literal, select, table
from sqlalchemy.orm import Session, aliased

from app.elo import EloSnapshot, GameCandidate, MarketLine, freeze_snapshot
from app.historical_identity import basketball_day
from app.models import Game, HistoricalConflict, HistoricalLine, QuoteObservation, TeamSeason


def _division_i(division: str | None) -> bool | None:
    if division is None:
        return None
    label = "".join(c for c in division.lower() if c.isalnum()).removeprefix("ncaa")
    if label in {"i", "1", "di", "d1", "divisioni", "division1"}:
        return True
    if label in {"ii", "iii", "2", "3", "dii", "diii", "d2", "d3", "divisionii",
                 "divisioniii", "division2", "division3", "naia", "njcaa", "nondivisioni", "nond1"}:
        return False
    return None


def basketball_candidates_statement(*, start_season: int, end_season: int | None = None):
    """Select canonical fixtures with the division and conflict evidence used by Elo."""
    home, away = aliased(TeamSeason), aliased(TeamSeason)
    conflicted = select(HistoricalConflict.id).where(
        HistoricalConflict.game_id == Game.id, HistoricalConflict.league == Game.league,
        HistoricalConflict.resolved_at.is_(None),
    ).exists()
    pairs = select(table("basketball_fixture_pairs", column("source_id"), column("canonical_id"),
                         column("status"))).cte("reconciled_pairs")
    verified = select(pairs.c.source_id, pairs.c.canonical_id).where(pairs.c.status == "verified").cte()
    disputed = select(pairs.c.source_id).where(pairs.c.status != "verified").union(
        select(pairs.c.canonical_id).where(pairs.c.status != "verified"))
    statement = (
        select(Game.id, Game.season, basketball_day(), Game.start_time, Game.home_team_id, Game.away_team_id,
               Game.home_score, Game.away_score, Game.neutral_site, Game.status,
               home.division, away.division, conflicted | Game.id.in_(disputed))
        .select_from(Game)
        .outerjoin(home, (home.team_id == Game.home_team_id) & (home.season == Game.season)
                   & (home.league == Game.league))
        .outerjoin(away, (away.team_id == Game.away_team_id) & (away.season == Game.season)
                   & (away.league == Game.league))
        .where(Game.league == "ncaab", Game.season >= start_season,
               Game.id.not_in(select(verified.c.source_id)))
    )
    if end_season is not None:
        statement = statement.where(Game.season <= end_season)
    return statement, verified


def basketball_candidate(game_id, season, day, tip, home_id, away_id, home_score, away_score,
                         neutral, status, home_division, away_division, conflict):
    divisions = (_division_i(home_division), _division_i(away_division))
    division_i = False if False in divisions else (None if None in divisions else True)
    return GameCandidate(
        str(game_id), season, day, tip, str(home_id) if home_id else None, str(away_id) if away_id else None,
        home_score, away_score, neutral, status == "completed", division_i, conflict,
    )


def load_elo_snapshot(session: Session, *, start_season: int, cutoff: datetime,
                      include_market: bool = True, end_season: int | None = None) -> EloSnapshot:
    """Freeze one statement's view even when imports are writing concurrently."""
    statement, verified = basketball_candidates_statement(start_season=start_season, end_season=end_season)
    if include_market:
        market = select(
            HistoricalLine.game_id, HistoricalLine.id, HistoricalLine.provider, HistoricalLine.book,
            HistoricalLine.line_kind, HistoricalLine.home_spread, HistoricalLine.home_price,
            HistoricalLine.away_price, HistoricalLine.known_at,
        ).union_all(select(
            QuoteObservation.game_id, QuoteObservation.id, literal("odds"), QuoteObservation.bookmaker,
            literal("reported"), QuoteObservation.home_line, QuoteObservation.home_price,
            QuoteObservation.away_price,
            # A quote cannot be known to this application before it was fetched.
            func.greatest(QuoteObservation.source_timestamp, QuoteObservation.fetched_at),
        )).subquery()
        market = select(func.coalesce(verified.c.canonical_id, market.c.game_id).label("game_id"),
                        *(c for c in market.c if c.key != "game_id")).select_from(
            market.outerjoin(verified, verified.c.source_id == market.c.game_id)).subquery()
        statement = statement.add_columns(
            market.c.id, market.c.provider, market.c.book, market.c.line_kind, market.c.home_spread,
            market.c.home_price, market.c.away_price, market.c.known_at,
        ).outerjoin(market, (market.c.game_id == Game.id) & (Game.status == "completed"))
    else:
        statement = statement.where(Game.status == "completed")
    candidates = {}
    lines = defaultdict(list)
    for (game_id, season, day, tip, home_id, away_id, home_score, away_score, neutral, status,
         home_division, away_division, conflict, *market_row) in session.execute(statement):
        key = str(game_id)
        if key not in candidates:
            candidates[key] = basketball_candidate(
                game_id, season, day, tip, home_id, away_id, home_score, away_score,
                neutral, status, home_division, away_division, conflict)
        if market_row and market_row[0] is not None:
            line_id, provider, book, kind, spread, home_price, away_price, known_at = market_row
            lines[key].append(MarketLine(str(line_id), provider, book, kind, float(spread),
                                         float(home_price) if home_price is not None else None,
                                         float(away_price) if away_price is not None else None, known_at))
    return freeze_snapshot(candidates.values(), cutoff, lines)
