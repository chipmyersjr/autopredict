"""Database-only read endpoints for stored games and spread markets."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Body, Query
from starlette.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload, selectinload

from app.database import get_session
from app.models import Game, Market, Strategy, StrategyVersion
from app.schemas import GameResponse, MarketResponse, QuoteProvenance
from app.schemas import StrategyCreate, StrategyResponse, ExecutionResponse
from app.schemas import (StrategyDetailResponse, StrategyVersionCreate, StrategyVersionRead,
                         StrategyVersionResponse, StrategyVersionSummaryResponse)
from app.elo_training_api import router as elo_training_router, strategy_training_detail, version_staleness
from app.strategy_versions import publish_version
from app.strategies import resolve_candidates, utc_now
from app.run_worker import execution_snapshot
from app.ingress import PACIFIC, current_week, next_seven_days
from app.historical_identity import basketball_day
from app.refresh import RefreshService
from app.settings import Settings
from app.schemas import RefreshRequest, RefreshResponse

from fastapi import Header, Response
from app.models import Run, Bet
from app.schemas import RunCreate, RunResponse, RunCreationResponse, BetResponse
from app.runs import create_run, read_run, run_response, ordered_bets, bet_response, local_user, RUN_GRAPH
from app.runs import settle_run, league_filter
from app.schemas import SettlementResponse
from app.schemas import DashboardResponse
from app.dashboard import read_dashboard
from app.evaluation import evaluate, run_filters, searches, observations, summarize, diagnostics
from app.reflections import (ReflectionCreate, create_reflection, view as reflection_view,
    ReflectionApprove, ReflectionReject, review)
from app.models import Reflection
from app.historical_api import router as historical_router

router = APIRouter(prefix="/api", responses={503: {"description": "Database unavailable"}})
router.include_router(historical_router)
router.include_router(elo_training_router)
DatabaseSession = Annotated[Session, Depends(get_session)]
GAME_GRAPH = selectinload(Game.markets).options(selectinload(Market.selections), joinedload(Market.current_quote))


@router.post('/strategies/{strategy_id}/reflections', status_code=202, tags=['Strategies'])
def start_reflection(strategy_id: UUID, body: ReflectionCreate, session: DatabaseSession,
                     idempotency_key: Annotated[UUID, Header(alias='Idempotency-Key')]):
    return create_reflection(session, strategy_id, local_user(session), body, idempotency_key)


@router.get('/strategies/{strategy_id}/reflections', tags=['Strategies'])
def reflection_history(strategy_id: UUID, session: DatabaseSession,
                       offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
    owner = local_user(session)
    if session.get(Strategy, strategy_id) is None:
        raise HTTPException(404, 'Strategy not found')
    jobs = session.scalars(select(Reflection).where(Reflection.strategy_id == strategy_id,
        Reflection.user_id == owner).order_by(Reflection.created_at.desc(), Reflection.id)
        .offset(offset).limit(limit)).all()
    return [reflection_view(session, job) for job in jobs]


@router.get('/reflections/{reflection_id}', tags=['Strategies'])
def reflection_detail(reflection_id: UUID, session: DatabaseSession):
    job = session.scalar(select(Reflection).where(Reflection.id == reflection_id,
        Reflection.user_id == local_user(session)))
    if job is None:
        raise HTTPException(404, 'Reflection not found')
    return reflection_view(session, job)


@router.post('/reflections/{reflection_id}/approve', tags=['Strategies'])
def approve_reflection(reflection_id: UUID, body: ReflectionApprove, session: DatabaseSession):
    return review(session, reflection_id, local_user(session), body)


@router.post('/reflections/{reflection_id}/reject', tags=['Strategies'])
def reject_reflection(reflection_id: UUID, body: ReflectionReject, session: DatabaseSession):
    return review(session, reflection_id, local_user(session), body, reject=True)


@router.get("/dashboard", response_model=DashboardResponse, tags=["Dashboard"])
def dashboard(session: DatabaseSession, strategy_id: UUID | None = None,
              strategy_version_id: str | None = None, league: Literal["ncaaf", "ncaab"] = "ncaaf"):
    """Totals across independent simulations; never refresh or settle results."""
    return read_dashboard(session, strategy_id, strategy_version_id, league)


def find_game(session: Session, game_id: UUID) -> Game:
    game = session.scalar(select(Game).where(Game.id == game_id).options(GAME_GRAPH))
    if game is None:
        raise HTTPException(status_code=404, detail="Game not found")
    return game


@router.get("/games", response_model=list[GameResponse], tags=["Games"])
def list_games(session: DatabaseSession, window: Literal["current", "next_7_days"] | None = None,
               league: Literal["ncaaf", "ncaab"] = "ncaaf"):
    """Read stored games in the selected Pacific calendar range.

    Without window, include demo and historical games. Kickoff availability is
    derived from one server timestamp without changing provider-confirmed status.
    """
    now = utc_now()
    statement = select(Game).where(Game.league == league).options(GAME_GRAPH)
    if window:
        period = current_week(now) if window == "current" else next_seven_days(now)
        if league == "ncaab":
            day = basketball_day()
            statement = statement.where(day >= period.start.astimezone(PACIFIC).date(),
                                        day < period.end.astimezone(PACIFIC).date()).order_by(day.desc())
        else:
            statement = statement.where(Game.start_time >= period.start, Game.start_time < period.end)
    statement = statement.order_by(Game.start_time.desc().nulls_last(), Game.id)
    return [game_view(game, now, session) for game in session.scalars(statement).all()]


def game_view(game, now=None, session=None):
    """Derive availability without writing stale source state back to storage."""
    view = GameResponse.model_validate(game)
    view.result_available = game.status == "completed" and game.home_score is not None and game.away_score is not None
    now = utc_now() if now is None else now
    unavailable = game.status != "scheduled" or game.start_time is None or game.start_time <= now
    eligible = None
    if not unavailable and game.league == "ncaab" and session is not None:
        candidates, _ = resolve_candidates(game, now, session)
        eligible = {candidate.selection_id for candidate in candidates}
    for market, stored in zip(view.markets, game.markets, strict=True):
        quote = stored.current_quote
        for selection in market.selections:
            if unavailable or (eligible is not None and selection.id not in eligible):
                selection.is_active = False
            if quote is None or quote.game_id != game.id:
                continue
            if selection.side in {"home", game.home_team}:
                saved_pair = (quote.home_line, quote.home_price)
            elif selection.side in {"away", game.away_team}:
                saved_pair = (quote.away_line, quote.away_price)
            else:
                continue
            if (selection.line, selection.price) == saved_pair:
                selection.quote_provenance = QuoteProvenance(
                    observation_id=quote.id, bookmaker=quote.bookmaker,
                    fetched_at=quote.fetched_at, source_timestamp=quote.source_timestamp,
                )
    return view


@router.post("/games/refresh", response_model=RefreshResponse, tags=["Games"],
             responses={code: {"model": RefreshResponse, "description": description}
                        for code, description in [(429, "Preflight limit"), (409, "Refresh in progress"),
                                                  (503, "Database unavailable"), (422, "Invalid input")]})
async def refresh_games(request: Request, response: Response,
                        body: Annotated[RefreshRequest | None, Body()] = None):
    """Explicit refresh of the server's Pacific week; no caller-selected window.

    Finished full, partial, and provider failures return 200. data_changed tells
    callers to reload stored games even when success is false.
    """
    service = RefreshService(request.app.state.database_engine, Settings())
    if request.query_params:
        result = service.result("configuration_error")
        result.body["message"] = "Refresh failed: query parameters are not supported."
        response.status_code = 422
    else:
        result = await service.run(league=body.league if body else "ncaaf")
        response.status_code = result.http_status
    return RefreshResponse.model_validate(result.body)


@router.get("/games/{game_id}", response_model=GameResponse, tags=["Games"], responses={404: {"description": "Game not found"}})
def game_detail(game_id: UUID, session: DatabaseSession):
    return game_view(find_game(session, game_id), session=session)


@router.get("/games/{game_id}/markets", response_model=list[MarketResponse], tags=["Markets"], responses={404: {"description": "Game not found"}})
def game_markets(game_id: UUID, session: DatabaseSession):
    return game_view(find_game(session, game_id), session=session).markets


@router.get("/markets/{market_id}", response_model=MarketResponse, tags=["Markets"], responses={404: {"description": "Market not found"}})
def market_detail(market_id: UUID, session: DatabaseSession):
    market = session.scalar(select(Market).where(Market.id == market_id).options(selectinload(Market.selections)))
    if market is None:
        raise HTTPException(status_code=404, detail="Market not found")
    return next(m for m in game_view(find_game(session, market.game_id), session=session).markets if m.id == market.id)


def find_strategy(session: Session, strategy_id: UUID) -> Strategy:
    strategy = session.get(Strategy, strategy_id)
    if strategy is None:
        raise HTTPException(status_code=404, detail="Strategy not found")
    return strategy


@router.get("/strategies", response_model=list[StrategyResponse], tags=["Strategies"])
def list_strategies(session: DatabaseSession):
    return session.scalars(select(Strategy).order_by(Strategy.id)).all()


@router.post("/strategies", response_model=StrategyResponse, status_code=201, tags=["Strategies"])
def create_strategy(body: StrategyCreate, session: DatabaseSession):
    strategy = Strategy(**body.model_dump())
    session.add(strategy)
    session.commit()
    session.refresh(strategy)
    return strategy


@router.get("/strategies/{strategy_id}", response_model=StrategyDetailResponse, response_model_exclude_unset=True,
            tags=["Strategies"], responses={404: {"description": "Strategy not found"}})
def strategy_detail(strategy_id: UUID, session: DatabaseSession):
    strategy = find_strategy(session, strategy_id)
    training = (strategy_training_detail(session, strategy_id, strategy.type)
                if strategy.type in {"elo", "xgboost"} else {})
    return StrategyDetailResponse(**StrategyResponse.model_validate(strategy).model_dump(), **training)


@router.get("/strategies/{strategy_id}/configurations", response_model=list[StrategyVersionRead],
            response_model_exclude_unset=True, tags=["Strategies"])
def strategy_configurations(strategy_id: UUID, session: DatabaseSession):
    strategy = find_strategy(session, strategy_id)
    versions = session.scalars(select(StrategyVersion).where(StrategyVersion.strategy_id == strategy_id)
                               .order_by(StrategyVersion.version_number.desc())).all()
    if strategy.type != "elo":
        return versions
    staleness = version_staleness(session, versions)
    return [StrategyVersionRead(**StrategyVersionResponse.model_validate(version).model_dump(), stale=staleness[version.id])
            for version in versions]


@router.get("/strategies/{strategy_id}/versions", response_model=list[StrategyVersionSummaryResponse],
            response_model_exclude_unset=True, tags=["Strategies"])
def strategy_versions(strategy_id: UUID, session: DatabaseSession):
    versions = strategy_configurations(strategy_id, session)
    rows = observations(session, run_filters(session, local_user(session), strategy_id))
    result = []
    for version in versions:
        view = StrategyVersionSummaryResponse(**StrategyVersionRead.model_validate(version).model_dump(exclude_unset=True),
            evaluation=summarize([r for r in rows if r['strategy_version_id'] == version.id]))
        result.append(view)
    return result


@router.get('/runs/{run_id}/evaluation', tags=['Runs'])
def run_evaluation(run_id: UUID, session: DatabaseSession,
                   offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
    run = read_run(session, run_id)
    result = evaluate(session, [Run.user_id == local_user(session), Run.id == run_id], offset, limit)
    result['strategy_version_id'] = run.strategy_version_id
    result['version'] = StrategyVersionResponse.model_validate(run.strategy_version) if run.strategy_version else None
    return result


@router.get('/runs/{run_id}/predictions/{prediction_id}/searches', tags=['Runs'])
def prediction_searches(run_id: UUID, prediction_id: UUID, session: DatabaseSession,
                        offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
    return searches(session, run_id, local_user(session), prediction_id=prediction_id, offset=offset, limit=limit)


@router.get('/runs/{run_id}/games/{game_id}/searches', tags=['Runs'])
def game_searches(run_id: UUID, game_id: UUID, session: DatabaseSession,
                  offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100)):
    return searches(session, run_id, local_user(session), game_id=game_id, offset=offset, limit=limit)


@router.get('/strategies/{strategy_id}/comparison', tags=['Strategies'])
def version_comparison(strategy_id: UUID, baseline_version_id: UUID, candidate_version_id: UUID,
                       session: DatabaseSession, source_run_id: UUID | None = None):
    owner = local_user(session)
    baseline_filters = run_filters(session, owner, strategy_id, str(baseline_version_id))
    candidate_filters = run_filters(session, owner, strategy_id, str(candidate_version_id))
    if baseline_version_id == candidate_version_id:
        raise HTTPException(422, 'Comparison requires different versions')
    excluded_games = set()
    if source_run_id is not None:
        source = read_run(session, source_run_id)
        if source.strategy_id != strategy_id:
            raise HTTPException(422, 'Source run belongs to another strategy')
        excluded_games = {g.game_id for g in source.games}
    populations = [observations(session, f) for f in (baseline_filters, candidate_filters)]
    # A quote observation identifies the complete spread pair independently of
    # which side either version selected. Unknown provenance cannot be paired.
    def key(row):
        return (row['game_id'], row['observation_id'])
    fresh = [[r for r in rows if r['game_id'] not in excluded_games] for rows in populations]
    keys = [{key(r) for r in rows if r['observation_id'] is not None} for rows in fresh]
    common = keys[0] & keys[1]
    results = []
    for version_id, original, rows in zip((baseline_version_id, candidate_version_id), populations, fresh):
        # Repeated runs on a game are paired evidence, not independent samples.
        paired = {}
        for row in rows:
            if key(row) in common:
                paired.setdefault(key(row), row)
        selected = list(paired.values())
        results.append(dict(strategy_version_id=version_id, **summarize(selected),
                            search_diagnostics=diagnostics(session, selected),
                            source_excluded_count=len(original) - len(rows),
                            unmatched_count=sum(key(r) not in common for r in rows),
                            repeated_observation_count=sum(key(r) in common for r in rows) - len(selected)))
    return dict(population='paired saved spread observations', common_game_count=len({k[0] for k in common}),
                source_run_id=source_run_id, source_exclusion_applied=source_run_id is not None,
                excluded_game_ids=sorted(excluded_games, key=str),
                excluded_game_count=len(excluded_games), versions=results)


@router.post("/strategies/{strategy_id}/versions", response_model=StrategyVersionResponse,
             status_code=201, tags=["Strategies"])
def strategy_version_create(strategy_id: UUID, body: StrategyVersionCreate, session: DatabaseSession):
    return publish_version(session, strategy_id, body)


@router.post("/strategies/{strategy_id}/decisions", status_code=410, deprecated=True, tags=["Strategies"],
             responses={410: {"description": "Preview retired; create a Run with POST /api/runs"}})
def preview_decisions(strategy_id: UUID):
    """Retired. Submit POST /api/runs and read its persisted execution progress."""
    raise HTTPException(410, "Decision preview retired; create a Run with POST /api/runs")


@router.post("/runs", response_model=RunCreationResponse, status_code=201, tags=["Runs"], responses={200: {"model": RunCreationResponse, "description": "Original persisted result replayed"}, 404: {"description": "Strategy or game not found"}, 409: {"description": "Inactive strategy, no eligible games, or request key conflict"}})
def run_create(body: RunCreate, session: DatabaseSession, response: Response,
               idempotency_key: Annotated[UUID, Header(alias="Idempotency-Key")]):
    """Accept durable queued work without inference; replay returns current saved state."""
    saved, created = create_run(session, body, idempotency_key)
    response.status_code = 201 if created else 200
    return saved


@router.get("/runs/{run_id}/execution", response_model=ExecutionResponse, tags=["Runs"],
            responses={404: {"description": "Run not found"}})
def run_execution(run_id: UUID, session: DatabaseSession):
    """Read one owner-scoped snapshot; polling never executes predictions."""
    snapshot = execution_snapshot(session, run_id, local_user(session))
    if snapshot is None:
        raise HTTPException(404, "Run not found")
    return snapshot


@router.get("/runs", response_model=list[RunResponse], tags=["Runs"])
def runs_list(session: DatabaseSession, league: Literal["ncaaf", "ncaab"] = "ncaaf"):
    owner = local_user(session)
    runs = session.scalars(select(Run).where(Run.user_id == owner, league_filter(league)).options(*RUN_GRAPH).order_by(Run.start_time.desc(), Run.id)).all()
    return [run_response(run) for run in runs]


@router.post("/runs/{run_id}/settle", response_model=SettlementResponse, tags=["Runs"],
             responses={404: {"description": "Run not found"},
                        409: {"description": "Invalid snapshot or accounting overflow"},
                        422: {"description": "Invalid input"}})
async def run_settle(run_id: UUID, request: Request, session: DatabaseSession):
    """Explicitly settle saved results; no request body or provider refresh."""
    if await request.body():
        raise HTTPException(422, "Settlement accepts no body")
    return await run_in_threadpool(settle_run, session, run_id)


@router.get("/runs/{run_id}", response_model=RunResponse, tags=["Runs"])
def run_detail(run_id: UUID, session: DatabaseSession):
    return run_response(read_run(session, run_id))


@router.get("/runs/{run_id}/bets", response_model=list[BetResponse], tags=["Bets"])
def run_bets(run_id: UUID, session: DatabaseSession):
    return ordered_bets(read_run(session, run_id))


@router.get("/bets/{bet_id}", response_model=BetResponse, tags=["Bets"])
def bet_detail(bet_id: UUID, session: DatabaseSession):
    owner = local_user(session)
    bet = session.scalar(select(Bet).join(Run).where(Bet.id == bet_id, Run.user_id == owner))
    if bet is None:
        raise HTTPException(404, "Bet not found")
    return bet_response(bet)
