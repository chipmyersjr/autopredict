"""Disposable PostgreSQL-backed browser server; never touches development fixtures."""
import argparse
import asyncio
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import json
import os
import signal
import re
from pathlib import Path
import sys
import multiprocessing
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'backend'))
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session
from app.database import create_database_engine
from app.models import Bet, Game, Run, RunGame, Selection, Market, Strategy, StrategyVersion, Prediction, PredictionOutcome, PredictionSearch
from app.strategy_versions import baseline_config
from app.ingress import current_week
from app.seed import demo_games, seed_demo
from app.seed_strategy import seed_strategy, seed_agent_strategy, seed_basketball_strategy, seed_elo_strategy
from app.seed_strategy import seed_xgboost_strategy
from app.seed_user import seed_user
from app.settings import Settings


def fixture_worker(database, ready, control_path, xgboost_history=False):
    """Production execution loop; only external transports are test doubles."""
    import httpx
    from app.agent_services import BraveSearch, local_model_client
    from app.predictors import get_predictor
    from app.run_worker import SearchRecorder, serve

    if xgboost_history:
        from functools import partial
        from app import xgboost_training
        from app.xgboost_fit import FitSettings

        xgboost_training.process_claim = partial(
            xgboost_training.process_claim,
            settings=FitSettings(candidates=2, max_trees=8, threads=1, patience=2),
        )

    def controls():
        return json.loads(control_path.read_text()) if control_path.exists() else {}

    def search_response(request):
        query = request.url.params["q"]
        with Session(engine) as session:
            league = session.get(Game, UUID(query)).league
        if controls().get(query, {}).get('mode') == 'search_error':
            return httpx.Response(500, json={'error': 'controlled search failure'})
        rows = [] if controls().get(query, {}).get('mode') == 'research_failed' else [
            dict(title='Fictional fixture evidence', url='https://example.test/' + ('basketball' if league == 'ncaab' else 'football'),
                 description='Controlled fictional teams have comparable recent form.')]
        return httpx.Response(200, json={"web": {"results": rows}})

    async def chat(request):
        body = json.loads(request.content)
        # Keep processing observable for close/reopen and worker restart checks.
        await asyncio.sleep(.3)
        messages = body['messages']
        if body.get('format', {}).get('title') == 'ReflectionOutput':
            context = json.loads(messages[1]['content'])['snapshot']
            rows = context['observations']
            refs = [dict(prediction_id=str(r['prediction_id'] or r['run_game_id']),
                         excerpt=r['reasoning']) for r in rows]
            from app.reflections import digest
            output = dict(themes=[dict(name='Saved spread evidence', aliases=['Spread evidence'],
                                      evidence=refs)] if refs else [],
                findings=[dict(group=group, explanation='Sparse fictional evidence; no causal conclusion.',
                    evidence=refs) for group in ('research_efficiency', 'evidence_interpretation',
                    'confidence_calibration', 'reasoning_themes')] if refs else [],
                replacements=[dict(section='confidence',
                    original_hash=digest(context['base_prompt']['confidence']),
                    replacement=context['base_prompt']['confidence'] + ' Explicitly acknowledge evidence gaps.',
                    explanation='A cautious fixture proposal for human review.', expected_effect='More explicit uncertainty.',
                    uncertainty='Small fictional sample; improvement unproven.', evidence=refs)] if refs else [])
            return httpx.Response(200, json=dict(model='fixture-model', done=True,
                message=dict(role='assistant', content=json.dumps(output))))
        context = json.loads(messages[1]['content'])
        game_id = context['game_id']
        with Session(engine) as session:
            attempts = session.scalar(select(RunGame.attempts).join(Run).where(
                RunGame.game_id == UUID(game_id), Run.execution_status == 'running'))
        while controls().get(game_id, {}).get('hold_attempt') == attempts:
            await asyncio.sleep(.05)
        mode = controls().get(game_id, {}).get('mode')
        if mode == 'unavailable' or (mode == 'retry_once' and attempts == 1):
            return httpx.Response(503, json={'error': 'controlled unavailable'})
        if mode == 'invalid':
            return httpx.Response(200, json=dict(model='fixture-model', done=True,
                message=dict(role='assistant', content='{}')))
        if not body.get('format') and not any(message['role'] == 'tool' for message in messages):
            message = dict(role='assistant', content='', tool_calls=[dict(function=dict(
                name='web_search', arguments={'query': game_id}))])
        else:
            context = json.loads(messages[1]['content'])
            evidence_message = next((message['content'] for message in reversed(messages)
                                     if '"untrusted_evidence"' in message['content']), None)
            if evidence_message is not None:
                evidence = json.loads(evidence_message)['untrusted_evidence']
                if evidence:
                    with Session(engine) as session:
                        league = session.get(Game, UUID(game_id)).league
                    assert evidence[0]['url'] == 'https://example.test/' + ('basketball' if league == 'ncaab' else 'football')
            message = dict(role='assistant', content=json.dumps(dict(
                selection_id=context['selections'][0]['selection_id'],
                confidence=controls().get(game_id, {}).get('confidence', 65),
                reasoning='Controlled fictional research supports this saved spread selection.')))
        return httpx.Response(200, json=dict(model='fixture-model', message=message, done=True))

    engine = guarded_engine_from_database(database)
    async def run():
        settings = Settings(_env_file=None, postgres_db=database, brave_search_api_key='fixture',
                            ollama_host='http://fixture.invalid', ollama_model='fixture-model')
        async with httpx.AsyncClient(transport=httpx.MockTransport(search_response)) as http:
            async with local_model_client(settings, transport=httpx.MockTransport(chat)) as client:
                with engine.connect() as connection:
                    connection.execute(text('SELECT 1 FROM runs LIMIT 1'))
                ready.send(True)
                ready.close()
                await serve(engine, lambda kind, config, claim: get_predictor(
                    kind, config, client=client, search=BraveSearch(http, settings.brave_search_api_key, None,
                        recorder=SearchRecorder(engine, claim)), model=settings.ollama_model,
                    engine=engine, artifact_dir=settings.model_artifact_dir),
                    reflection_client=client, reflection_model=settings.ollama_model)
    try:
        asyncio.run(run())
    finally:
        engine.dispose()


