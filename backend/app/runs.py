"""Atomic theoretical execution and durable, user-scoped history."""
from decimal import Decimal, ROUND_HALF_UP, localcontext
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import null, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload, joinedload
from sqlalchemy.orm.attributes import set_committed_value
from pydantic import ValidationError

from app.models import Bet, Game, Market, Prediction, PredictionOutcome, Run, RunGame, Selection, Strategy, StrategyVersion, User
from app.strategy_versions import latest_version
from app.schemas import StrategyVersionResponse
from app.schemas import BetDecision, BetResponse, QuoteProvenance, RunCreate, RunCreationResponse, RunResponse, SkippedGame
from app.seed_user import LOCAL_USER_ID
from app.strategies import resolve_candidates, utc_now
from app.schemas import EloExecutionConfig, StrategyCreate
from app.settlement import SettlementError, numeric, resolve_spread
from app.schemas import SettlementResponse, PendingGame

RUN_GRAPH = (selectinload(Run.games).joinedload(RunGame.game), selectinload(Run.bets), joinedload(Run.strategy_version))


def league_filter(league):
    """Select runs by their stored game associations, including skipped games."""
    return Run.games.any(RunGame.game.has(Game.league == league))


def local_user(session):
    if session.get(User, LOCAL_USER_ID) is None:
        raise HTTPException(503, "Local simulation User is not configured; run python -m app.seed_user")
    return LOCAL_USER_ID


def read_run(session, run_id):
    owner = local_user(session)
    run = session.scalar(select(Run).where(Run.id == run_id, Run.user_id == owner).options(*RUN_GRAPH))
    if run is None:
        raise HTTPException(404, "Run not found")
    return run


def run_response(run):
    version = run.strategy_version
    committed = sum((b.stake for b in run.bets if b.status == "open"), Decimal("0.00"))
    terminal = [b for b in run.bets if b.status != "open"]
    current = run.starting_bankroll + (run.total_profit or Decimal("0.00"))
    return RunResponse.model_validate({
        **{field: getattr(run, field) for field in RunResponse.model_fields if hasattr(run, field)},
        "league": run.games[0].game.league if run.games else "ncaaf",
        "strategy_version": StrategyVersionResponse.model_validate(version) if version is not None else None,
        "game_ids": [g.game_id for g in run.games], "bet_count": len(run.bets),
        "committed_stake": committed, "available_bankroll": current - committed,
        "current_bankroll": current,
        "settled_stake": sum((b.stake for b in terminal), Decimal("0.00")),
        "open_bet_count": len(run.bets) - len(terminal), "settled_bet_count": len(terminal),
        **{name: sum(b.status == status for b in terminal) for name, status in
           [("win_count", "won"), ("loss_count", "lost"), ("push_count", "pushed"), ("void_count", "void")]},
        "skipped_games": [SkippedGame(game_id=g.game_id, reason=g.skip_reason) for g in run.games if g.skip_reason],
    })


def bet_response(bet):
    provenance = None
    if bet.observation_id is not None:
        provenance = QuoteProvenance(observation_id=bet.observation_id, bookmaker=bet.bookmaker,
                                     source_timestamp=bet.source_timestamp, fetched_at=bet.fetched_at)
    return BetResponse.model_validate({**{f: getattr(bet, f) for f in BetResponse.model_fields if f != "quote_provenance"},
                                       "quote_provenance": provenance})


def ordered_bets(run):
    positions = {g.game_id: g.position for g in run.games}
    return [bet_response(b) for b in sorted(run.bets, key=lambda b: (positions[b.game_id], b.id))]


def result(run):
    response = run_response(run)
    return RunCreationResponse(run=response, bets=ordered_bets(run), skipped_games=response.skipped_games)


