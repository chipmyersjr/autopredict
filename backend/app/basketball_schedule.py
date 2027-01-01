"""Weekly CBBD discovery and result repair against the canonical game store."""

import asyncio
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import or_, select

from app.cbbd import CBBDAdapter, CBBDError
from app.cfbd_import import name, positive_int, timestamp
from app.historical_identity import (
    BasketballIdentity, apply_basketball_result, basketball_day, basketball_crosswalk_aliases,
    _fixture_alias, lock_basketball_identity,
    record_conflict, resolve_basketball_game, withdraw_basketball_quotes,
)
from app.ingress import PACIFIC, pacific_days
from app.models import Game, ProviderGameLink, ProviderTeamLink, RefreshRun, Team


DAY = timedelta(days=1)
EASTERN = ZoneInfo("America/New_York")
STATES = {
    "scheduled": "scheduled", "in_progress": "in_progress", "final": "completed",
    "completed": "completed", "canceled": "canceled", "cancelled": "canceled",
    "postponed": "scheduled",
}


@dataclass(frozen=True)
class ScheduleRecord:
    identity: BasketballIdentity
    source_state: str
    source_time: datetime | None
    scores: tuple[int | None, int | None]


def cbbd_record(row, source_day=None):
    """Normalize nested ScheduleGame and flat GameInfo records."""
    schedule = source_day is not None
    if schedule:
        home, away = row["home"], row["away"]
        home_id, away_id = home["teamId"], away["teamId"]
        home_name, away_name = home["school"], away["school"]
        scores = home.get("points"), away.get("points")
        tip = row.get("tipoff")
        venue = (row.get("venue") or {}).get("name")
        source_time = row.get("statusCheckedAt")
        day = date.fromisoformat(row["basketballDate"]) if row.get("basketballDate") else source_day
    else:
        home_id, away_id = row["homeTeamId"], row["awayTeamId"]
        home_name, away_name = row["homeTeam"], row["awayTeam"]
        scores = row.get("homePoints"), row.get("awayPoints")
        tip, venue = row.get("startDate"), row.get("venue")
        source_time = row.get("updatedAt")
        day = date.fromisoformat(tip[:10]) if tip else None
    state = row["status"].lower()
    if state not in STATES or home_id == away_id:
        raise ValueError("invalid_schedule_record")
    if state in {"final", "completed"}:
        if any(type(score) is not int or not 0 <= score < 2**31 for score in scores) or scores[0] == scores[1]:
            # Schedule status can arrive before the score fields. Keep the
            # game visible while the dated results feed supplies the final.
            scores = (None, None)
    else:
        scores = (None, None)
    tbd = row.get("startTimeTbd", False)
    if type(tbd) is not bool:
        raise ValueError("invalid_tip_precision")
    kickoff = timestamp(tip) if tip and not tbd and state != "postponed" else None
    if kickoff is not None:
        day = kickoff.astimezone(PACIFIC).date()
    if day is None:
        raise ValueError("missing_game_date")
    if any(isinstance(value, str) and "\x00" in value for value in (home_name, away_name, venue)):
        raise ValueError("invalid_display_value")
    neutral = row.get("neutralSite")
    if neutral is not None and type(neutral) is not bool:
        raise ValueError("invalid_neutral_site")
    game = BasketballIdentity(
        provider="cbbd", external_id=str(positive_int(row["gameId" if schedule else "id"])),
        season=positive_int(row["season"]), home_identity=str(positive_int(home_id)),
        away_identity=str(positive_int(away_id)), home_name=name(home_name), away_name=name(away_name),
        game_date=day, start_time=kickoff, venue=name(venue) if venue else None, neutral_site=neutral,
    )
    return ScheduleRecord(game, state, timestamp(source_time) if source_time else None, scores)


def date_spans(days):
    """Group adjacent Pacific dates into half-open ranges."""
    first = end = None
    for day in sorted(days):
        if day != end:
            if first is not None:
                yield first, end
            first = day
        end = day + DAY
    if first is not None:
        yield first, end