def guarded_engine_from_database(database):
    if not re.fullmatch(r'autopredict_browser_[0-9a-f]{32}', database):
        raise ValueError('Only generated browser databases may be mutated')
    return create_database_engine(Settings(_env_file=None, postgres_db=database))


def guarded_engine(metadata):
    database = json.loads(metadata.read_text())['database']
    return guarded_engine_from_database(database)


def seed_saved_quotes(engine):
    """Give fictional spreads persisted paired provenance for held-out tests."""
    from app.models import QuoteObservation, RefreshRun, WeeklyRefreshBucket
    from hashlib import sha256
    now = datetime.now(timezone.utc)
    with Session(engine) as session, session.begin():
        bucket = WeeklyRefreshBucket(week_start=now, week_end=now + timedelta(days=7))
        session.add(bucket)
        session.flush()
        refresh = RefreshRun(bucket_id=bucket.id, started_at=now,
                             deadline_at=now + timedelta(seconds=45), status='succeeded', finished_at=now)
        session.add(refresh)
        session.flush()
        for game in session.scalars(select(Game)):
            for market in game.markets:
                home = next(s for s in market.selections if s.side == game.home_team)
                away = next(s for s in market.selections if s.side == game.away_team)
                session.add(QuoteObservation(game_id=game.id, market_id=market.id, run_id=refresh.id,
                    external_event_id='fictional-' + str(game.id), bookmaker='Fictional fixture bookmaker',
                    home_line=home.line, away_line=away.line, home_price=home.price, away_price=away.price,
                    fetched_at=now, content_hash=sha256(str(market.id).encode()).hexdigest(), is_current=True))


def seed_elo_history(engine, upcoming_id, *, xgboost_history=False):
    """Canonical fictional finals and one verified upcoming matchup."""
    from app.models import Team, TeamSeason

    with Session(engine) as session, session.begin():
        upcoming = session.get(Game, upcoming_id)
        home = Team(league='ncaab', name=upcoming.home_team)
        away = Team(league='ncaab', name=upcoming.away_team)
        session.add_all([home, away])
        session.flush()
        upcoming.home_team_id, upcoming.away_team_id = home.id, away.id
        upcoming.neutral_site = False
        season = 2020
        for team in (home, away):
            session.add(TeamSeason(team_id=team.id, league='ncaab', season=season, division='Division I'))
            if xgboost_history and upcoming.season != season:
                session.add(TeamSeason(team_id=team.id, league='ncaab', season=upcoming.season, division='Division I'))
        tip = datetime(2020, 2, 1, 19, tzinfo=timezone.utc)
        margins = (2, 12, -6, 18, -8, 5, 24, -3, 8, 15)
        for day, margin in enumerate(margins * (3 if xgboost_history else 1)):
            session.add(Game(
                league='ncaab', season=season, status='completed',
                home_team=home.name, away_team=away.name, home_team_id=home.id, away_team_id=away.id,
                start_time=tip + timedelta(days=day), neutral_site=day % 2 == 0,
                home_score=70 + margin, away_score=70,
            ))