def settle_run(session: Session, run_id: UUID):
    """Lock Games before Run/Bets; append revisions without regrading money."""
    owner = local_user(session)
    # Discover immutable references without taking a Run lock ahead of Games.
    exists = session.scalar(select(Run.id).where(Run.id == run_id, Run.user_id == owner))
    if exists is None:
        raise HTTPException(404, "Run not found")
    game_ids = select(Bet.game_id).where(Bet.run_id == run_id).union(
        select(RunGame.game_id).join(Prediction, Prediction.run_game_id == RunGame.id)
        .where(RunGame.run_id == run_id))
    games = session.scalars(select(Game).where(Game.id.in_(game_ids)).order_by(Game.id)
                           .with_for_update().execution_options(populate_existing=True)).all()
    run = session.scalar(select(Run).where(Run.id == run_id, Run.user_id == owner)
                         .with_for_update().execution_options(populate_existing=True))
    if run is None:
        raise HTTPException(404, "Run not found")
    if run.execution_status != "completed":
        raise HTTPException(409, "Run execution has not completed successfully")
    bets = session.scalars(select(Bet).where(Bet.run_id == run_id).order_by(Bet.id)
                          .with_for_update().execution_options(populate_existing=True)).all()
    set_committed_value(run, "bets", bets)
    by_id = {game.id: game for game in games}
    newly_settled = set()
    now = utc_now()
    try:
        with localcontext() as context:
            context.prec = 40
            unresolved_forecasts = set()
            forecasts = session.execute(select(Prediction, RunGame.game_id).join(
                RunGame, Prediction.run_game_id == RunGame.id).where(RunGame.run_id == run_id)
                .order_by(Prediction.id)).all()
            for forecast, game_id in forecasts:
                game = by_id[game_id]
                # A unit stake reuses the exact spread rules without exposing
                # abstentions to money or consulting mutable quote data.
                resolution = resolve_spread(
                    side=forecast.side, home_team=forecast.home_team, away_team=forecast.away_team,
                    line=forecast.line, price=Decimal('2'), stake=Decimal('1'),
                    game_status=game.status, home_score=game.home_score, away_score=game.away_score)
                outcome = resolution.result if resolution else 'unresolved'
                if resolution is None:
                    unresolved_forecasts.add(game_id)
                evidence = (outcome, game.status, game.home_score, game.away_score)
                previous = session.scalar(select(PredictionOutcome).where(
                    PredictionOutcome.prediction_id == forecast.id)
                    .order_by(PredictionOutcome.revision.desc()).limit(1))
                if previous is None or evidence != (previous.outcome, previous.game_status,
                                                     previous.home_score, previous.away_score):
                    session.add(PredictionOutcome(
                        prediction_id=forecast.id, revision=previous.revision + 1 if previous else 1,
                        outcome=outcome, game_status=game.status, home_score=game.home_score,
                        away_score=game.away_score, recorded_at=now))
            for bet in bets:
                if bet.status != "open":
                    continue
                game = by_id[bet.game_id]
                resolution = resolve_spread(
                    side=bet.side, home_team=bet.home_team, away_team=bet.away_team,
                    line=bet.line, price=bet.price, stake=bet.stake,
                    game_status=game.status, home_score=game.home_score, away_score=game.away_score)
                if resolution is None:
                    continue
                bet.status = bet.result = resolution.result
                bet.profit = resolution.profit
                bet.settlement_game_status = resolution.settlement_game_status
                bet.settlement_home_score = resolution.settlement_home_score
                bet.settlement_away_score = resolution.settlement_away_score
                bet.settled_at = now
                newly_settled.add(bet.id)
            if newly_settled or (forecasts and not bets and not unresolved_forecasts
                                and run.total_profit is None):
                profit = sum((b.profit for b in bets if b.status != "open"), Decimal("0.00"))
                current = run.starting_bankroll + profit
                roi = (profit / run.starting_bankroll).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)
                numeric(profit, 12, 2)
                numeric(current, 12, 2)
                numeric(roi, 8, 4)
                run.total_profit, run.roi = profit, roi
                if all(b.status != "open" for b in bets):
                    run.status, run.final_bankroll, run.end_time = "completed", current, now
            session.flush()
            # Serialize before commit from the locked state, including updated_at.
            ordered = ordered_bets(run)
            pending = [PendingGame(game_id=g.game_id, reason=(
                "final_scores_missing" if by_id[g.game_id].status == "completed" else "game_not_final"))
                for g in run.games if g.game_id in unresolved_forecasts or
                any(b.game_id == g.game_id and b.status == "open" for b in bets)]
            response = SettlementResponse(run=run_response(run), bets=ordered,
                settled_bet_ids=[b.id for b in ordered if b.id in newly_settled], pending_games=pending)
            session.commit()
            return response
    except SettlementError:
        session.rollback()
        raise HTTPException(409, "Invalid settlement snapshot or accounting overflow") from None


