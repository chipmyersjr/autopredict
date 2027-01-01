"""Basketball discovery normalization for admitted Odds API refresh stages.

Events and odds use the same provider identity, with verified canonical links
where available.
Discovery never infers results or cancellations. Scores only update known IDs;
spread projections reuse the shared OddsImporter with league="ncaab".
"""

from sqlalchemy import select

from app.cfbd_import import identity, name, timestamp
from app.historical_identity import (
    BasketballIdentity, basketball_crosswalk_aliases, link_odds_basketball_fixture,
    lock_basketball_identity, record_conflict, resolve_basketball_game,
    withdraw_basketball_quotes,
)
from app.ingress import PACIFIC, ProviderError
from app.models import Game, GameResultChange, ProviderGameLink
from app.odds_import import OddsImporter, quota_metadata
from app.refresh_admission import AdmissionRejected


def completed_scores(row):
    """Validate an explicit final and two integer scores in provider team order."""
    if row.get("completed") is not True:
        return None
    home, away = name(row["home_team"]), name(row["away_team"])
    scores = row["scores"]
    if (home == away or not isinstance(scores, list) or len(scores) != 2
            or {item["name"] for item in scores} != {home, away}):
        raise ValueError("invalid_final_scores")
    values = {}
    for item in scores:
        value = item["score"]
        if isinstance(value, str) and value.isascii() and value.isdigit():
            value = int(value)
        if type(value) is not int or not 0 <= value < 2**31:
            raise ValueError("invalid_final_scores")
        values[item["name"]] = value
    return values[home], values[away]


def normalize(row):
    external = identity(row["id"])
    if row.get("sport_key", "basketball_ncaab") != "basketball_ncaab":
        raise ValueError("wrong_sport")
    home, away = name(row["home_team"]), name(row["away_team"])
    if home == away:
        raise ValueError("ambiguous_teams")
    kickoff = timestamp(row["commence_time"])
    local = kickoff.astimezone(PACIFIC)
    venue = name(row["venue"]) if row.get("venue") else None
    return dict(external=external, home=home, away=away, kickoff=kickoff,
                season=local.year + (local.month >= 7), venue=venue)


