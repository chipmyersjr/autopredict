"""Cross-profile PostgreSQL oracles; all inference and research are controlled."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agent_services import StopRunResearch
from app.models import (Game, PredictionSearch, ReflectionEvidence, ReflectionTheme,
                        Run, RunGame, Strategy, StrategyVersion)
from app.predictors import AgentDecision
from app.run_worker import begin_attempt, claim_next, process_claim, reserve_search
from app.seed_strategy import (AGENT_STRATEGY_ID, BASKETBALL_STRATEGY_ID,
                               seed_agent_strategy, seed_basketball_strategy)
from test_reflections import ReviewDouble, execute
from test_runs import api, body, post
from test_strategies import NOW
from test_strategy_versions import publish, versions


@pytest.mark.parametrize('status', [200, 500])
def test_both_profiles_charge_controlled_brave_responses_to_one_account(api, status):
    import httpx
    from app.agent_services import BraveSearch, ResearchFailure
    from app.run_worker import SearchRecorder

    client, engine, games = api
    seed_agents(engine)
    for strategy in (AGENT_STRATEGY_ID, BASKETBALL_STRATEGY_ID):
        create_run(client, games[:1], strategy)
    calls = []

    def respond(request):
        calls.append(request)
        return httpx.Response(status, json={'web': {'results': []}})

    async def research():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
            for _ in range(2):
                claim = claim_next(engine)
                begin_attempt(engine, claim)
                search = BraveSearch(http, SecretStr('fixture-key'), None,
                                     recorder=SearchRecorder(engine, claim))
                if status == 200:
                    assert await search.web_search('Pregame availability', purpose='Availability') == []
                else:
                    with pytest.raises(ResearchFailure):
                        await search.web_search('Pregame availability', purpose='Availability')
    asyncio.run(research())
    assert len(calls) == 2
    with Session(engine) as session:
        assert sum(session.get(Strategy, AGENT_STRATEGY_ID).brave_daily_usage.values()) == 2
        assert session.get(Strategy, BASKETBALL_STRATEGY_ID).brave_daily_usage == {}
        traces = list(session.scalars(select(PredictionSearch)))
        assert len(traces) == 2
        assert all(t.status == ('empty' if status == 200 else 'failed') for t in traces)
        assert all(t.completed_at is not None for t in traces)


def seed_agents(engine):
    seed_agent_strategy(engine)
    seed_basketball_strategy(engine)


def create_run(client, games, strategy):
    response = post(client, {**body(games), 'strategy_id': str(strategy)})
    assert response.status_code == 201, response.text
    return response.json()['run']


def reflect(client, strategy, run_id, **extra):
    return client.post(f'/api/strategies/{strategy}/reflections',
        json=dict(source_run_id=run_id, **extra),
        headers={'Idempotency-Key': str(uuid4())})


def test_shared_cap_serializes_football_and_basketball_reservations(api, monkeypatch):
    client, engine, games = api
    monkeypatch.setattr("app.run_worker.db_now", lambda session: NOW + timedelta(hours=7))
    seed_agents(engine)
    runs = [create_run(client, games[:1], strategy)
            for strategy in (AGENT_STRATEGY_ID, BASKETBALL_STRATEGY_ID)]
    claims = [claim_next(engine), claim_next(engine)]
    for claim in claims:
        assert claim is not None
        begin_attempt(engine, claim)
    today = NOW.date().isoformat()
    with Session(engine) as session, session.begin():
        # The fixture clock is October 1: both profiles share 32 slots.
        session.get(Strategy, AGENT_STRATEGY_ID).brave_daily_usage = {today: 31}
    barrier = Barrier(2)

    def reserve(claim):
        barrier.wait(timeout=10)
        try:
            return reserve_search(engine, claim, 'Pregame availability', 'Availability')
        except StopRunResearch as error:
            assert 'allowance is 32' in str(error)
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(reserve, claim) for claim in claims]
        results = [future.result(timeout=20) for future in futures]
    assert sum(value is not None for value in results) == 1
    # The losing transaction rolls back every local charge and trace. Neither
    # profile gains another allowance, even before any HTTP dispatch occurs.
    for claim in claims:
        with pytest.raises(StopRunResearch, match='allowance is 32'):
            reserve_search(engine, claim)
    with Session(engine) as session:
        assert session.get(Strategy, AGENT_STRATEGY_ID).brave_daily_usage == {today: 32}
        assert session.get(Strategy, BASKETBALL_STRATEGY_ID).brave_daily_usage == {}
        assert sorted(session.get(Run, UUID(run['id'])).search_calls for run in runs) == [0, 1]
        assert sorted(session.scalars(select(RunGame.search_calls))) == [0, 1]
        assert session.scalar(select(func.count()).select_from(PredictionSearch)) == 1


def test_basketball_publication_evaluation_and_reflection_are_isolated(api, monkeypatch):
    client, engine, games = api
    seed_agents(engine)
    football = versions(client, AGENT_STRATEGY_ID)[0]
    basketball = versions(client, BASKETBALL_STRATEGY_ID)[0]
    for left, right in ((football, basketball), (basketball, football)):
        for field in ('parent_version_id', 'expected_latest_id'):
            assert publish(client, left, **{field: right['id']}).status_code == 422
        assert post(client, {**body(games[:1]), 'strategy_id': left['strategy_id'],
                            'strategy_version_id': right['id']}).status_code == 422
        # The composite database FK independently enforces parent pairing.
        with Session(engine) as session:
            session.add(StrategyVersion(strategy_id=UUID(left['strategy_id']), version_number=2,
                description='Invalid foreign parent', config=left['config'],
                parent_version_id=UUID(right['id'])))
            with pytest.raises(IntegrityError):
                session.commit()

    config = {**basketball['config'], 'min_confidence': 90}
    response = publish(client, basketball, config=config, parent_version_id=basketball['id'])
    assert response.status_code == 201, response.text
    current = response.json()
    assert current['parent_version_id'] == basketball['id']
    assert versions(client, AGENT_STRATEGY_ID) == [football]

    async def forbidden(*args, **kwargs):
        pytest.fail('Isolation tests must never contact a research provider')
    monkeypatch.setattr('app.agent_services.BraveSearch.web_search', forbidden)

    class ControlledPredictor:
        async def predict(self, value):
            return AgentDecision(selection_id=value.selections[0].selection_id,
                confidence=95 if value.game_id == games[0].id else 80,
                reasoning='Verified availability supports the saved spread.')

    runs = {strategy: create_run(client, games[:2], strategy)
            for strategy in (AGENT_STRATEGY_ID, BASKETBALL_STRATEGY_ID)}
    for _ in runs:
        asyncio.run(process_claim(engine, claim_next(engine), lambda *_: ControlledPredictor()))
    with Session(engine) as session, session.begin():
        for game in session.scalars(select(Game).where(Game.id.in_([g.id for g in games[:2]]))):
            game.status, game.home_score, game.away_score = 'completed', 31, 0

    evaluations = {}
    for strategy, run in runs.items():
        assert client.post(f"/api/runs/{run['id']}/settle").status_code == 200
        evaluation = client.get(f"/api/runs/{run['id']}/evaluation").json()
        evaluations[strategy] = evaluation
        assert evaluation['all_forecasts']['forecast_count'] == 2
        assert {r['run_id'] for r in evaluation['rows']} == {run['id']}
        expected_pin = current['id'] if strategy == BASKETBALL_STRATEGY_ID else football['id']
        assert {r['strategy_version_id'] for r in evaluation['rows']} == {expected_pin}
        scored = evaluation['all_forecasts']['probability_contracts']['decisive-spread-v1']
        assert scored['brier']['denominator'] == 2
        assert scored['brier']['value'] == pytest.approx(sum(
            (r['confidence'] / 100 - (r['outcome'] == 'won')) ** 2 for r in evaluation['rows']) / 2)
        dash = client.get('/api/dashboard', params={'strategy_id': str(strategy)}).json()
        assert dash['run_count'] == 1
        assert dash['evaluation']['all_forecasts'] == evaluation['all_forecasts']
    assert evaluations[BASKETBALL_STRATEGY_ID]['executed_only']['forecast_count'] == 1
    assert evaluations[BASKETBALL_STRATEGY_ID]['abstained_count'] == 1
    assert evaluations[AGENT_STRATEGY_ID]['executed_only']['forecast_count'] == 2
    assert client.get('/api/dashboard', params={'strategy_id': str(BASKETBALL_STRATEGY_ID),
        'strategy_version_id': football['id']}).status_code == 422

    jobs = {}
    for strategy, foreign in ((AGENT_STRATEGY_ID, BASKETBALL_STRATEGY_ID),
                              (BASKETBALL_STRATEGY_ID, AGENT_STRATEGY_ID)):
        assert reflect(client, strategy, runs[foreign]['id']).status_code == 404
        foreign_base = current['id'] if foreign == BASKETBALL_STRATEGY_ID else football['id']
        assert reflect(client, strategy, runs[strategy]['id'],
                       review_base_version_id=foreign_base).status_code == 422
        response = reflect(client, strategy, runs[strategy]['id'])
        assert response.status_code == 202, response.text
        job = response.json()
        assert job['snapshot']['cumulative']['count'] == 0
        assert {r['run_id'] for r in job['snapshot']['observations']} == {runs[strategy]['id']}
        execute(engine, ReviewDouble())
        jobs[strategy] = client.get('/api/reflections/' + job['id']).json()
        assert jobs[strategy]['status'] == 'completed'

    job = jobs[BASKETBALL_STRATEGY_ID]
    proposal = job['result']['replacements'][0]
    approved = client.post('/api/reflections/' + job['id'] + '/approve', json=dict(
        description='Basketball calibration review', expected_latest_id=current['id'],
        selected_replacements=[dict(section=proposal['section'], original_hash=proposal['original_hash'])]))
    assert approved.status_code == 200, approved.text
    successor = versions(client, BASKETBALL_STRATEGY_ID)[0]
    assert successor['id'] == approved.json()['approval_version_id']
    assert successor['parent_version_id'] == current['id']
    assert successor['reflection_id'] == job['id']
    assert versions(client, AGENT_STRATEGY_ID) == [football]
    with Session(engine) as session:
        for strategy, run in runs.items():
            evidence = session.execute(select(ReflectionEvidence, ReflectionTheme)
                .join(ReflectionTheme, ReflectionTheme.id == ReflectionEvidence.theme_id)
                .where(ReflectionTheme.strategy_id == strategy)).all()
            assert len(evidence) == 2
            assert {str(item.evidence['run_id']) for item, _ in evidence} == {run['id']}
    fresh = reflect(client, BASKETBALL_STRATEGY_ID, runs[BASKETBALL_STRATEGY_ID]['id'],
                    review_base_version_id=successor['id'])
    assert fresh.status_code == 202, fresh.text
    assert fresh.json()['snapshot']['cumulative']['count'] == 2
    assert client.get(f'/api/strategies/{BASKETBALL_STRATEGY_ID}/reflections').json()
