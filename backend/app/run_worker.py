"""Durable prediction stage. Bet finalization is a separate, fenced transaction.

Every public mutation opens and closes its own transaction. No ORM objects or
connections cross the predictor boundary. An expired lease cannot be revived.
"""
import asyncio
import argparse
import signal
import logging
from calendar import monthrange
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID, uuid4, uuid5

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.agent_services import BraveSearch, GameSearchLimit, StopRunResearch, local_model_client
from app import elo_training
from app.ingress import PACIFIC
from app.monitor import emit, context
from app.models import Game, Market, QuoteObservation, Run, RunGame, Selection, Strategy, StrategyVersion, PredictionSearch
from app.models import Prediction as SavedPrediction
from pydantic import ValidationError

from app.predictors import (AgentDecision, EloGameContext, Prediction, PredictionFailure, PredictionInput,
                            get_predictor, resolve_prediction)
from app.seed_strategy import AGENT_STRATEGY_ID
from app.schemas import BetDecision
from app.strategies import resolve_candidates
from app.xgboost_predictor import XGBOOST_SKIPS

LEASE_SECONDS = 240
HEARTBEAT_SECONDS = 15
GAME_SEARCH_LIMIT = 3
BRAVE_MONTHLY_SEARCH_LIMIT = 1000
TERMINAL_FAILURES = XGBOOST_SKIPS | {"elo_missing_rating"}
FAILURES = TERMINAL_FAILURES | {"agent_unavailable", "research_failed", "invalid_agent_decision", "quote_changed"}


class LostClaim(Exception):
    """The caller must discard all outstanding results."""


@dataclass(frozen=True)
class Claim:
    run_id: UUID
    token: UUID
    generation: int


def db_now(session):
    return session.scalar(select(func.clock_timestamp()))


def owned(session, claim):
    run = session.scalar(select(Run).where(Run.id == claim.run_id).with_for_update())
    now = db_now(session)
    if (run is None or run.execution_status != "running"
            or run.execution_owner_token != claim.token
            or run.execution_generation != claim.generation
            or run.execution_lease_expires_at <= now):
        raise LostClaim()
    return run, now


def claim_next(engine):
    with Session(engine) as session, session.begin():
        now = db_now(session)
        run = session.scalar(select(Run).where(or_(
            Run.execution_status == "queued",
            (Run.execution_status == "running") & (Run.execution_lease_expires_at <= now),
        )).order_by(Run.created_at, Run.id).with_for_update(skip_locked=True).limit(1))
        if run is None:
            return None
        run.execution_status = "running"
        run.execution_started_at = run.execution_started_at or now
        run.execution_owner_token = uuid4()
        run.execution_generation += 1
        run.execution_lease_expires_at = now + timedelta(seconds=LEASE_SECONDS)
        return Claim(run.id, run.execution_owner_token, run.execution_generation)


def heartbeat(engine, claim):
    with Session(engine) as session, session.begin():
        run, now = owned(session, claim)
        run.execution_lease_expires_at = now + timedelta(seconds=LEASE_SECONDS)


def release(engine, claim):
    """Graceful shutdown makes the claim recoverable without resetting attempts."""
    with Session(engine) as session, session.begin():
        run, now = owned(session, claim)
        run.execution_lease_expires_at = now


def encode_input(value):
    result = dict(game_id=str(value.game_id), home_team=value.home_team,
                  away_team=value.away_team, kickoff=value.kickoff.isoformat(),
                  selections=[s.model_dump(mode="json") for s in value.selections])
    for kind in ("elo", "xgboost"):
        game = getattr(value, kind)
        if game is not None:
            result[kind] = dict(home_id=str(game.home_id) if game.home_id else None,
                                away_id=str(game.away_id) if game.away_id else None,
                                season=game.season, neutral_site=game.neutral_site)
    return result


def decode_input(value):
    contexts = {
        kind: EloGameContext(UUID(game["home_id"]) if game["home_id"] else None,
                             UUID(game["away_id"]) if game["away_id"] else None,
                             game["season"], game["neutral_site"])
        for kind in ("elo", "xgboost") if (game := value.get(kind)) is not None
    }
    return PredictionInput(UUID(value["game_id"]), value["home_team"], value["away_team"],
                           datetime.fromisoformat(value["kickoff"]),
                           tuple(BetDecision.model_validate(s) for s in value["selections"]), **contexts)


