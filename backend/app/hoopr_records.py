"""Project ESPN season rows into canonical games and source-keyed history."""

from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
import json
from math import isfinite

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from app.cfbd_import import identity, name
from app.historical_identity import (
    BasketballIdentity, record_conflict, record_historical_final, resolve_basketball_game,
)
from app.ingress import PACIFIC
from app.models import (
    Conference, HistoricalRecord, Player, PlayerGameStat, ProviderGameLink, ProviderPlayerLink,
    ProviderTeamLink, Team, TeamGameStat, TeamSeason, TeamSnapshot,
)


LEAGUE = "ncaab"
SOURCE = "hoopr"
PROVIDER = "espn"


def _first(row, *fields):
    return next((row[field] for field in fields if row.get(field) not in (None, "")), None)


def _identity(value):
    if isinstance(value, float):
        # Legacy CSVs serialize nullable integral columns as doubles. Large play
        # IDs must come through as text or exact Parquet integers.
        if isfinite(value) and value.is_integer() and 0 < value < 2**53:
            value = int(value)
        else:
            raise ValueError("invalid_identity")
    if isinstance(value, str) and value.endswith(".0") and value[:-2].isascii() and value[:-2].isdigit():
        value = value[:-2]
    external = identity(value)
    if "\x00" in external or (external.isascii() and external.isdigit() and int(external) == 0):
        raise ValueError("invalid_identity")
    return external


def _optional_id(row, *fields):
    value = _first(row, *fields)
    return _identity(value) if value is not None else None


def _text(value, limit=255):
    if isinstance(value, str) and 0 < len(value.strip()) <= limit and "\x00" not in value:
        return value.strip()
    return None


def _timestamp(value):
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(value)
        return parsed if parsed.utcoffset() is not None else None
    except (TypeError, ValueError, OverflowError):
        return None


def _boolean(value):
    if type(value) is bool:
        return value
    if isinstance(value, str):
        return {"true": True, "false": False}.get(value.strip().lower())
    return None


def _score(value):
    if type(value) is float and isfinite(value) and value.is_integer():
        value = int(value)
    if isinstance(value, str):
        digits = value.removesuffix(".0")
        value = int(digits) if digits.isascii() and digits.isdigit() and len(digits) <= 10 else None
    return value if type(value) is int and 0 <= value < 2**31 else None


