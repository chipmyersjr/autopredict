"""Explicit, bounded refresh service. Importing this module starts no work."""

import asyncio
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.cfbd_import import CFBDImporter
from app.basketball_import import BasketballImporter
from app.basketball_schedule import BasketballScheduleImporter
from app.historical_identity import basketball_day
from app.ingress import PACIFIC, ProviderClients, WeekWindow, current_week, next_seven_days
from app.models import Game, ProviderGameLink, ProviderQuotaPeriod, WeeklyRefreshBucket
from app.odds_import import OddsImporter
from app.refresh_admission import AdmissionRejected, OwnershipLost, RefreshAdmission, utcnow


@dataclass(frozen=True)
class RefreshResult:
    http_status: int
    body: dict


MESSAGES = {
    "refreshed": "Refresh successful.",
    "no_games": "Refresh successful. No FBS games this week.",
    "partial_failure": "Refresh failed to update all data. Successful updates were saved; failed stages kept saved data.",
    "provider_failure": "Refresh failed: provider request failed or timed out. Saved data remains available.",
    "configuration_error": "Refresh failed: provider credentials are missing or were rejected.",
    "weekly_limit": "Refresh failed: all 20 weekly refreshes have been used. Provider availability follows separate limits.",
    "sunday_reserve": "Refresh failed: the remaining 2 refreshes are reserved until Sunday.",
    "cooldown": "Refresh failed: refreshed recently. Wait until the retry time.",
    "provider_budget": "Refresh failed: a provider's free allowance safety limit was reached. External key use can exhaust it earlier.",
    "provider_rate_limit": "Refresh failed: a provider temporarily limited requests.",
    "refresh_in_progress": "Refresh failed: another refresh is in progress.",
    "database_unavailable": "Refresh failed: database unavailable.",
}

GOOD_STAGES = {"fetched-and-applied", "skipped-not-needed"}
CREDENTIAL_REASONS = {"missing_credentials", "rejected_credentials"}


def basketball_stage(provider, stage):
    reason = stage.get("reason")
    required_env = stage.get("required_env")
    usable = stage["status"] in GOOD_STAGES
    if reason in CREDENTIAL_REASONS:
        outcome = "unavailable"
        action = "is missing. Add it" if reason == "missing_credentials" else "was rejected. Verify the key and update it"
        label = "CollegeBasketballData" if provider == "cbbd" else "The Odds API"
        message = f"{label} is unavailable. {required_env} {action} in your private runtime.env and recreate backend and worker."
    elif usable:
        outcome = "updated" if stage.get("applied") else "empty"
        if provider == "cbbd":
            message = ("Basketball schedule and results refreshed." if outcome == "updated"
                       else "CollegeBasketballData returned no applicable games.")
        else:
            message = ("Available spreads refreshed." if outcome == "updated"
                       else "The Odds API returned no eligible spreads.")
        reason = outcome
    else:
        if stage.get("applied") or stage.get("schedule_days") or stage.get("result_batches") or stage.get("partial"):
            outcome = "partial"
        elif reason in {"provider_budget", "provider_rate_limit"}:
            outcome = "paused"
        else:
            outcome = "failed"
        reason = reason or "incomplete_coverage"
        message = stage.get("message") or {
            "incomplete_coverage": "Some provider records could not be applied. Coverage is incomplete.",
            "provider_budget": "The Odds API allowance was reached. Retry after the quota resets.",
            "provider_rate_limit": "The Odds API temporarily limited requests. Retry later.",
        }.get(reason, "The provider could not complete the request. Saved data remains available.")
    return {**stage, "provider": provider, "outcome": outcome, "reason": reason, "message": message}