def prediction_input(game, candidates, kind):
    contexts = {}
    if kind in {"elo", "xgboost"}:
        contexts[kind] = EloGameContext(game.home_team_id, game.away_team_id, game.season, game.neutral_site)
    return PredictionInput(game.id, game.home_team, game.away_team, game.start_time, tuple(candidates), **contexts)


def reserve_monthly_search(daily_usage, today):
    """Apply one reservation to the shared counter while its row is locked."""
    first = today.replace(day=1)
    day = today.isoformat()
    start = first.isoformat()
    daily = {key: count for key, count in daily_usage.items() if start <= key <= day}
    used = sum(daily.values())
    days = monthrange(today.year, today.month)[1]
    ceiling = BRAVE_MONTHLY_SEARCH_LIMIT * today.day // days
    if used >= ceiling:
        unlock = today + timedelta(days=1)
        while unlock.month == today.month and BRAVE_MONTHLY_SEARCH_LIMIT * unlock.day // days <= used:
            unlock += timedelta(days=1)
        raise StopRunResearch(
            f"{today:%B} usage is {used} searches. Today’s allowance is {ceiling}. "
            f"More searches unlock {unlock:%B} {unlock.day} at midnight Pacific time."
        )
    daily[day] = daily.get(day, 0) + 1
    return daily


def reserve_search(engine, claim, query="Legacy research query unavailable", purpose="General research"):
    from app.agent_services import validate_research, redact_evidence
    validate_research(query, purpose)
    # Charge before dispatch so a lost response or expired lease cannot reset the cap.
    with Session(engine) as session, session.begin():
        run, _ = owned(session, claim)
        if run.research_stop_message:
            raise StopRunResearch(run.research_stop_message)
        game = session.scalar(select(RunGame).where(
            RunGame.run_id == run.id, RunGame.state == "analysing").with_for_update())
        if game is None:
            raise LostClaim()
        config = execution_config(session, run)
        per_game = config.get("max_searches_per_game", GAME_SEARCH_LIMIT)
        if game.search_calls >= per_game:
            raise GameSearchLimit()
        game_count = session.scalar(select(func.count()).select_from(RunGame).where(RunGame.run_id == run.id))
        budget = game_count * per_game
        if config.get("max_searches_per_run") is not None:
            budget = min(budget, config["max_searches_per_run"])
        if run.search_calls >= budget:
            if run.strategy_version_id is None:
                raise StopRunResearch("This Run reached its search budget of three per selected game.")
            raise GameSearchLimit()
        # Read the reservation time after acquiring the shared lock: a waiter
        # can cross Pacific midnight while another worker holds the last slot.
        account = session.get(Strategy, AGENT_STRATEGY_ID, with_for_update=True)
        if account is None:
            raise StopRunResearch("Brave Search usage accounting is unavailable.")
        now = db_now(session)
        if run.execution_lease_expires_at <= now:
            raise LostClaim()
        account.brave_daily_usage = reserve_monthly_search(account.brave_daily_usage, now.astimezone(PACIFIC).date())
        run.search_calls += 1
        game.search_calls += 1
        attempt_id = uuid5(game.id, str(game.attempts))
        number = session.scalar(select(func.count()).select_from(PredictionSearch).where(
            PredictionSearch.execution_attempt_id == attempt_id)) + 1
        trace = PredictionSearch(run_game_id=game.id, execution_attempt_id=attempt_id,
            search_number=number, query=redact_evidence(query.strip())[:500],
            research_purpose=redact_evidence(purpose.strip())[:160], reserved_at=now, results=[])
        session.add(trace)
        session.flush()
        return trace.id


