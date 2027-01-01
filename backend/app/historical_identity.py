"""Resolve normalized basketball records before writing dependent historical data."""

from dataclasses import dataclass
from datetime import date, datetime
from hashlib import sha256
import json
import re

from sqlalchemy import Date, and_, case, func, or_, select
from sqlalchemy.dialects.postgresql import insert

from app.ingress import PACIFIC
from app.models import (
    Game, GameResultChange, HistoricalConflict, HistoricalRecord, HistoricalSyncRun, ProviderGameLink, ProviderTeamLink,
    QuoteObservation,
)


@dataclass(frozen=True)
class BasketballIdentity:
    provider: str
    external_id: str
    season: int
    home_identity: str
    away_identity: str
    home_name: str
    away_name: str
    game_date: date
    start_time: datetime | None = None
    venue: str | None = None
    neutral_site: bool | None = None


def basketball_day():
    return case((Game.date_precision == "day", Game.game_date),
                else_=func.timezone(str(PACIFIC), Game.start_time).cast(Date))


def lock_basketball_identity(session):
    # Serialize the lookup and write across providers, including when no game
    # exists yet. The caller keeps the transaction short and performs no I/O.
    session.execute(select(func.pg_advisory_xact_lock(13001, 1)))


def _fixture_alias(label):
    return tuple("state" if word == "st" else word
                 for word in re.findall(r"\w+", label.casefold().replace("’", "'")))


def basketball_crosswalk_aliases(session, season):
    rows = session.execute(select(HistoricalRecord.team_id, HistoricalRecord.payload).where(
        HistoricalRecord.league == "ncaab", HistoricalRecord.provider == "hoopr",
        HistoricalRecord.dataset == "team_crosswalk", HistoricalRecord.season == season,
        HistoricalRecord.team_id.is_not(None),
    ))
    aliases = {}
    for team_id, payload in rows:
        for field in ("espn_location", "espn_display_name", "espn_pbp_name", "fox_team_name"):
            label = payload.get(field)
            if isinstance(label, str) and label.strip():
                aliases.setdefault(_fixture_alias(label), set()).add(team_id)
    return aliases


def link_odds_basketball_fixture(session, game, aliases):
    """Use a crosswalk and an independent exact-tip schedule match to link an Odds game."""
    if (game.league != "ncaab" or game.status != "scheduled" or game.start_time is None
            or (game.home_team_id is not None and game.away_team_id is not None)):
        return False
    home = aliases.get(_fixture_alias(game.home_team), set())
    away = aliases.get(_fixture_alias(game.away_team), set())
    if len(home) != 1 or len(away) != 1 or home == away:
        return False
    home_id, = home
    away_id, = away
    if game.home_team_id not in (None, home_id) or game.away_team_id not in (None, away_id):
        return False
    schedule = select(ProviderGameLink.id).where(
        ProviderGameLink.game_id == Game.id,
        ProviderGameLink.provider.in_(("cbbd", "espn")),
    ).exists()
    venues = set()
    for fixture in session.scalars(select(Game).where(
        Game.id != game.id, Game.league == game.league, Game.season == game.season,
        Game.start_time == game.start_time, Game.status == "scheduled", schedule,
    )):
        venue = _fixture_alias(fixture.venue) if fixture.venue else None
        if (venue and (not game.venue or venue == _fixture_alias(game.venue))
                and aliases.get(_fixture_alias(fixture.home_team)) == home
                and aliases.get(_fixture_alias(fixture.away_team)) == away):
            venues.add(venue)
    if len(venues) != 1:
        return False
    game.home_team_id, game.away_team_id = home_id, away_id
    return True


def record_conflict(session, *, provider, external_id, reason, evidence,
                    game_id=None, sync_run_id=None, refresh_run_id=None):
    """Keep one review record per distinct piece of normalized evidence."""
    fingerprint = sha256(json.dumps(
        {"game_id": str(game_id) if game_id else None, "evidence": evidence},
        sort_keys=True,
    ).encode()).hexdigest()
    session.execute(insert(HistoricalConflict).values(
        league="ncaab", provider=provider, external_id=external_id, reason=reason,
        content_hash=fingerprint, evidence=evidence, game_id=game_id,
        sync_run_id=sync_run_id, refresh_run_id=refresh_run_id,
    ).on_conflict_do_nothing(constraint="uq_historical_conflict_evidence"))