class DryRunAdapter:
    """Records typed server decisions; never samples or requests prices."""
    def record(self, run: Run, decisions: list[BetDecision], games: dict[UUID, Game], stake: Decimal, placed_at):
        for decision in decisions:
            game = games[decision.game_id]
            provenance = decision.quote_provenance
            run.bets.append(Bet(
                game_id=game.id, market_id=decision.market_id, selection_id=decision.selection_id,
                side=decision.side, line=decision.line, price=decision.price, stake=stake,
                home_team=game.home_team, away_team=game.away_team,
                kickoff_at_placement=game.start_time, placed_at=placed_at, status="open",
                reasoning=decision.reasoning,
                confidence=decision.confidence,
                observation_id=provenance.observation_id if provenance else None,
                bookmaker=provenance.bookmaker if provenance else None,
                source_timestamp=provenance.source_timestamp if provenance else None,
                fetched_at=provenance.fetched_at if provenance else None,
            ))


def check_budget(count, stake, bankroll):
    if count == 0:
        raise HTTPException(409, "No eligible games")
    if count * stake > bankroll:
        raise HTTPException(422, "Insufficient starting bankroll for eligible games")


def existing_request(session, owner, key, payload):
    run = session.scalar(select(Run).where(Run.user_id == owner, Run.request_id == key).options(*RUN_GRAPH))
    if run is not None and run.request_payload != payload:
        raise HTTPException(409, "Idempotency-Key already used with different input")
    return run


def elo_run_version(session, strategy_id, version_id, league):
    if league != "ncaab":
        raise HTTPException(422, "Elo version is only compatible with NCAA Basketball")
    versions = select(StrategyVersion).where(StrategyVersion.strategy_id == strategy_id)
    if version_id is not None:
        versions = versions.where(StrategyVersion.id == version_id)
    candidates = session.scalars(versions.order_by(StrategyVersion.version_number.desc()))
    found = False
    for version in candidates:
        found = True
        try:
            EloExecutionConfig.model_validate(version.config)
        except ValidationError:
            continue
        return version
    if found:
        raise HTTPException(422, "Version is not a compatible trained Elo model")
    if version_id is not None:
        raise HTTPException(422, "Version does not belong to strategy")
    raise HTTPException(422, "Elo is not trained. Train a model in Strategy Manager.")


def xgboost_run_version(session, strategy_id, version_id, league):
    if league != "ncaab":
        raise HTTPException(422, "XGBoost version is only compatible with NCAA Basketball")
    version = (session.scalar(select(StrategyVersion).where(
        StrategyVersion.strategy_id == strategy_id, StrategyVersion.id == version_id))
        if version_id is not None else latest_version(session, strategy_id))
    if version is None:
        if version_id is not None:
            raise HTTPException(422, "Version does not belong to strategy")
        raise HTTPException(422, "XGBoost is not trained. Train a model in Strategy Manager.")
    if version.config.get("league") != league or version.config.get("artifact_format") != "ubj":
        raise HTTPException(422, "Version is not a compatible trained XGBoost model")
    return version