class RefreshService:
    def __init__(self, engine, settings, *, clock=utcnow, transport=None):
        self.engine, self.settings = engine, settings
        self.clock, self.transport = clock, transport

    def result(self, reason, *, remaining=None, retry_at=None, changed=False,
               run_id=None, started=False, league="ncaaf", stage_outcomes=None):
        reserved = min(2, remaining) if remaining is not None and self.clock().astimezone(PACIFIC).weekday() != 6 else 0
        message = MESSAGES[reason]
        if reason == "no_games" and league == "ncaab":
            message = "Refresh successful. No NCAA basketball games this week."
        if remaining is not None:
            message += f" {remaining} refreshes remaining this week."
        if reserved:
            message += f" {reserved} are reserved until Sunday."
        if reason in {"provider_budget", "provider_rate_limit"}:
            message += " Provider retry/reset time: " + (retry_at.isoformat() if retry_at else "not yet known") + "."
        status = 200
        if reason == "database_unavailable":
            status = 503
        elif reason == "refresh_in_progress":
            status = 409
        elif not started and reason in {"weekly_limit", "sunday_reserve", "cooldown", "provider_budget", "provider_rate_limit"}:
            status = 429
        return RefreshResult(status, dict(
            success=reason in {"refreshed", "no_games"}, reason=reason, message=message,
            remaining_refreshes=remaining, reserved_for_sunday=reserved,
            retry_at=retry_at, data_changed=changed, run_id=run_id,
            league=league, stage_outcomes=stage_outcomes or {},
        ))

    def remaining(self):
        with Session(self.engine) as session:
            used = session.scalar(select(WeeklyRefreshBucket.accepted_attempts).where(
                WeeklyRefreshBucket.week_start == current_week(self.clock()).start))
            return 20 - (used or 0)

    async def run(self, *, league="ncaaf"):
        """Cancellation ends work before releasing ownership; no detached writer.

        Dispatched but unanswered calls remain charged and become unknown. A
        process/connection loss is fenced and recovered by the next admission.
        """
        if league not in ("ncaaf", "ncaab"):
            raise ValueError("invalid_league")
        try:
            with RefreshAdmission(self.engine, clock=self.clock).acquire(league=league) as owner:
                return await self._run(owner, league)
        except AdmissionRejected as error:
            return self.result(error.reason, remaining=self.remaining(), retry_at=error.retry_at, league=league)
        except (SQLAlchemyError, OwnershipLost):
            # Do not attempt writes through a lost owner or expose DB details.
            return self.result("database_unavailable", league=league)

    async def _run(self, owner, league):
        now = self.clock()
        window = current_week(now)
        if league == "ncaab":
            window = WeekWindow(window.start, next_seven_days(now).end)
        stage_names = ("schedule_results", "odds") if league == "ncaab" else ("cfbd", "odds")
        outcomes = {}
        interrupted = False
        try:
            with owner.transaction() as (_, run):
                seconds = max(0, (run.deadline_at - self.clock()).total_seconds())
            async with asyncio.timeout(seconds):
                async with ProviderClients(self.settings, transport=self.transport) as clients:
                    if league == "ncaab":
                        # Reserve time inside the existing request deadline for
                        # Odds, even if CBBD pagination stalls.
                        schedule = BasketballScheduleImporter(owner, clients)
                        outcomes["schedule_results"] = await schedule.run(
                            window, now.astimezone(PACIFIC).date(), seconds=seconds * 2 / 3)
                        with owner.transaction() as (_, run):
                            run.stage_outcomes = {"schedule_results": outcomes["schedule_results"]}
                        outcomes["odds"] = await self._basketball_odds(owner, clients, window)
                    else:
                        outcomes["cfbd"] = await CFBDImporter(owner, clients).run(window)
                        outcomes["odds"] = await OddsImporter(owner, clients).run(window)
        except asyncio.CancelledError:
            interrupted = True
            raise
        except (TimeoutError, OwnershipLost):
            # Deadline expiry still permits a fenced terminal audit write.
            # Actual lock loss fails that write and is handled by run().
            interrupted = True
        finally:
            with owner.transaction(allow_expired=True) as (session, run):
                saved = {**(run.stage_outcomes or {}), **outcomes}
                stages = {stage: saved.get(stage, {"status": "failed", "reason": "provider_failure"})
                          for stage in stage_names}
                if league == "ncaab":
                    stages["schedule_results"] = basketball_stage("cbbd", stages["schedule_results"])
                    stages["odds"] = basketball_stage("odds", stages["odds"])
                changed, failures = run.data_changed, list(run.item_failures or [])
                started = run.provider_started_at is not None
                remaining = 20 - session.get(WeeklyRefreshBucket, run.bucket_id).accepted_attempts
                if league == "ncaab":
                    day = basketball_day()
                    games = select(Game.id).where(Game.league == league,
                        day >= window.start.astimezone(PACIFIC).date(), day < window.end.astimezone(PACIFIC).date())
                else:
                    games = select(Game.id).join(ProviderGameLink).where(
                        ProviderGameLink.provider == "cfbd", Game.league == league,
                        Game.start_time >= window.start, Game.start_time < window.end)
                has_games = session.scalar(games.limit(1)) is not None
                provider_retries = list(session.scalars(select(ProviderQuotaPeriod.retry_at).where(
                    ProviderQuotaPeriod.is_current, ProviderQuotaPeriod.retry_at > self.clock())))
            failed = [stage for stage in stages.values()
                      if stage["status"] not in GOOD_STAGES or stage.get("quarantined", 0)]
            retry_times = [datetime.fromisoformat(stage["retry_at"]) for stage in failed if stage.get("retry_at")] + provider_retries
            retry_at = max(retry_times) if retry_times else None
            if not failed and not failures and not interrupted:
                reason = "refreshed" if has_games else "no_games"
                status = "succeeded"
            elif changed or any(stage.get("applied", 0) or stage["status"] == "fetched-and-applied"
                                or stage.get("outcome") == "partial" for stage in stages.values()):
                reason, status = "partial_failure", "partial_failure"
            else:
                reasons = {stage.get("reason") for stage in failed}
                if reasons and reasons <= CREDENTIAL_REASONS:
                    reasons = {"configuration_error"}
                reason = next((r for r in ("configuration_error", "provider_rate_limit", "provider_budget") if r in reasons), "provider_failure")
                status = "failed" if started else "rejected"
            owner.finish(status=status, reason=reason, data_changed=changed,
                         stage_outcomes=stages, item_failures=failures)
        result = self.result(reason, remaining=remaining, retry_at=retry_at,
                             changed=changed, run_id=owner.run_id, started=started,
                             league=league, stage_outcomes=stages)
        if reason == "partial_failure":
            for name, stage in stages.items():
                if league == "ncaab":
                    result.body["message"] += f" {stage['message']}"
                    continue
                label = {"cfbd": "Games/results", "odds": "Spreads"}[name]
                if stage["status"] == "fetched-and-applied":
                    result.body["message"] += f" {label} updated."
                elif stage["status"] != "skipped-not-needed":
                    detail = MESSAGES.get(stage.get("reason"), "Some relevant items could not be applied.")
                    result.body["message"] += f" {label}: {detail}"
                    if stage.get("reason") in {"provider_budget", "provider_rate_limit"}:
                        result.body["message"] += " Provider retry/reset time: " + (retry_at.isoformat() if retry_at else "not yet known") + "."
        return result

    async def _basketball_odds(self, owner, clients, window):
        importer = BasketballImporter(owner)
        stages = {}
        for name in ("events", "scores", "odds"):
            stage = stages[name] = await importer.run_stage(clients, name, window)
            if stage.get("reason") in CREDENTIAL_REASONS:
                return stage | {"feeds": stages}
        quotes = stages["odds"]
        failed = [stage for stage in stages.values() if stage["status"] not in GOOD_STAGES]
        if failed:
            failure = next((stage for stage in failed if stage.get("reason")), failed[0])
            return {**quotes, "status": failure["status"], "reason": failure.get("reason"),
                    "partial": any(stage["status"] in GOOD_STAGES for stage in stages.values()), "feeds": stages}
        return {**quotes, "feeds": stages}