class SearchRecorder:
    def __init__(self, engine, claim):
        self.engine, self.claim = engine, claim
        self._reserved = set()
        self._dispatched = set()

    def reserve(self, query, purpose):
        trace_id = reserve_search(self.engine, self.claim, query, purpose)
        self._reserved.add(trace_id)
        return trace_id

    def dispatch(self, trace_id):
        if trace_id not in self._reserved:
            raise LostClaim()
        self._reserved.remove(trace_id)
        with Session(self.engine) as session, session.begin():
            _, now = owned(session, self.claim)
            trace = self._trace(session, trace_id)
            if trace.status != "reserved":
                raise LostClaim()  # A charged reservation can never be redispatched.
            trace.status, trace.executed_at = "unknown", now
        self._dispatched.add(trace_id)

    def _trace(self, session, trace_id):
        trace = session.scalar(select(PredictionSearch).join(RunGame).where(
            PredictionSearch.id == trace_id, RunGame.run_id == self.claim.run_id).with_for_update())
        if trace is None:
            raise LostClaim()
        return trace

    def finish(self, trace_id, status, results):
        from app.agent_services import permitted_metadata
        if status not in {"successful", "empty", "failed"}:
            raise ValueError("Invalid search status")
        if trace_id not in self._dispatched:
            raise LostClaim()
        with Session(self.engine) as session, session.begin():
            _, now = owned(session, self.claim)
            trace = self._trace(session, trace_id)
            if trace.status != "unknown":
                raise LostClaim()
            trace.status, trace.completed_at = status, now
            trace.results = permitted_metadata(results)
            trace.evidence_complete = False
        self._dispatched.remove(trace_id)


def stop_research(engine, claim, message):
    with Session(engine) as session, session.begin():
        run, _ = owned(session, claim)
        run.research_stop_message = message


def execution_config(session, run):
    """Resolve only the immutable creation pin; null pins keep legacy semantics."""
    strategy = session.get(Strategy, run.strategy_id)
    if run.strategy_version_id is None:
        return strategy.config or {}
    version = session.get(StrategyVersion, run.strategy_version_id)
    if version is None or version.strategy_id != run.strategy_id:
        raise ValueError("Invalid Run version pin")
    if strategy.type == "agent":
        from app.schemas import AgentVersionConfig
        return AgentVersionConfig.model_validate(version.config).model_dump()
    if strategy.type == "xgboost":
        return {**version.config, "version_id": str(version.id)}
    return version.config


def begin_attempt(engine, claim, *, monitor_attributes=None):
    with Session(engine) as session, session.begin():
        run, now = owned(session, claim)
        rows = session.scalars(select(RunGame).where(RunGame.run_id == run.id)
                               .order_by(RunGame.position).with_for_update()).all()
        for row in rows:
            if row.state in {"predicted", "bet_created", "abstained", "skipped"}:
                continue
            if run.research_stop_message:
                row.state, row.skip_reason = "skipped", "research_failed"
                continue
            if row.attempts >= 2:
                row.state, row.skip_reason = "skipped", "agent_unavailable"
                continue
            game = session.get(Game, row.game_id)
            strategy = session.get(Strategy, run.strategy_id)
            candidates, skip = resolve_candidates(game, now, session, strategy_type=strategy.type)
            if skip:
                row.state, row.skip_reason = "skipped", skip.reason
                continue
            value = prediction_input(game, candidates, strategy.type)
            row.attempts += 1
            if row.attempts > 1:
                emit("prediction_retry", "Prediction retry started", run_id=str(run.id),
                     game_id=str(row.game_id), attempt=row.attempts,
                     strategy_version=str(run.strategy_version_id) if run.strategy_version_id else None)
            row.state = "analysing"
            row.prediction_input = encode_input(value)
            row.validated_prediction = None
            if monitor_attributes is not None:
                monitor_attributes.update(run_id=str(run.id), game_id=str(row.game_id),
                    strategy_version=str(run.strategy_version_id) if run.strategy_version_id else None,
                    attempt=row.attempts, workflow="prediction")
            return row.id, value, strategy.type, execution_config(session, run)
        return None


def save_attempt(engine, claim, row_id, *, prediction=None, failure=None, detail="unspecified"):
    with Session(engine) as session, session.begin():
        run, _ = owned(session, claim)
        row = session.scalar(select(RunGame).where(RunGame.id == row_id,
            RunGame.run_id == claim.run_id).with_for_update())
        if row is None or row.state != "analysing":
            raise LostClaim()
        if failure is not None:
            reason = failure if failure in FAILURES else "agent_unavailable"
            row.state = "retrying" if row.attempts < 2 and reason not in TERMINAL_FAILURES else "skipped"
            row.skip_reason = reason if row.state == "skipped" else None
            emit("prediction_failed", "Prediction attempt failed", run_id=str(claim.run_id),
                 game_id=str(row.game_id), attempt=row.attempts, reason=reason, next_state=row.state,
                 strategy_version=str(run.strategy_version_id) if run.strategy_version_id else None, level=logging.WARNING)
        else:
            value = decode_input(row.prediction_input)
            strategy = session.get(Strategy, session.get(Run, claim.run_id).strategy_id)
            prediction = (AgentDecision if strategy.type == "agent" else Prediction).model_validate(prediction)
            decision = resolve_prediction(value, prediction)
            row.validated_prediction = decision.model_dump(mode="json")
            row.state = "predicted"