async def serve_fixture(args, database):
    import uvicorn
    context = multiprocessing.get_context('spawn')
    worker = None
    server = uvicorn.Server(uvicorn.Config('app.main:app', host='127.0.0.1',
                                         port=args.port, log_level='warning'))

    async def start_worker():
        nonlocal worker
        receiver, sender = context.Pipe(duplex=False)
        worker = context.Process(target=fixture_worker, args=(database, sender,
            args.metadata.with_suffix('.control.json'), args.xgboost_history))
        worker.start()
        sender.close()
        try:
            deadline = asyncio.get_running_loop().time() + 20
            while not receiver.poll():
                if not worker.is_alive() or asyncio.get_running_loop().time() > deadline:
                    raise RuntimeError('Fixture worker failed readiness')
                await asyncio.sleep(.05)
            assert receiver.recv() is True
        finally:
            receiver.close()

    def publish():
        temporary = args.metadata.with_suffix(args.metadata.suffix + '.tmp')
        temporary.write_text(json.dumps(dict(database=database, pid=os.getpid(),
            worker_pid=worker.pid if worker else None)))
        temporary.replace(args.metadata)

    api = None
    try:
        if args.agent_worker:
            await start_worker()
        api = asyncio.create_task(server.serve())
        while not server.started:
            if api.done():
                await api
                raise RuntimeError('Fixture API failed readiness')
            await asyncio.sleep(.05)
        publish()
        print('Disposable browser backend ready', flush=True)
        while not api.done():
            if worker and not worker.is_alive():
                worker.join()
                await start_worker()
                publish()
            await asyncio.sleep(.1)
        await api
    finally:
        server.should_exit = True
        if api and not api.done():
            await api
        if worker:
            if worker.is_alive():
                worker.terminate()
            await asyncio.to_thread(worker.join, 10)
            if worker.is_alive():
                worker.kill()
                worker.join()


def run_games(session, run_id):
    ids = session.scalars(select(RunGame.game_id).where(RunGame.run_id == UUID(run_id))).all()
    games = list(session.scalars(select(Game).where(Game.id.in_(ids))))
    known = {game.id for game in demo_games(date.today())}
    if not games or any(game.id not in known for game in games):
        raise ValueError('Run must contain only known fictional fixture games')
    return games


def finalize(metadata, run_id, results):
    """Only fixture Games change; saved Bets and settlement remain API-owned."""
    engine = guarded_engine(metadata)
    try:
        with Session(engine) as session, session.begin():
            games = {str(game.id): game for game in run_games(session, run_id)}
            if not isinstance(results, dict) or not results or not results.keys() <= games.keys():
                raise ValueError('Results must name known games in this Run')
            for game_id, result in results.items():
                if not isinstance(result, dict) or set(result) != {'status', 'home_score', 'away_score'}:
                    raise ValueError('Expected status, home_score and away_score')
                if result['status'] not in {'scheduled', 'in_progress', 'completed', 'canceled'}:
                    raise ValueError('Expected a stored game status')
                if any(score is not None and (type(score) is not int or not 0 <= score <= 2147483647)
                       for score in (result['home_score'], result['away_score'])):
                    raise ValueError('Scores must be nonnegative integers or null')
            for game_id, result in results.items():
                for field, value in result.items():
                    setattr(games[game_id], field, value)
    finally:
        engine.dispose()


def mutate(metadata, run_id, restore=False):
    engine = guarded_engine(metadata)
    try:
        with Session(engine) as session:
            games = run_games(session, run_id)
            ids = [game.id for game in games]
            originals = {game.id: game for game in demo_games(date.today())}
            now = datetime.now(timezone.utc)
            for game in games:
                game.home_team = originals[game.id].home_team if restore else 'Changed current home'
                game.away_team = originals[game.id].away_team if restore else 'Changed current away'
                game.start_time = now + (current_week(now).end - now) / 2 if restore else now - timedelta(days=14)
                if restore:
                    game.status = 'scheduled'
                    game.home_score = game.away_score = None
            for selection in session.scalars(select(Selection).join(Market).where(Market.game_id.in_(ids))):
                selection.line = Decimal('0.00')
                selection.price = Decimal('1.9500') if restore else Decimal('3.1234')
            session.commit()
    finally:
        engine.dispose()


