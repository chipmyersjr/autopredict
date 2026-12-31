"""Persist CBBD history using canonical identities and research-only lines."""

from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from app.basketball_schedule import BasketballScheduleImporter, cbbd_record
from app.cfbd_import import name, positive_int
from app.historical_identity import record_conflict
from app.hoopr_records import _hash, _json_value, _membership, _timestamp, _upsert
from app.models import (Game, HistoricalLine, HistoricalRecord, Player, PlayerGameStat,
                        ProviderGameLink, ProviderPlayerLink, TeamGameStat)


def _payload(row):
    if not isinstance(row, dict):
        raise ValueError
    result = _json_value(row)
    _hash(result)
    return result


def normalized_rows(dataset, rows):
    """Detect contradictory copies of a game before applying any in the slice."""
    if dataset != "games":
        return rows
    by_id, invalid = {}, []
    for row in rows:
        try:
            record = cbbd_record(row)
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            invalid.append(None)
        else:
            by_id.setdefault(record.identity.external_id, {})[record] = row
    return [*by_id.values(), *invalid]


def apply_row(session, dataset, season, row, run_id, fetched_at):
    try:
        if dataset == "games":
            if row is None:
                return "invalid_row"
            if len(row) > 1:
                record_conflict(session, provider="cbbd", external_id=next(iter(row)).identity.external_id,
                                reason="conflicting_event", sync_run_id=run_id,
                                evidence={"records": sorted(repr(record) for record in row)})
                return "conflicting_event"
            record, raw = next(iter(row.items()))
            if record.identity.season != season:
                return "row_season_mismatch"
            reason, _ = BasketballScheduleImporter.apply_source_record(
                session, record, fetched_at, sync_run_id=run_id)
            if reason is None:
                link = _game_link(session, record.identity.external_id)
                if link is not None:
                    game = session.get(Game, link.game_id)
                    for side in ("home", "away"):
                        conference = raw.get(f"{side}Conference")
                        if isinstance(conference, str) and conference and "\x00" not in conference and len(conference) <= 255:
                            _membership(session, getattr(game, f"{side}_team_id"), season, conference, None)
            return reason

        row = _payload(row)
        external = str(positive_int(row.get("gameId", row.get("id"))))
        if row.get("season", season) != season:
            return "row_season_mismatch"
        link = _game_link(session, external)
        if link is None or link.season != season:
            _record(session, dataset, season, external, row, None)
            return "unresolved_dependency"
        game = session.get(Game, link.game_id)
        if dataset == "lines":
            return _lines(session, game, row)
        _record(session, dataset, season, external, row, game.id)
        return _stats(session, dataset, game, link, row, fetched_at)
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        return "invalid_row"


def _game_link(session, external):
    return session.scalar(select(ProviderGameLink).where(
        ProviderGameLink.league == "ncaab", ProviderGameLink.provider == "cbbd",
        ProviderGameLink.external_id == external))


def _record(session, dataset, season, external, row, game_id):
    _upsert(session, HistoricalRecord, dict(
        league="ncaab", dataset=dataset, provider="cbbd", source_key=f"{season}:{external}",
        season=season, game_id=game_id, payload=row, content_hash=_hash(row),
        as_of=_timestamp(row.get("availableAt")),
    ), ("league", "dataset", "provider", "source_key"), ("game_id", "payload", "content_hash", "as_of"))


def _spread(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    if number.is_finite() and abs(number) < 10000 and number == round(number, 2):
        return number
    return None


def _lines(session, game, row):
    lines = row.get("lines")
    if not isinstance(lines, list) or len(lines) > 100:
        return "invalid_lines"
    written, invalid = False, False
    for line in lines:
        if not isinstance(line, dict):
            invalid = True
            continue
        book = line.get("provider")
        if not isinstance(book, str) or not book.strip() or len(book) > 128:
            invalid = True
            continue
        for field, kind in (("spread", "reported"), ("spreadOpen", "opening")):
            spread = _spread(line.get(field))
            if spread is None:
                invalid |= line.get(field) is not None
                continue
            payload = dict(line)
            session.execute(insert(HistoricalLine).values(
                game_id=game.id, provider="cbbd", book=book.strip(), line_kind=kind,
                home_spread=spread, content_hash=_hash(payload), payload=payload,
            ).on_conflict_do_nothing(constraint="uq_historical_line_content"))
            written = True
    if invalid:
        return "invalid_lines"
    return None if written else "missing_lines"


def _stats(session, dataset, game, link, row, fetched_at):
    teams = row.get("teams")
    if not isinstance(teams, list) or len(teams) > 2 or not teams:
        return "unavailable_box_score_shape"
    identities = {link.home_identity: game.home_team_id, link.away_identity: game.away_team_id}
    player_feed = dataset == "player_stats"
    gap = None
    for team in teams:
        if not isinstance(team, dict) or (team_id := identities.get(str(team.get("teamId")))) is None:
            gap = "unresolved_dependency"
            continue
        if not player_feed:
            if not isinstance(team.get("stats"), dict) or not team["stats"]:
                gap = "missing_box_score"
                continue
            _stat(session, TeamGameStat, ("game_id", "team_id"), fetched_at,
                  game_id=game.id, team_id=team_id, stats=team["stats"],
                  available_at=_timestamp(team.get("availableAt") or row.get("availableAt")))
            continue
        players = team.get("players")
        if not isinstance(players, list) or not players or len(players) > 100:
            gap = "missing_box_score"
            continue
        for row in players:
            try:
                external = str(positive_int(row["athleteId"] if "athleteId" in row else row["playerId"]))
                label = name(row.get("name") or row.get("athlete"))
                stats = row["stats"]
                if not isinstance(stats, dict) or not stats:
                    raise ValueError
            except (KeyError, TypeError, ValueError, AttributeError):
                gap = "invalid_box_score"
                continue
            player = session.scalar(select(ProviderPlayerLink).where(
                ProviderPlayerLink.league == "ncaab", ProviderPlayerLink.provider == "cbbd",
                ProviderPlayerLink.external_id == external))
            if player is None:
                canonical = Player(league="ncaab", name=label)
                session.add(canonical)
                session.flush()
                player = ProviderPlayerLink(league="ncaab", provider="cbbd", external_id=external,
                                            player_id=canonical.id)
                session.add(player)
            _stat(session, PlayerGameStat, ("game_id", "player_id"), fetched_at,
                  game_id=game.id, team_id=team_id, player_id=player.player_id, stats=stats,
                  available_at=_timestamp(row.get("availableAt")))
    return gap


def _stat(session, model, keys, fetched_at, **values):
    stmt = insert(model).values(**values, source="cbbd", observed_at=fetched_at)
    available = func.coalesce(stmt.excluded.available_at, model.available_at)
    session.execute(stmt.on_conflict_do_update(
        index_elements=keys, set_={"stats": stmt.excluded.stats, "observed_at": fetched_at,
                                   "available_at": available, "updated_at": func.now()},
        where=(model.source == "cbbd") & (model.stats.is_distinct_from(stmt.excluded.stats)
                                         | model.available_at.is_distinct_from(available)),
    ))