class BasketballImporter:
    def __init__(self, owner):
        self.owner = owner

    async def run_stage(self, clients, stage, window):
        """Each stage has independent admission, accounting and durable writes."""
        try:
            call = self.owner.reserve_call("odds", "basketball/" + stage,
                cost={"events": 0, "scores": 2, "odds": 1}[stage],
                configured=clients.odds_configured)
            self.owner.dispatch(call)
            try:
                rows, headers = await clients.basketball(stage, window)
            except ProviderError as error:
                self.owner.finish_call(call, succeeded=False, http_status=error.status,
                    **(quota_metadata(error.quota, self.owner.clock())
                       if error.reason != "configuration_error" else {}))
                raise
            self.owner.finish_call(call, succeeded=True,
                **quota_metadata(headers, self.owner.clock()))
            if stage == "scores":
                outcome = self.apply_scores(rows)
            elif stage == "odds":
                outcome = OddsImporter(self.owner, clients, league="ncaab").apply(rows, window)
            else:
                outcome = self.apply(rows, window)
        except (ProviderError, AdmissionRejected) as error:
            outcome = dict(status="quota-blocked" if isinstance(error, AdmissionRejected) else "failed",
                           reason=error.reason)
            if error.reason == "configuration_error":
                outcome["reason"] = ("rejected_credentials" if clients.odds_configured else "missing_credentials")
                outcome["required_env"] = "ODDS_API_KEY"
            if isinstance(error, AdmissionRejected):
                retry_at = error.retry_at
            else:
                if error.reason == "provider_rate_limit" and error.quota.get("x-requests-remaining") == "0":
                    outcome["reason"] = "provider_budget"
                retry_at = quota_metadata(error.quota, self.owner.clock()).get("retry_at")
            if retry_at is not None:
                outcome["retry_at"] = retry_at.isoformat()
        with self.owner.transaction() as (_, run):
            run.stage_outcomes = {**(run.stage_outcomes or {}), stage: outcome}
        return outcome

    def apply_scores(self, rows, *, fetched_at=None):
        """Apply confirmed results independently of the discovery week.

        Missing/incomplete results preserve saved state. Audit timestamps fence
        corrections independently of event discovery; no bet settlement occurs.
        """
        if not isinstance(rows, list):
            raise ProviderError("invalid_scores")
        fetched = fetched_at or self.owner.clock()
        outcome = dict(status="fetched-and-applied", applied=0, excluded=0, quarantined=0)
        indexed, invalid = {}, []
        for index, row in enumerate(rows):
            try:
                data = normalize(row)
                scores = completed_scores(row)
                source = timestamp(row["last_update"]) if row.get("last_update") else None
                indexed.setdefault(data["external"], []).append((index, data, scores, source))
            except (KeyError, TypeError, ValueError, AttributeError):
                invalid.append(dict(provider="odds", league="ncaab", index=index,
                                    reason="invalid_score_record"))
        with self.owner.transaction() as (session, run):
            lock_basketball_identity(session)
            failures = list(run.item_failures or []) + invalid
            outcome["quarantined"] = len(invalid)
            for external, entries in indexed.items():
                _, data, scores, source = entries[0]
                link = session.scalar(select(ProviderGameLink).where(
                    ProviderGameLink.provider == "odds", ProviderGameLink.league == "ncaab",
                    ProviderGameLink.external_id == external))
                if (any(entry[1:] != entries[0][1:] for entry in entries)
                        or (link and (link.home_identity, link.away_identity)
                            != (data["home"], data["away"]))):
                    failures.extend(dict(provider="odds", league="ncaab", index=entry[0],
                                         reason="conflicting_score_identity") for entry in entries)
                    outcome["quarantined"] += len(entries)
                    record_conflict(session, provider="odds", external_id=external,
                                    reason="conflicting_score_identity",
                                    evidence={"entries": [
                                        {"home_identity": entry[1]["home"], "away_identity": entry[1]["away"],
                                         "scores": list(entry[2]) if entry[2] is not None else None}
                                        for entry in entries]},
                                    game_id=link.game_id if link else None, refresh_run_id=run.id)
                    continue
                if link is None or scores is None:
                    outcome["excluded"] += 1
                    continue
                history = list(session.scalars(select(GameResultChange).where(
                    GameResultChange.game_id == link.game_id)))
                if any(change.fetched_at >= fetched or
                       (change.source_timestamp is not None and
                        (source is None or change.source_timestamp > source)) for change in history):
                    continue
                game = session.get(Game, link.game_id, with_for_update=True)
                old = game.status, game.home_score, game.away_score
                new = "completed", *scores
                if old != new:
                    if (old[0] == "canceled" or (old[0] == "completed" and any(
                            saved is not None and saved != incoming
                            for saved, incoming in zip(old[1:], scores, strict=True)))):
                        record_conflict(session, provider="odds", external_id=external,
                                        reason="contradictory_result",
                                        evidence={"saved": list(old), "reported": list(new)},
                                        game_id=game.id, refresh_run_id=run.id)
                        # Keep existing same-source audited corrections; a
                        # contradictory result from another source needs review.
                        latest = max(history, key=lambda change: change.fetched_at, default=None)
                        if (old[0] == "canceled" or latest is None or latest.historical_sync_run_id is not None
                                or latest.provider_game_link_id not in (None, link.id)
                                or (latest.new_status, latest.new_home_score, latest.new_away_score) != old):
                            outcome["quarantined"] += 1
                            failures.append(dict(provider="odds", league="ncaab", index=entries[0][0],
                                                 reason="contradictory_result"))
                            continue
                    session.add(GameResultChange(game_id=game.id, run_id=run.id, provider_game_link_id=link.id,
                        old_status=old[0], old_home_score=old[1], old_away_score=old[2],
                        new_status=new[0], new_home_score=new[1], new_away_score=new[2],
                        source_state="completed", source_timestamp=source, fetched_at=fetched))
                    game.status, game.home_score, game.away_score = new
                    run.data_changed = True
                run.data_changed = withdraw_basketball_quotes(session, game) or run.data_changed
                outcome["applied"] += 1
            run.item_failures = failures
        if outcome["quarantined"]:
            outcome["status"] = "rejected/quarantined"
        return outcome

    def apply(self, rows, window, *, fetched_at=None):
        """Upsert a successful events or odds response in a fenced transaction.

        Only rows in the quote window discover new games. Known IDs can move outside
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
            lock_basketball_identity(session)
            failures = list(run.item_failures or []) + invalid
            outcome["quarantined"] = len(invalid)
            aliases_by_season = {}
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
                    record_conflict(session, provider="odds", external_id=external, reason=reason,
                                    evidence={"entries": [
                                        {"home_identity": item["home"], "away_identity": item["away"],
                                         "tipoff": item["kickoff"].isoformat(), "venue": item["venue"]}
                                        for _, item in entries]},
                                    game_id=link.game_id if link else None, refresh_run_id=run.id)
                    failures.extend(dict(provider="odds", league="ncaab", index=index, reason=reason)
                                    for index, _ in entries)
                    outcome["quarantined"] += len(entries)
                    continue
                if link is None and not window.contains(data["kickoff"]):
                    outcome["excluded"] += 1
                    continue
                if link and link.fetched_at >= fetched:
                    continue
                tip_date = data["kickoff"].astimezone(PACIFIC).date()
                resolved = resolve_basketball_game(session, BasketballIdentity(
                    provider="odds", external_id=external, season=data["season"],
                    home_identity=data["home"], away_identity=data["away"],
                    home_name=data["home"], away_name=data["away"], game_date=tip_date,
                    start_time=data["kickoff"], venue=data["venue"],
                ), fetched_at=fetched, refresh_run_id=run.id, allow_legacy_odds=True)
                if resolved is None:
                    failures.append(dict(provider="odds", league="ncaab", index=entries[0][0],
                                         reason="unresolved_canonical_identity"))
                    outcome["quarantined"] += 1
                    continue
                game, resolved_link, created = resolved
                cbbd_owned = session.scalar(select(ProviderGameLink.id).where(
                    ProviderGameLink.game_id == game.id, ProviderGameLink.provider == "cbbd",
                    ProviderGameLink.source_state.is_not(None),
                    ProviderGameLink.source_state != "discovered").limit(1))
                changed = created or link is None
                if cbbd_owned is None and game.start_time != data["kickoff"]:
                    # A saved quote described the old tipoff. Preserve its audit
                    # and selection IDs while withdrawing the old projection.
                    withdraw_basketball_quotes(session, game)
                    changed = True
                if cbbd_owned is None:
                    changed |= game.season != data["season"]
                    game.start_time, game.season, game.week = data["kickoff"], data["season"], None
                    game.date_precision = "exact"
                    if game.game_date is not None:
                        game.game_date = tip_date
                link = resolved_link
                link.season, link.week = data["season"], None
                link.source_kickoff, link.fetched_at = data["kickoff"], fetched
                if game.home_team_id is None or game.away_team_id is None:
                    if game.season not in aliases_by_season:
                        aliases_by_season[game.season] = basketball_crosswalk_aliases(session, game.season)
                    changed |= link_odds_basketball_fixture(session, game, aliases_by_season[game.season])
                run.data_changed = run.data_changed or changed
                outcome["applied"] += 1
            run.item_failures = failures
        if outcome["quarantined"]:
            outcome["status"] = "rejected/quarantined"
        return outcome