def finalize(engine, claim):
    """Return False when fresh prediction work is needed; otherwise commit once.

    Games precede Run and dependent rows in the lock order shared by ingress and
    settlement. A retry commits no Bets, retaining all unaffected predictions.
    """
    from app.runs import DryRunAdapter

    with Session(engine) as session, session.begin():
        game_ids = select(RunGame.game_id).where(RunGame.run_id == claim.run_id)
        games = session.scalars(select(Game).where(Game.id.in_(game_ids))
            .order_by(Game.id).with_for_update()).all()
        run, now = owned(session, claim)
        rows = session.scalars(select(RunGame).where(RunGame.run_id == run.id)
            .order_by(RunGame.position).with_for_update()).all()
        if any(row.state not in {"predicted", "skipped"} for row in rows):
            return False
        markets = session.scalars(select(Market).where(Market.game_id.in_([g.id for g in games]))
            .order_by(Market.id).with_for_update()).all()
        selections = session.scalars(select(Selection).where(Selection.market_id.in_([m.id for m in markets]))
            .order_by(Selection.id).with_for_update()).all()
        session.scalars(select(QuoteObservation).where(QuoteObservation.game_id.in_([g.id for g in games]))
            .order_by(QuoteObservation.id).with_for_update()).all()
        # Lock waits can cross kickoff or lease expiry.
        run, now = owned(session, claim)
        for market in markets:
            set_committed_value(market, "selections", [s for s in selections if s.market_id == market.id])
        for game in games:
            set_committed_value(game, "markets", [m for m in markets if m.game_id == game.id])
        by_id = {g.id: g for g in games}
        decisions, forecasts, retry = [], [], False
        kind = session.get(Strategy, run.strategy_id).type
        config = execution_config(session, run)
        for row in rows:
            if row.state == "skipped":
                continue
            game = by_id[row.game_id]
            candidates, skip = resolve_candidates(game, now, session, strategy_type=kind)
            if skip:
                row.state, row.skip_reason = "skipped", skip.reason
                continue
            fresh = prediction_input(game, candidates, kind)
            if encode_input(fresh) != row.prediction_input:
                row.validated_prediction = None
                if row.attempts < 2:
                    row.state = "retrying"
                    retry = True
                else:
                    row.state, row.skip_reason = "skipped", "quote_changed"
                emit("prediction_failed", "Prediction input changed", run_id=str(run.id),
                     game_id=str(row.game_id), attempt=row.attempts, reason="quote_changed", next_state=row.state,
                     strategy_version=str(run.strategy_version_id) if run.strategy_version_id else None, level=logging.WARNING)
                continue
            decision = BetDecision.model_validate(row.validated_prediction)
            # Revalidate staged decisions against the captured selection envelope.
            # Agent confidence remains required; historical Random nulls stay null.
            prediction = (AgentDecision if kind == "agent" else Prediction).model_validate(
                dict(selection_id=decision.selection_id, reasoning=decision.reasoning,
                     confidence=decision.confidence))
            if resolve_prediction(fresh, prediction) != decision:
                raise ValueError("Staged forecast differs from saved quote")
            accepted = (kind != "agent" or decision.confidence >= config.get("min_confidence", 0))
            forecasts.append((row, decision, accepted))
            if accepted:
                decisions.append(decision)
        if retry:
            return False
        # Acceptance reserved the maximum stake. Recheck before any Bet writes.
        if len(decisions) * run.stake_per_bet > run.starting_bankroll:
            raise ValueError("Run stake exceeds starting bankroll")
        links = {}
        for row, decision, accepted in forecasts:
            game = by_id[row.game_id]
            provenance = decision.quote_provenance
            forecast = SavedPrediction(id=uuid4(), run_game_id=row.id,
                execution_attempt_id=uuid5(row.id, str(row.attempts)),
                disposition="accepted" if accepted else "abstained",
                effective_model=config.get("code_version") if kind in {"elo", "xgboost"} else config.get("model"),
                prompt_assembly_revision=config.get("prompt_assembly_revision"),
                probability_contract_revision=("decisive-spread-v1" if kind in {"elo", "xgboost"}
                    else config.get("probability_contract_revision",
                                    "legacy-spread-v1" if decision.confidence is not None else None)),
                selection_id=decision.selection_id, market_id=decision.market_id,
                side=decision.side, line=decision.line, price=decision.price,
                confidence=decision.confidence, reasoning=decision.reasoning,
                home_team=game.home_team, away_team=game.away_team,
                kickoff_at_prediction=game.start_time, predicted_at=now,
                observation_id=provenance.observation_id if provenance else None,
                bookmaker=provenance.bookmaker if provenance else None,
                source_timestamp=provenance.source_timestamp if provenance else None,
                fetched_at=provenance.fetched_at if provenance else None)
            session.add(forecast)
            links[row.game_id] = forecast.id
            row.state = "bet_created" if accepted else "abstained"
        session.flush()  # Forecasts precede the nullable Bet foreign keys.
        DryRunAdapter().record(run, decisions, by_id, run.stake_per_bet, now)
        for bet in run.bets:
            bet.prediction_id = links[bet.game_id]
        run.execution_status = "completed" if forecasts else "failed"
        run.execution_message = run.research_stop_message or (None if forecasts else "No Bets could be created; see per-game skip reasons.")
        run.execution_finished_at = now
        run.execution_owner_token = run.execution_lease_expires_at = None
        return True


