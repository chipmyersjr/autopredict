"""Basketball discovery normalization for admitted Odds API refresh stages.

Events and odds use the same provider identity, without aliases or fuzzy joins.
HTTP dispatch, spread observations and explicit score updates belong to their
respective refresh stages; discovery never infers results or cancellations.
"""

from sqlalchemy import select

from app.cfbd_import import identity, name, timestamp
from app.ingress import PACIFIC, ProviderError
from app.models import Game, ProviderGameLink, QuoteObservation


def normalize(row):
    external = identity(row["id"])
    if row.get("sport_key", "basketball_ncaab") != "basketball_ncaab":
        raise ValueError("wrong_sport")
    home, away = name(row["home_team"]), name(row["away_team"])
    if home == away:
        raise ValueError("ambiguous_teams")
    kickoff = timestamp(row["commence_time"])
    local = kickoff.astimezone(PACIFIC)
    return dict(external=external, home=home, away=away, kickoff=kickoff,
                season=local.year + (local.month >= 7))


class BasketballImporter:
    def __init__(self, owner):
        self.owner = owner

    def apply(self, rows, window, *, fetched_at=None):
        """Upsert a successful events or odds response in a fenced transaction.

        Only current-week rows discover new games. Known IDs can move outside
        the window. Identical duplicate identities are collapsed; contradictory
        duplicate identities or tipoffs are quarantined before any writes.
        Missing rows leave stored games untouched. Bookmakers are intentionally
        irrelevant to discovery, so games without usable odds still persist.
        """
        if not isinstance(rows, list):
            raise ProviderError("invalid_events")
        fetched = fetched_at or self.owner.clock()
        outcome = dict(status="fetched-and-applied", applied=0, excluded=0, quarantined=0)
        indexed, invalid = {}, []
        for index, row in enumerate(rows):
            try:
                data = normalize(row)
                indexed.setdefault(data["external"], []).append((index, data))
            except (KeyError, TypeError, ValueError, AttributeError):
                invalid.append(dict(provider="odds", league="ncaab", index=index,
                                    reason="invalid_required_field"))
        with self.owner.transaction() as (session, run):
            failures = list(run.item_failures or []) + invalid
            outcome["quarantined"] = len(invalid)
            for external, entries in indexed.items():
                data = entries[0][1]
                reason = None
                if any(other != data for _, other in entries):
                    reason = "conflicting_event"
                link = session.scalar(select(ProviderGameLink).where(
                    ProviderGameLink.provider == "odds", ProviderGameLink.league == "ncaab",
                    ProviderGameLink.external_id == external))
                if link and (link.home_identity, link.away_identity) != (data["home"], data["away"]):
                    reason = "identity_conflict"
                if reason:
                    failures.extend(dict(provider="odds", league="ncaab", index=index, reason=reason)
                                    for index, _ in entries)
                    outcome["quarantined"] += len(entries)
                    continue
                if link is None and not window.contains(data["kickoff"]):
                    outcome["excluded"] += 1
                    continue
                if link and link.fetched_at >= fetched:
                    continue
                game = session.get(Game, link.game_id) if link else Game(
                    league="ncaab", status="scheduled", home_team=data["home"], away_team=data["away"])
                changed = link is None or game.start_time != data["kickoff"] or game.season != data["season"]
                if link and game.start_time != data["kickoff"]:
                    # A saved quote described the old tipoff. Preserve its audit
                    # and selection IDs while withdrawing the old projection.
                    for market in game.markets:
                        if market.status == "active":
                            market.status = "closed"
                        for selection in market.selections:
                            selection.is_active = False
                    for quote in session.scalars(select(QuoteObservation).where(
                            QuoteObservation.game_id == game.id, QuoteObservation.is_current)):
                        quote.is_current = False
                game.start_time, game.season, game.week = data["kickoff"], data["season"], None
                session.add(game)
                session.flush()
                if link is None:
                    link = ProviderGameLink(provider="odds", league="ncaab", external_id=external,
                                            game_id=game.id, home_identity=data["home"],
                                            away_identity=data["away"], source_state="discovered")
                    session.add(link)
                link.season, link.week = data["season"], None
                link.source_kickoff, link.fetched_at = data["kickoff"], fetched
                run.data_changed = run.data_changed or changed
                outcome["applied"] += 1
            run.item_failures = failures
        if outcome["quarantined"]:
            outcome["status"] = "rejected/quarantined"
        return outcome