def create_run(session: Session, body: RunCreate, key: UUID):
    owner = local_user(session)
    payload = body.model_dump(mode="json", exclude={"strategy_version_id"} if body.strategy_version_id is None else set())
    prior = existing_request(session, owner, key, payload)
    if prior is not None:
        return result(prior), False
    # Claim request identity before accepting work. A competing insert waits for commit;
    # rollback and read in a fresh transaction after the unique conflict.
    run = Run(user_id=owner, strategy_id=body.strategy_id, request_id=key, request_payload=payload,
              name=body.name, notes=body.notes, starting_bankroll=Decimal(body.starting_bankroll),
              stake_per_bet=Decimal(body.stake_per_bet), start_time=utc_now(), status="open",
              execution_status="queued", execution_finished_at=null())
    strategy = session.scalar(select(Strategy).where(Strategy.id == body.strategy_id).with_for_update())
    if strategy is None:
        raise HTTPException(404, "Strategy not found")
    # Strategy lock serializes competing creations; recheck replay after waiting.
    prior = existing_request(session, owner, key, payload)
    if prior is not None:
        return result(prior), False
    if not strategy.is_active:
        raise HTTPException(409, "Strategy inactive")
    if strategy.type not in {"elo", "xgboost"}:
        StrategyCreate(name=strategy.name, type=strategy.type, config=strategy.config)
        version = (session.scalar(select(StrategyVersion).where(
            StrategyVersion.id == body.strategy_version_id, StrategyVersion.strategy_id == strategy.id))
            if body.strategy_version_id is not None else latest_version(session, strategy.id))
        if version is None:
            raise HTTPException(422, "Version does not belong to strategy or baseline is missing")
        run.strategy_version_id = version.id
    games = session.scalars(select(Game).where(Game.id.in_(body.game_ids)).order_by(Game.id).with_for_update()).all()
    if len(games) != len(body.game_ids):
        raise HTTPException(404, "Game not found")
    if len({game.league for game in games}) != 1:
        raise HTTPException(422, "A run must contain games from one league")
    if strategy.type == "elo":
        run.strategy_version_id = elo_run_version(session, strategy.id, body.strategy_version_id, games[0].league).id
    elif strategy.type == "xgboost":
        run.strategy_version_id = xgboost_run_version(session, strategy.id, body.strategy_version_id, games[0].league).id
    session.add(run)
    try:
        session.flush()
    except IntegrityError as error:
        session.rollback()
        if getattr(error.orig, "diag", None) is None or error.orig.diag.constraint_name != "uq_runs_user_request":
            raise
        prior = existing_request(session, owner, key, payload)
        if prior is None:
            raise
        return result(prior), False
    markets = session.scalars(select(Market).where(Market.game_id.in_(body.game_ids)).order_by(Market.id).with_for_update()).all()
    selections = session.scalars(select(Selection).where(Selection.market_id.in_([m.id for m in markets])).order_by(Selection.id).with_for_update()).all()
    # Assemble the graph from locked rows without per-game lazy queries.
    for market in markets:
        set_committed_value(market, "selections", [s for s in selections if s.market_id == market.id])
    for game in games:
        set_committed_value(game, "markets", [m for m in markets if m.game_id == game.id])
    by_id = {g.id: g for g in games}
    now = utc_now()
    groups, skips = [], {}
    for game_id in body.game_ids:
        candidates, skip = resolve_candidates(by_id[game_id], now, session, strategy_type=strategy.type)
        groups.append(candidates)
        if skip:
            skips[game_id] = skip.reason
    check_budget(sum(bool(g) for g in groups), run.stake_per_bet, run.starting_bankroll)
    run.games = [RunGame(game_id=g, game=by_id[g], position=i, skip_reason=skips.get(g), included_at=now,
                         state="skipped" if g in skips else "queued")
                 for i, g in enumerate(body.game_ids)]
    session.flush()
    # Capture the acceptance envelope before releasing work to a fast worker.
    # Replays read current persisted state; a new acceptance always says queued.
    response = result(run)
    session.commit()
    return response, True