def _json_value(value):
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value) if value.is_finite() else None
    if isinstance(value, float) and not isfinite(value):
        return None
    if isinstance(value, dict):
        return {_json_value(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    if isinstance(value, str) and "\x00" in value:
        raise ValueError("invalid_payload_text")
    return value


def _hash(row):
    return sha256(json.dumps(row, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()).hexdigest()


def _link(session, model, external):
    if external is None:
        return None
    return session.scalar(select(model).where(
        model.league == LEAGUE, model.provider == PROVIDER, model.external_id == external,
    ))


def _entity(session, model, link_model, key, external, label):
    link = _link(session, link_model, external)
    if link is not None:
        return getattr(link, key)
    if external is None or label is None:
        return None
    entity = model(league=LEAGUE, name=label)
    session.add(entity)
    session.flush()
    session.add(link_model(league=LEAGUE, provider=PROVIDER, external_id=external, **{key: entity.id}))
    return entity.id


def _membership(session, team_id, season, conference, division, *, fallback_division=None):
    if team_id is None or (conference is None and division is None):
        return
    membership = session.get(TeamSeason, (team_id, season))
    if membership is None:
        membership = TeamSeason(league=LEAGUE, team_id=team_id, season=season)
        session.add(membership)
    if conference is not None:
        saved = session.scalar(select(Conference).where(
            Conference.league == LEAGUE, Conference.name == conference,
        ))
        if saved is None:
            saved = Conference(league=LEAGUE, name=conference)
            session.add(saved)
            session.flush()
        membership.conference_id = saved.id
    if division is not None:
        membership.division = division
    elif membership.division is None:
        membership.division = fallback_division


def _schedule_identity(row, season, external):
    home = _identity(row["home_id"])
    away = _identity(row["away_id"])
    if home == away:
        raise ValueError("identical_provider_teams")
    home_name = name(_first(row, "home_display_name", "home_name"))
    away_name = name(_first(row, "away_display_name", "away_name"))
    tip = None
    if _boolean(row.get("time_valid")) is True:
        times = (_timestamp(row.get(field)) for field in ("game_date_time", "date", "start_date"))
        tip = next((candidate for candidate in times if candidate is not None), None)
    if tip is not None:
        day = tip.astimezone(PACIFIC).date()
    else:
        day_value = _first(row, "game_date", "date", "start_date", "game_date_time")
        day = date.fromisoformat(str(day_value)[:10])
    return BasketballIdentity(
        provider=PROVIDER, external_id=external, season=season, game_date=day, start_time=tip,
        home_identity=home, away_identity=away, home_name=home_name, away_name=away_name,
        venue=_text(_first(row, "venue_full_name", "venue")),
        neutral_site=_boolean(row.get("neutral_site")),
    )


def _schedule(session, identity_row, row, run_id, fetched_at):
    previous = _link(session, ProviderGameLink, identity_row.external_id)
    if previous is not None and previous.season != identity_row.season:
        record_conflict(session, provider=PROVIDER, external_id=previous.external_id, reason="season_mismatch",
                        evidence={"stored_season": previous.season, "reported_season": identity_row.season},
                        game_id=previous.game_id, sync_run_id=run_id)
        return None, "unresolved_game"
    for external, label in ((identity_row.home_identity, identity_row.home_name),
                            (identity_row.away_identity, identity_row.away_name)):
        _entity(session, Team, ProviderTeamLink, "team_id", external, label)
    result = resolve_basketball_game(session, identity_row, fetched_at=fetched_at, sync_run_id=run_id)
    if result is None:
        return None, "unresolved_game"
    game, link, _ = result
    source_time = _timestamp(row.get("updated_at"))
    link.source_game_date = identity_row.game_date
    link.source_kickoff = identity_row.start_time
    link.source_timestamp = source_time
    link.source_state = _text(row.get("status_type_name"), 64) or "discovered"
    link.neutral_site = identity_row.neutral_site
    link.fetched_at = fetched_at
    if game.venue is None:
        game.venue = identity_row.venue
    if game.neutral_site is None:
        game.neutral_site = identity_row.neutral_site
    if (game.start_time is None and identity_row.start_time is not None
            and game.game_date == identity_row.game_date):
        game.start_time, game.date_precision = identity_row.start_time, "exact"
    completed = _boolean(row.get("status_type_completed"))
    explicit_final = link.source_state in {"STATUS_FINAL", "STATUS_FINAL_OVERTIME"}
    if completed is not True and (completed is not None or not explicit_final):
        return game.id, None
    scores = _score(row.get("home_score")), _score(row.get("away_score"))
    if None in scores or scores[0] == scores[1]:
        return game.id, "missing_final_scores"
    record_historical_final(session, game, link, scores=scores, sync_run_id=run_id, fetched_at=fetched_at,
                            source_timestamp=source_time)
    if (game.status, game.home_score, game.away_score) != ("completed", *scores):
        return game.id, "contradictory_result"
    return game.id, None


def _upsert(session, model, values, keys, mutable, *, same_source=False):
    stmt = insert(model).values(**values)
    changed = [getattr(model, col).is_distinct_from(getattr(stmt.excluded, col)) for col in mutable]
    condition = or_(*changed)
    if same_source:
        condition &= model.source == SOURCE
    return session.execute(stmt.on_conflict_do_update(
        index_elements=keys, set_={**{col: getattr(stmt.excluded, col) for col in mutable},
                                   "updated_at": func.now()}, where=condition,
    ))


def _source_key(season, key):
    # Season is part of the provider key for all seasonal feeds. The natural
    # keys below let corrections update existing payload IDs.
    key = json.dumps([season, *key], separators=(",", ":"))
    return key if len(key) <= 255 else _hash(key)


def _record(session, asset, payload, key, as_of, *, game_id=None, team_id=None, player_id=None):
    values = dict(league=LEAGUE, dataset=asset.dataset, provider=SOURCE, season=asset.season,
                  source_key=_source_key(asset.season, key), as_of=as_of,
                  payload=payload, content_hash=_hash(payload), game_id=game_id, team_id=team_id,
                  player_id=player_id)
    _upsert(session, HistoricalRecord, values, ("league", "dataset", "provider", "source_key"),
            ("content_hash", "payload", "as_of", "game_id", "team_id", "player_id"))


def apply_hoopr_row(session, asset, row, run_id, fetched_at):
    """Return a fixed gap reason, or None for an applied source row."""
    dataset = asset.dataset
    try:
        row = _json_value(row)
        _hash(row)
        season = _first(row, "season")
        if season is not None and _score(season) != asset.season:
            return "row_season_mismatch"
        game_external = _optional_id(row, "game_id", "id") if dataset == "schedule" else _optional_id(row, "game_id")
        team_external = _optional_id(row, "espn_team_id", "team_id")
        player_external = _optional_id(row, "athlete_id", "player_id")
    except (TypeError, ValueError, OverflowError):
        return "invalid_row"

    observed = _timestamp(row.get("observed_at"))
    available = _timestamp(row.get("available_at"))
    as_of = available or _timestamp(row.get("as_of"))
    if dataset == "schedule":
        if game_external is None:
            return "missing_game_identity"
        try:
            normalized = _schedule_identity(row, asset.season, game_external)
            if "\x00" in normalized.home_name or "\x00" in normalized.away_name:
                raise ValueError
        except (KeyError, ValueError, OverflowError):
            game_id, gap = None, "incomplete_schedule"
        else:
            game_id, gap = _schedule(session, normalized, row, run_id, fetched_at)
        _record(session, asset, row, (game_external,), as_of, game_id=game_id)
        return gap

    game_link = _link(session, ProviderGameLink, game_external)
    game_id = game_link.game_id if game_link is not None and game_link.season == asset.season else None
    team_label = _text(_first(row, "espn_display_name", "team_display_name", "team_name"))
    team_link = _link(session, ProviderTeamLink, team_external)
    team_id = team_link.team_id if team_link else None
    if dataset == "team_crosswalk":
        if team_id is None:
            team_id = _entity(session, Team, ProviderTeamLink, "team_id", team_external, team_label)
        conference = _text(row.get("espn_conference"))
        division = _text(row.get("division"), 32)
        # The crosswalk's season-specific ESPN conference comes from the D-I group tree.
        _membership(session, team_id, asset.season, conference, division,
                    fallback_division="D-I" if conference else None)
    player_label = _text(_first(row, "athlete_display_name", "full_name", "display_name", "athlete_short_name"))
    if dataset in {"player_core", "player_box", "rosters", "game_rosters"}:
        player_id = _entity(session, Player, ProviderPlayerLink, "player_id", player_external, player_label)
    else:
        player = _link(session, ProviderPlayerLink, player_external)
        player_id = player.player_id if player else None
    if dataset in {"team_box", "player_box"}:
        return _box_score(session, asset, row, game_link, team_external, player_external,
                          game_id, team_id, player_id, observed, available)

    key = _optional_key(dataset, row, game_external, team_external, player_external)
    _record(session, asset, row, key, as_of, game_id=game_id, team_id=team_id, player_id=player_id)
    if dataset == "standings" and team_id is not None:
        period = _text(str(_first(row, "source_period", "group_id") or "season"), 128)
        if period is not None:
            values = dict(team_id=team_id, season=asset.season, kind="standings", source=SOURCE,
                          source_period=period, as_of=as_of, payload=row)
            _upsert(session, TeamSnapshot, values, ("team_id", "season", "kind", "source", "source_period"),
                    ("as_of", "payload"))
    if ((game_external is not None and game_id is None) or
            (team_external is not None and team_id is None) or
            (player_external is not None and dataset in {"player_core", "rosters", "game_rosters"}
             and player_id is None)):
        return "unresolved_dependency"
    return None


def _box_score(session, asset, payload, game_link, team_external, player_external,
               game_id, team_id, player_id, observed, available):
    player_box = asset.dataset == "player_box"
    key = _optional_key(asset.dataset, payload, _optional_id(payload, "game_id"), team_external, player_external)
    if game_id is not None and team_id is not None and (not player_box or player_id is not None):
        if team_external in (game_link.home_identity, game_link.away_identity):
            values = dict(game_id=game_id, team_id=team_id, source=SOURCE, stats=payload,
                          observed_at=observed, available_at=available)
            model, keys = TeamGameStat, ("game_id", "team_id")
            if player_box:
                model, keys = PlayerGameStat, ("game_id", "player_id")
                values["player_id"] = player_id
            written = _upsert(session, model, values, keys, ("stats", "observed_at", "available_at"),
                              same_source=True)
            if written.rowcount == 0 and session.get(model, tuple(values[key] for key in keys)).source != SOURCE:
                _record(session, asset, payload, key, available, game_id=game_id, team_id=team_id,
                        player_id=player_id)
            else:
                # An earlier pass may have preserved this row without its
                # canonical foreign keys. Repair those links in the same batch.
                digest = _hash(payload)
                session.execute(update(HistoricalRecord).where(
                    HistoricalRecord.league == LEAGUE, HistoricalRecord.dataset == asset.dataset,
                    HistoricalRecord.provider == SOURCE,
                    HistoricalRecord.source_key == _source_key(asset.season, key),
                    or_(HistoricalRecord.game_id.is_distinct_from(game_id),
                        HistoricalRecord.team_id.is_distinct_from(team_id),
                        HistoricalRecord.player_id.is_distinct_from(player_id),
                        HistoricalRecord.content_hash.is_distinct_from(digest),
                        HistoricalRecord.as_of.is_distinct_from(available)),
                ).values(game_id=game_id, team_id=team_id, player_id=player_id, payload=payload,
                         content_hash=digest, as_of=available))
            return None
    _record(session, asset, payload, key, available, game_id=game_id, team_id=team_id, player_id=player_id)
    return "unresolved_dependency"


def _optional_key(dataset, row, game, team, player):
    if dataset in {"pbp", "shots"}:
        for field in ("play_id", "id", "sequence_number"):
            play = row.get(field)
            if game is not None and (type(play) is int or
                                     (isinstance(play, str) and play.isascii() and play.isdigit())):
                return game, str(play)
    if dataset in {"team_crosswalk", "player_core"}:
        external = team if dataset == "team_crosswalk" else player
        if external is not None:
            return (external,)
    if dataset in {"player_season_stats", "team_season_stats"} and (team is not None or player is not None):
        return team, player, row.get("category"), _first(row, "stat_name", "name")
    if dataset in {"rosters", "game_rosters", "standings", "team_box", "player_box"} and (
        team is not None or player is not None
    ):
        return game, team, player, _first(row, "source_period", "group_id")
    return (_hash(row),)