def resolve_basketball_game(session, identity, *, fetched_at, verified_game_id=None,
                            sync_run_id=None, refresh_run_id=None, allow_legacy_odds=False):
    """Return (game, link, created) or quarantine the identity and return None.

    A verified game crosswalk supplies an internal game ID. Otherwise provider
    team links must establish both sides, and inference requires a unique match
    on season, teams, normalized Pacific date and venue. Display names can veto
    a potential duplicate with unlinked legacy data but never establish a link.
    """
    lock_basketball_identity(session)
    if (identity.start_time is not None and
            (identity.start_time.utcoffset() is None
             or identity.start_time.astimezone(PACIFIC).date() != identity.game_date)):
        raise ValueError("invalid_basketball_tipoff")
    link = session.scalar(select(ProviderGameLink).where(
        ProviderGameLink.league == "ncaab", ProviderGameLink.provider == identity.provider,
        ProviderGameLink.external_id == identity.external_id,
    ))
    links = dict(session.execute(select(ProviderTeamLink.external_id, ProviderTeamLink.team_id).where(
        ProviderTeamLink.league == "ncaab", ProviderTeamLink.provider == identity.provider,
        ProviderTeamLink.external_id.in_((identity.home_identity, identity.away_identity)),
    )).all())
    home_id, away_id = links.get(identity.home_identity), links.get(identity.away_identity)

    def reject(reason, candidates=()):
        record_conflict(
            session, provider=identity.provider, external_id=identity.external_id, reason=reason,
            game_id=link.game_id if link else None, sync_run_id=sync_run_id, refresh_run_id=refresh_run_id,
            evidence={"season": identity.season, "date": identity.game_date.isoformat(),
                      "venue": identity.venue, "home_identity": identity.home_identity,
                      "away_identity": identity.away_identity,
                      "candidates": sorted(str(value) for value in candidates)},
        )

    if home_id is not None and home_id == away_id:
        return reject("identical_canonical_teams")
    game = None
    if link or verified_game_id:
        if link and (verified_game_id not in (None, link.game_id) or
                     (link.home_identity, link.away_identity) != (identity.home_identity, identity.away_identity)):
            return reject("provider_identity_conflict", [verified_game_id] if verified_game_id else [])
        game = session.get(Game, link.game_id if link else verified_game_id, with_for_update=True)
        if (game is None or game.league != "ncaab"
                or (home_id is not None and game.home_team_id not in (None, home_id))
                or (away_id is not None and game.away_team_id not in (None, away_id))
                or (home_id is not None and home_id == game.away_team_id)
                or (away_id is not None and away_id == game.home_team_id)):
            return reject("game_crosswalk_conflict", [verified_game_id] if verified_game_id else [])
    else:
        day = basketball_day()
        home_match = or_(Game.home_team_id == home_id, Game.home_team_id.is_(None)) if home_id else True
        away_match = or_(Game.away_team_id == away_id, Game.away_team_id.is_(None)) if away_id else True
        on_date = select(Game).where(
            Game.league == "ncaab", Game.season == identity.season, day == identity.game_date)
        candidates = list(session.scalars(on_date.where(
            or_(
                ((Game.home_team_id == home_id) & (Game.away_team_id == away_id))
                if home_id and away_id else False,
                ((Game.home_team_id == away_id) & (Game.away_team_id == home_id))
                if home_id and away_id else False,
                and_(home_match, away_match, Game.home_team == identity.home_name,
                     Game.away_team == identity.away_name),
            ),
        ).with_for_update()))
        venue = identity.venue.casefold().strip() if identity.venue else None
        plausible = [candidate for candidate in candidates if not candidate.venue or not venue
                     or candidate.venue.casefold().strip() == venue]
        if allow_legacy_odds and not links:
            # Existing odds-only discovery has no team IDs. Keep it available
            # while withholding a possible duplicate of a linked canonical game.
            plausible = [candidate for candidate in plausible
                         if candidate.home_team_id is not None or candidate.away_team_id is not None]
        if not plausible and sync_run_id is not None:
            # IDs assigned by independent feeds can point to separate team
            # rows. Flag a cross-provider collision for review without using
            # display names as a crosswalk or overriding a verified match.
            other_source = select(ProviderGameLink.id).where(
                ProviderGameLink.game_id == Game.id, ProviderGameLink.provider != identity.provider).exists()
            namesakes = session.scalars(on_date.where(
                Game.home_team == identity.home_name, Game.away_team == identity.away_name,
                other_source,
            ).with_for_update())
            collisions = [candidate.id for candidate in namesakes if
                          not candidate.venue or not venue or candidate.venue.casefold().strip() == venue]
            if collisions:
                return reject("unmapped_cross_provider_teams", collisions)
        if plausible:
            if (len(plausible) != 1 or not home_id or not away_id or not venue
                    or not plausible[0].venue
                    or (plausible[0].home_team_id, plausible[0].away_team_id) != (home_id, away_id)):
                return reject("ambiguous_game_identity", [candidate.id for candidate in plausible])
            game = plausible[0]
        if game is None and not (allow_legacy_odds or (home_id and away_id)):
            return reject("unmapped_teams")

    if game is not None and link is None:
        other = session.scalar(select(ProviderGameLink.id).where(
            ProviderGameLink.game_id == game.id, ProviderGameLink.provider == identity.provider,
        ).limit(1))
        if other is not None:
            return reject("multiple_provider_event_ids", [game.id])

    created = game is None
    if created:
        game = Game(
            league="ncaab", season=identity.season, home_team=identity.home_name, away_team=identity.away_name,
            start_time=identity.start_time,
            game_date=identity.game_date if not allow_legacy_odds or identity.start_time is None else None,
            date_precision="day" if identity.start_time is None else "exact",
            status="scheduled", venue=identity.venue, neutral_site=identity.neutral_site,
        )
        session.add(game)
    if home_id is not None:
        game.home_team_id = home_id
    if away_id is not None:
        game.away_team_id = away_id
    if link is None:
        session.flush()
        link = ProviderGameLink(
            provider=identity.provider, league="ncaab", external_id=identity.external_id, game_id=game.id,
            season=identity.season, home_identity=identity.home_identity, away_identity=identity.away_identity,
            source_state="discovered", source_kickoff=identity.start_time, fetched_at=fetched_at,
            source_game_date=identity.game_date if not allow_legacy_odds else None,
        )
        session.add(link)
    return game, link, created