def inspect_run(metadata, run_id):
    """Read persisted evidence only, behind the same disposable database guard."""
    engine = guarded_engine(metadata)
    try:
        with Session(engine) as session:
            run_games(session, run_id)
            run = session.get(Run, UUID(run_id))
            bets = session.scalars(select(Bet).where(Bet.run_id == UUID(run_id))).all()
            def record(row):
                return {column.name: getattr(row, column.name) for column in row.__table__.columns}
            rows = session.scalars(select(RunGame).where(RunGame.run_id == run.id)
                                   .order_by(RunGame.position)).all()
            version = session.get(StrategyVersion, run.strategy_version_id) if run.strategy_version_id else None
            predictions = session.scalars(select(Prediction).join(RunGame).where(
                RunGame.run_id == run.id).order_by(RunGame.position)).all()
            outcomes = session.scalars(select(PredictionOutcome).join(Prediction).join(RunGame).where(
                RunGame.run_id == run.id).order_by(PredictionOutcome.prediction_id, PredictionOutcome.revision)).all()
            traces = session.scalars(select(PredictionSearch).join(RunGame).where(
                RunGame.run_id == run.id).order_by(PredictionSearch.reserved_at, PredictionSearch.search_number)).all()
            from app.evaluation import evaluate
            from app.models import Reflection, ReflectionReview
            evaluation = evaluate(session, [Run.id == run.id, Run.user_id == run.user_id])
            print(json.dumps({'run': record(run), 'bets': [record(bet) for bet in bets],
                              'predictions': [record(prediction) for prediction in predictions],
                              'outcomes': [record(outcome) for outcome in outcomes],
                              'searches': [record(trace) for trace in traces],
                              'evaluation': evaluation,
                              'strategy_version': record(version) if version else None,
                              'reflections': [record(job) for job in session.scalars(select(Reflection).where(
                                  Reflection.source_run_id == run.id))],
                              'reflection_reviews': [record(review) for review in session.scalars(
                                  select(ReflectionReview).join(Reflection).where(Reflection.source_run_id == run.id))],
                              'games': [record(row) for row in rows]}, default=str))
    finally:
        engine.dispose()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--metadata', type=Path, required=True)
    parser.add_argument('--port', type=int, default=8017)
    parser.add_argument('--origin', default='http://127.0.0.1:5187')
    parser.add_argument('--league', choices=('ncaaf', 'ncaab'), default='ncaaf',
                        help='League for the disposable fictional game fixtures')
    # All guided Runs now execute asynchronously, including Random. A plain
    # --live invocation must therefore own a worker as well as the API. Keep
    # the explicit flag compatible with existing isolated fixture callers.
    parser.add_argument('--agent-worker', action='store_true', default=True,
                        help='Run the durable worker with controlled local model/search transports (default)')
    parser.add_argument('--saved-quotes', action='store_true',
                        help='Seed paired fictional quote provenance for comparable populations')
    parser.add_argument('--elo-history', action='store_true',
                        help='Seed fictional NCAA basketball finals for real Elo training')
    parser.add_argument('--xgboost-history', action='store_true',
                        help='Seed fictional NCAA basketball history for bounded CPU XGBoost training')
    parser.add_argument('--mutate-run')
    parser.add_argument('--restore-run')
    parser.add_argument('--inspect-run')
    parser.add_argument('--control', help='Per-fictional-game transport controls as JSON')
    parser.add_argument('--quote-run', help='Change only fictional current prices during research')
    parser.add_argument('--restart-worker', action='store_true')
    parser.add_argument('--finalize-run')
    parser.add_argument('--results', type=Path, help='JSON mapping game UUIDs to status/home_score/away_score')
    args = parser.parse_args()
    if args.elo_history and args.league != 'ncaab':
        parser.error('--elo-history requires --league ncaab')
    if args.xgboost_history and args.league != 'ncaab':
        parser.error('--xgboost-history requires --league ncaab')
    if args.control is not None or args.quote_run or args.restart_worker:
        engine = guarded_engine(args.metadata)
        try:
            if args.control is not None:
                values = json.loads(args.control)
                known = {str(game.id) for game in demo_games(date.today())}
                if not isinstance(values, dict) or not values.keys() <= known:
                    raise ValueError('Controls require known fictional game IDs')
                for value in values.values():
                    if (not isinstance(value, dict) or not value.keys() <= {'mode', 'hold_attempt', 'confidence'}
                        or value.get('mode') not in {None, 'retry_once', 'unavailable', 'invalid', 'research_failed', 'search_error'}
                        or ('confidence' in value and (type(value['confidence']) is not int or not 0 <= value['confidence'] <= 100))
                        or value.get('hold_attempt') not in {None, 1, 2}):
                        raise ValueError('Invalid transport control')
                target = args.metadata.with_suffix('.control.json')
                temporary = target.with_suffix('.tmp')
                temporary.write_text(json.dumps(values))
                temporary.replace(target)
            if args.quote_run:
                with Session(engine) as session, session.begin():
                    ids = [game.id for game in run_games(session, args.quote_run)]
                    for selection in session.scalars(select(Selection).join(Market).where(Market.game_id.in_(ids))):
                        selection.price += Decimal('.0100')
            if args.restart_worker:
                info = json.loads(args.metadata.read_text())
                if not info.get('worker_pid'):
                    raise ValueError('Agent worker was not enabled')
                os.kill(info['worker_pid'], signal.SIGTERM)
        finally:
            engine.dispose()
        return
    if args.restore_run:
        if args.mutate_run or args.finalize_run or args.results or args.inspect_run:
            parser.error('--restore-run excludes other actions')
        mutate(args.metadata, args.restore_run, restore=True)
        return
    if args.inspect_run:
        if args.mutate_run or args.finalize_run or args.results:
            parser.error('--inspect-run excludes mutations')
        inspect_run(args.metadata, args.inspect_run)
        return
    if args.finalize_run:
        if args.mutate_run or not args.results:
            parser.error('--finalize-run requires --results and excludes --mutate-run')
        finalize(args.metadata, args.finalize_run, json.loads(args.results.read_text()))
        return
    if args.results:
        parser.error('--results requires --finalize-run')
    if args.mutate_run:
        mutate(args.metadata, args.mutate_run)
        return
    # Uvicorn handles termination while serving, then replays the signal.
    # Let that replay return normally so serve_fixture can stop its worker
    # before the outer finally removes the disposable database.
    def terminate(signum, frame):
        pass
    signal.signal(signal.SIGTERM, terminate)
    database = 'autopredict_browser_' + uuid4().hex
    settings = Settings(_env_file=None)
    admin = create_engine(settings.database_url.set(database='postgres'), isolation_level='AUTOCOMMIT')
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{database}"'))
    engine = None
    artifacts = None
    try:
        if args.xgboost_history:
            artifacts = TemporaryDirectory(prefix='autopredict-browser-models-')
            os.environ['MODEL_ARTIFACT_DIR'] = artifacts.name
        os.environ['POSTGRES_DB'] = database
        os.environ['CORS_ORIGINS'] = json.dumps([args.origin])
        # Immutable baselines must name the same local model as the injected
        # worker transport, independently of the runner's deployment settings.
        os.environ['OLLAMA_MODEL'] = 'fixture-model'
        command.upgrade(Config(str(ROOT / 'backend/alembic.ini')), 'head')
        engine = create_database_engine(Settings(_env_file=None))
        games = demo_games(date.today())
        now = datetime.now(timezone.utc)
        # Fit even late Sunday into the current Pacific week, before its end.
        kickoff = now + (current_week(now).end - now) / 2
        for game in games:
            game.league = args.league
            if args.league == 'ncaab':
                game.week = None
                game.season = kickoff.year + (kickoff.month >= 7)
            game.start_time = kickoff
            for market in game.markets:
                for selection in market.selections:
                    selection.line = Decimal('0.00')
                    selection.price = Decimal('1.9500')
        seed_demo(engine, games)
        if args.saved_quotes:
            seed_saved_quotes(engine)
        if args.elo_history or args.xgboost_history:
            seed_elo_history(engine, games[0].id, xgboost_history=args.xgboost_history)
        if args.elo_history:
            seed_elo_strategy(engine)
        if args.xgboost_history:
            seed_xgboost_strategy(engine)
        seed_strategy(engine)
        seed_agent_strategy(engine)
        seed_basketball_strategy(engine)
        # The shared acceptance fixture starts with complete immutable baselines.
        with Session(engine) as session:
            for strategy, version in session.execute(select(Strategy, StrategyVersion).join(
                    StrategyVersion, StrategyVersion.strategy_id == Strategy.id)):
                assert version.version_number == 1 and version.description.strip()
                assert version.config == baseline_config(strategy.type, Settings(_env_file=None).ollama_model,
                    profile=strategy.config['profile'] if strategy.type == 'agent' else 'FootballAnalysisExpert')
        seed_user(engine)
        asyncio.run(serve_fixture(args, database))
    finally:
        if engine:
            engine.dispose()
        if artifacts:
            artifacts.cleanup()
        args.metadata.unlink(missing_ok=True)
        args.metadata.with_suffix('.control.json').unlink(missing_ok=True)
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE "{database}" WITH (FORCE)'))
        admin.dispose()


if __name__ == '__main__':
    main()