class BasketballScheduleImporter:
    def __init__(self, owner, clients):
        self.owner = owner
        self.adapter = CBBDAdapter(clients, owner)

    def missed_result_days(self, first):
        day = basketball_day()
        with self.owner.transaction() as (session, run):
            previous = session.scalar(select(RefreshRun.stage_outcomes["schedule_results"]["through_date"].as_string())
                .where(RefreshRun.league == "ncaab", RefreshRun.id != run.id,
                       RefreshRun.stage_outcomes["schedule_results"]["through_date"].as_string().is_not(None))
                .order_by(RefreshRun.started_at.desc()).limit(1))
            older = set(session.scalars(select(day).where(
                Game.league == "ncaab", day < first, Game.status != "canceled",
                or_(Game.status != "completed", Game.home_score.is_(None), Game.away_score.is_(None))
            ).distinct()))
        start = min(first, date.fromisoformat(previous)) if previous else first
        return older | {start + i * DAY for i in range((first - start).days)}

    async def run(self, window, today, *, seconds):
        outcome = dict(status="fetched-and-applied", applied=0, quarantined=0, schedule_days=0, result_batches=0)
        first = today - 7 * DAY
        end = window.end.astimezone(PACIFIC).date()
        first_eastern = pacific_days(first, end).start.astimezone(EASTERN).date()
        last_eastern = (window.end - timedelta(microseconds=1)).astimezone(EASTERN).date()
        errors = []
        try:
            async with asyncio.timeout(seconds):
                try:
                    for offset in range((last_eastern - first_eastern).days + 1):
                        day = first_eastern + offset * DAY
                        pages = [page async for page in self.adapter.schedule_pages(day)]
                        rows = [row for page in pages for row in page.games]
                        self.apply(rows, outcome, first, end, source_day=day)
                        outcome["schedule_days"] += 1
                        if any(page.coverage.get("unresolvedGames", 0) for page in pages):
                            outcome["coverage_gap"] = True
                except CBBDError as error:
                    errors.append(error)
                if not errors or errors[-1].reason not in {
                        "missing_credentials", "rejected_credentials", "provider_budget",
                        "provider_rate_limit", "deadline_exceeded"}:
                    missed = list(date_spans(self.missed_result_days(first)))
                    for left, right in [(first, today + DAY), *reversed(missed)]:
                        period = pacific_days(left, right)
                        # Date-only source placeholders can precede Pacific
                        # midnight. Filter normalized dates after fetching.
                        async for rows in self.adapter.dated_batches("games", period.start - DAY, period.end):
                            self.apply(rows, outcome, left, right)
                            outcome["result_batches"] += 1
        except CBBDError as error:
            errors.append(error)
        except TimeoutError:
            errors.append(CBBDError("deadline_exceeded"))
        if errors:
            error = errors[-1]
            outcome.update(status="failed", reason=error.reason, message=error.message)
            if error.required_env:
                outcome["required_env"] = error.required_env
            if error.retry_at:
                outcome["retry_at"] = error.retry_at.isoformat()
        elif outcome["quarantined"] or outcome.get("coverage_gap"):
            outcome.update(status="rejected/quarantined", reason="incomplete_coverage")
        else:
            outcome["through_date"] = today.isoformat()
        return outcome

    def apply(self, rows, outcome, first, end, *, source_day=None):
        records, problems = {}, []
        with self.owner.transaction() as (session, run):
            lock_basketball_identity(session)
            fetched = self.owner.clock()
            for index, row in enumerate(rows):
                try:
                    record = cbbd_record(row, source_day)
                    game = record.identity
                    if first <= game.game_date < end:
                        records.setdefault(game.external_id, set()).add(record)
                except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
                    problems.append(dict(provider="cbbd", index=index, reason="invalid_schedule_record"))
            for external, candidates in records.items():
                if len(candidates) != 1:
                    reason = "conflicting_event"
                    record_conflict(session, provider="cbbd", external_id=external, reason=reason,
                                    evidence={"records": sorted(repr(record) for record in candidates)},
                                    refresh_run_id=run.id)
                else:
                    reason = self.apply_record(session, run, next(iter(candidates)), fetched,
                                               schedule=source_day is not None)
                    if reason is None:
                        outcome["applied"] += 1
                if reason:
                    problems.append(dict(provider="cbbd", external_id=external, reason=reason))
            if problems:
                run.item_failures = [*(run.item_failures or []), *problems]
                outcome["quarantined"] += len(problems)

    def apply_record(self, session, run, record, fetched, *, schedule):
        reason, changed = self.apply_source_record(
            session, record, fetched, schedule=schedule, refresh_run_id=run.id)
        run.data_changed = run.data_changed or changed
        return reason

    @staticmethod
    def apply_source_record(session, record, fetched, *, schedule=False,
                            refresh_run_id=None, sync_run_id=None):
        data = record.identity
        previous = session.scalar(select(ProviderGameLink).where(
            ProviderGameLink.league == "ncaab", ProviderGameLink.provider == "cbbd",
            ProviderGameLink.external_id == data.external_id))
        canonical = None
        verified_id = None
        if previous is None and data.start_time is not None:
            espn_game = select(ProviderGameLink.id).where(
                ProviderGameLink.provider == "espn", ProviderGameLink.game_id == Game.id).exists()
            candidates = list(session.scalars(select(Game).where(
                Game.league == "ncaab", Game.season == data.season,
                Game.start_time == data.start_time, espn_game)))
            if candidates:
                # Cache only for this transaction, so a later crosswalk import is visible.
                tx = session.get_transaction()
                if session.info.get("crosswalk_transaction") is not tx:
                    session.info.update(crosswalk_transaction=tx, season_aliases={})
                cache = session.info["season_aliases"]
                if data.season not in cache:
                    cache[data.season] = basketball_crosswalk_aliases(session, data.season)
                aliases = cache[data.season]
                matches = [g for g in candidates if
                           aliases.get(_fixture_alias(data.home_name)) == {g.home_team_id}
                           and aliases.get(_fixture_alias(data.away_name)) == {g.away_team_id}
                           and (not g.venue or not data.venue or _fixture_alias(g.venue) == _fixture_alias(data.venue))]
                if len(matches) == 1:
                    candidate = matches[0]
                    known = dict(session.execute(select(ProviderTeamLink.external_id, ProviderTeamLink.team_id)
                        .where(ProviderTeamLink.league == "ncaab", ProviderTeamLink.provider == "cbbd",
                               ProviderTeamLink.external_id.in_((data.home_identity, data.away_identity)))).all())
                    if (known.get(data.home_identity, candidate.home_team_id) == candidate.home_team_id and
                            known.get(data.away_identity, candidate.away_team_id) == candidate.away_team_id):
                        canonical = candidate
                        verified_id = candidate.id
        if previous is not None:
            if previous.fetched_at > fetched or (
                    record.source_time and previous.source_timestamp and record.source_time < previous.source_timestamp):
                return None, False
            if previous.season != data.season:
                record_conflict(session, provider="cbbd", external_id=data.external_id, reason="season_mismatch",
                                evidence={"stored_season": previous.season, "reported_season": data.season},
                                game_id=previous.game_id, refresh_run_id=refresh_run_id, sync_run_id=sync_run_id)
                return "season_mismatch", False
            if (previous.home_identity, previous.away_identity) == (data.home_identity, data.away_identity):
                canonical = session.get(Game, previous.game_id, with_for_update=True)
        for side, external, label in (
                ("home", data.home_identity, data.home_name), ("away", data.away_identity, data.away_name)):
            linked = session.scalar(select(ProviderTeamLink.id).where(
                ProviderTeamLink.league == "ncaab", ProviderTeamLink.provider == "cbbd",
                ProviderTeamLink.external_id == external))
            if linked is None:
                team_id = getattr(canonical, f"{side}_team_id", None)
                if team_id is None:
                    team = Team(league="ncaab", name=label)
                    session.add(team)
                    session.flush()
                    team_id = team.id
                session.add(ProviderTeamLink(league="ncaab", provider="cbbd", external_id=external, team_id=team_id))
        resolved = resolve_basketball_game(session, data, fetched_at=fetched, verified_game_id=verified_id,
                                           refresh_run_id=refresh_run_id, sync_run_id=sync_run_id)
        if resolved is None:
            return "unresolved_canonical_identity", False
        game, link, created = resolved
        # The schedule owns rescheduling. A dated record can fill a gap, but
        # cannot undo a schedule observation or reopen a terminal result.
        update_tip = (schedule or previous is None) and game.status not in {"completed", "canceled"}
        changed = created
        if update_tip and (game.start_time, game.game_date) != (data.start_time, data.game_date):
            if game.start_time != data.start_time:
                withdraw_basketball_quotes(session, game)
            game.start_time, game.game_date = data.start_time, data.game_date
            game.date_precision = "day" if data.start_time is None else "exact"
            changed = True
        if schedule or previous is None:
            link.source_game_date, link.source_kickoff = data.game_date, data.start_time
        if data.venue is not None and game.venue is None:
            game.venue = data.venue
            changed = True
        if data.neutral_site is not None and game.neutral_site is None:
            game.neutral_site = data.neutral_site
            changed = True
        status = STATES[record.source_state]
        reason = None
        if status == "completed" and None in record.scores:
            if not schedule:
                reason = "missing_final_scores"
        elif schedule or status in {"completed", "canceled"} or previous is None:
            result = apply_basketball_result(
                session, game, link, new=(status, *record.scores), source_state=record.source_state,
                fetched_at=fetched, source_timestamp=record.source_time,
                refresh_run_id=refresh_run_id, sync_run_id=sync_run_id,
            )
            changed |= result == "changed"
            if result == "conflict":
                reason = "contradictory_result"
        if not reason and (schedule or previous is None or status in {"completed", "canceled"}):
            link.source_state = record.source_state
        link.fetched_at = fetched
        if record.source_time is not None:
            link.source_timestamp = record.source_time
        return reason, changed