def record_historical_final(session, game, link, *, scores, sync_run_id, fetched_at, source_timestamp=None):
    """Audit initial historical finals. Hold contradictory results for review."""
    if (len(scores) != 2 or any(type(score) is not int or not 0 <= score < 2**31 for score in scores)
            or scores[0] == scores[1]):
        raise ValueError("invalid_basketball_final")
    sync = session.get(HistoricalSyncRun, sync_run_id)
    if sync is None or sync.league != game.league or link.game_id != game.id:
        raise ValueError("invalid_historical_result_provenance")
    return apply_basketball_result(
        session, game, link, new=("completed", *scores), source_state="completed",
        sync_run_id=sync_run_id, fetched_at=fetched_at, source_timestamp=source_timestamp,
    ) == "changed"


def withdraw_basketball_quotes(session, game):
    """Withdraw mutable availability and keep immutable execution evidence."""
    changed = False
    for market in game.markets:
        if market.status == "active":
            market.status = "closed"
            changed = True
        for selection in market.selections:
            if selection.is_active:
                selection.is_active = False
                changed = True
    for quote in session.scalars(select(QuoteObservation).where(
            QuoteObservation.game_id == game.id, QuoteObservation.is_current)):
        quote.is_current = False
        changed = True
    return changed


def apply_basketball_result(session, game, link, *, new, source_state, fetched_at,
                            source_timestamp=None, sync_run_id=None, refresh_run_id=None):
    """Record source-provenanced changes and quarantine contradictory results."""
    old = game.status, game.home_score, game.away_score
    if new == old:
        return "unchanged"
    history = list(session.scalars(select(GameResultChange).where(GameResultChange.game_id == game.id)))
    if any(change.fetched_at > fetched_at or
           (change.provider_game_link_id == link.id and change.source_timestamp is not None
            and source_timestamp is not None and change.source_timestamp > source_timestamp)
           for change in history):
        return "stale"
    if old[0] in {"completed", "canceled"} and new[0] not in {"completed", "canceled"}:
        return "stale"
    if (old[0] in {"canceled", "completed"} and (old[0] != new[0] or any(
            saved is not None and saved != reported for saved, reported in zip(old[1:], new[1:], strict=True)))):
        record_conflict(session, provider=link.provider, external_id=link.external_id,
                        reason="contradictory_result", evidence={"saved": list(old), "reported": list(new)},
                        game_id=game.id, sync_run_id=sync_run_id, refresh_run_id=refresh_run_id)
        return "conflict"
    session.flush()
    session.add(GameResultChange(
        game_id=game.id, run_id=refresh_run_id, historical_sync_run_id=sync_run_id, provider_game_link_id=link.id,
        old_status=old[0], new_status=new[0],
        old_home_score=old[1], old_away_score=old[2], new_home_score=new[1], new_away_score=new[2],
        source_state=source_state, source_timestamp=source_timestamp, fetched_at=fetched_at,
    ))
    game.status, game.home_score, game.away_score = new
    if new[0] in {"completed", "canceled", "in_progress"} or source_state == "postponed":
        withdraw_basketball_quotes(session, game)
    return "changed"