def execution_snapshot(session, run_id, owner):
    """One SQL snapshot; this read never claims or runs work."""
    records = session.execute(select(Run, RunGame, Game.home_team, Game.away_team).outerjoin(RunGame, RunGame.run_id == Run.id)
        .outerjoin(Game, Game.id == RunGame.game_id)
        .where(Run.id == run_id, Run.user_id == owner).order_by(RunGame.position)
        .execution_options(populate_existing=True)).all()
    if not records:
        return None
    run = records[0][0]
    games = [dict(game_id=g.game_id, home_team=home, away_team=away, state=g.state, attempts=g.attempts, skip_reason=g.skip_reason)
             for _, g, home, away in records if g is not None]
    states = [g["state"] for g in games]
    return dict(run_id=run.id, status=run.execution_status, total_games=len(games),
                completed_games=sum(s in {"predicted", "bet_created", "abstained", "skipped"} for s in states),
                predicted_games=sum(s in {"predicted", "bet_created", "abstained"} for s in states),
                accepted_games=states.count("bet_created"), abstained_games=states.count("abstained"),
                skipped_games=states.count("skipped"), retrying_games=states.count("retrying"),
                queued_games=states.count("queued"), games=games, message=run.research_stop_message or run.execution_message)


async def process_claim(engine, claim, predictor_factory):
    revoked = asyncio.Event()

    async def renew():
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            heartbeat(engine, claim)

    async def predict_games():
        while True:
            monitor_attributes = {}
            work = begin_attempt(engine, claim, monitor_attributes=monitor_attributes)
            if work is None:
                if finalize(engine, claim):
                    return
                continue
            row_id, value, kind, config = work
            try:
                predictor = predictor_factory(kind, config, claim)
                with context(**monitor_attributes):
                    async with asyncio.timeout(180):
                        prediction = await predictor.predict(value)
                if revoked.is_set():
                    raise LostClaim()
                # Validate before persisting; injected predictors obey the same rules.
                prediction = (AgentDecision if kind == "agent" else Prediction).model_validate(prediction)
                resolve_prediction(value, prediction)
            except LostClaim:
                raise
            except StopRunResearch as error:
                emit("prediction_failed", "Prediction research stopped", reason="research_failed",
                     next_state="skipped", level=logging.WARNING, **monitor_attributes)
                logging.getLogger(__name__).warning(
                    "Run research stopped run=%s game=%s reason=%s", claim.run_id, value.game_id, str(error),
                )
                stop_research(engine, claim, str(error))
            except PredictionFailure as error:
                if revoked.is_set():
                    raise LostClaim()
                save_attempt(engine, claim, row_id, failure=error.reason, detail=error.detail)
            except ValidationError:
                save_attempt(engine, claim, row_id, failure="invalid_agent_decision", detail="worker_decision_validation")
            except Exception as error:
                save_attempt(engine, claim, row_id, failure="agent_unavailable", detail="worker_" + type(error).__name__)
            else:
                save_attempt(engine, claim, row_id, prediction=prediction)

    pulse = asyncio.create_task(renew())
    work = asyncio.create_task(predict_games())
    try:
        done, _ = await asyncio.wait({pulse, work}, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        revoked.set()
        pulse.cancel()
        work.cancel()
        await asyncio.gather(pulse, work, return_exceptions=True)
        try:
            release(engine, claim)
        except LostClaim:
            pass


async def serve(engine, predictor_factory, *, once=False, reflection_client=None, reflection_model=None,
                historical_settings=None):
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    historical_job = None
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    try:
        while not stop.is_set():
            claim = claim_next(engine)
            reflection_claim = None
            if claim is None and reflection_client is not None:
                from app import reflections
                reflection_claim = reflections.claim_next(engine)
            if historical_settings is not None and (historical_job is None or historical_job.done()):
                from app import historical_jobs, historical_sync

                if historical_job is not None:
                    await historical_job
                    historical_job = None
                if not once or (claim is None and reflection_claim is None):
                    historical_claim = historical_jobs.claim_next(engine)
                    if historical_claim is not None:
                        historical_job = asyncio.create_task(
                            historical_sync.process_claim(engine, historical_claim, historical_settings))
            if reflection_claim:
                job = asyncio.create_task(reflections.process_claim(
                    engine, reflection_claim, reflection_client, reflection_model))
                stopping = asyncio.create_task(stop.wait())
                try:
                    await asyncio.wait({job, stopping}, return_when=asyncio.FIRST_COMPLETED)
                    if stop.is_set():
                        job.cancel()
                    await job
                except (LostClaim, asyncio.CancelledError):
                    pass
                finally:
                    stopping.cancel()
                    await asyncio.gather(stopping, return_exceptions=True)
            if claim:
                job = asyncio.create_task(process_claim(engine, claim, predictor_factory))
                stopping = asyncio.create_task(stop.wait())
                try:
                    await asyncio.wait({job, stopping}, return_when=asyncio.FIRST_COMPLETED)
                    if stop.is_set():
                        job.cancel()
                    await job
                except (LostClaim, asyncio.CancelledError):
                    pass
                finally:
                    stopping.cancel()
                    await asyncio.gather(stopping, return_exceptions=True)
            if claim is None and reflection_claim is None and not stop.is_set():
                await asyncio.to_thread(
                    elo_training.work_once, engine,
                    artifact_dir=historical_settings.model_artifact_dir if historical_settings else None,
                    stopping=stop.is_set,
                )
            if once:
                if historical_job is not None:
                    stopping = asyncio.create_task(stop.wait())
                    try:
                        await asyncio.wait({historical_job, stopping}, return_when=asyncio.FIRST_COMPLETED)
                    finally:
                        stopping.cancel()
                        await asyncio.gather(stopping, return_exceptions=True)
                return
            try:
                await asyncio.wait_for(stop.wait(), timeout=1)
            except TimeoutError:
                pass
    finally:
        if historical_job is not None:
            historical_job.cancel()
            await asyncio.gather(historical_job, return_exceptions=True)
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.remove_signal_handler(sig)


def main():
    import httpx
    from app.database import check_database, create_database_engine, SchemaMismatch
    from sqlalchemy.exc import SQLAlchemyError
    from app.settings import Settings
    parser = argparse.ArgumentParser()
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    settings = Settings()
    engine = create_database_engine(settings)

    async def run():
        async with httpx.AsyncClient(timeout=10, trust_env=False) as http, local_model_client(settings) as client:
            def predictor(kind, config, claim):
                if kind in {"elo", "xgboost"}:
                    return get_predictor(kind, config, engine=engine, artifact_dir=settings.model_artifact_dir)
                search = BraveSearch(http, settings.brave_search_api_key, None, recorder=SearchRecorder(engine, claim))
                return get_predictor(kind, config, client=client, search=search, model=settings.ollama_model)

            await serve(engine, predictor, once=args.once,
                        reflection_client=client, reflection_model=settings.ollama_model,
                        historical_settings=settings)
    try:
        try:
            check_database(engine)
        except SchemaMismatch as exc:
            raise SystemExit(str(exc)) from None
        except SQLAlchemyError:
            raise SystemExit("Database unavailable. Check the worker connection settings.") from None
        asyncio.run(run())
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
