"""Reflection oracles use frozen fictional evidence and injected local models only."""
import asyncio
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text, func
from sqlalchemy.orm import Session

from app import reflections as reflection
from app.models import Reflection, ReflectionEvidence, ReflectionTheme, Game, Run, User
from app.predictors import AgentDecision
from app.run_worker import claim_next as claim_run, process_claim as process_run, LostClaim
from app.seed_strategy import seed_agent_strategy, AGENT_STRATEGY_ID
from test_runs import api, body, post


def observation(**kw):
    return dict(prediction_id=str(uuid4()), run_game_id=str(uuid4()), run_id=str(uuid4()),
        strategy_version_id=str(uuid4()), settlement_revision=1, settlement_evidence={},
        confidence=80, reasoning='Verified availability supports the saved spread.', outcome='won',
        disposition='accepted', **kw)


def output(rows):
    return dict(themes=[dict(name='Verified availability', aliases=['Availability'],
        evidence=[dict(prediction_id=reflection.reference(r), excerpt=r['reasoning']) for r in rows])],
        findings=[], replacements=[])


def test_eligibility_and_structured_references():
    rows = [observation() for _ in range(3)]
    rows[1]['outcome'] = 'void'
    rows[2]['reasoning'] = ' '
    assert reflection.eligible(rows) == rows[:1]
    snapshot = dict(observations=rows[:1], cumulative={'evidence': []}, base_prompt={'confidence': 'Original'})
    valid = output(rows[:1])
    assert reflection.validate_output(snapshot, valid).themes[0].name == 'Verified availability'
    valid['themes'][0]['evidence'][0]['excerpt'] = 'invented fact'
    with pytest.raises(ValueError):
        reflection.validate_output(snapshot, valid)
    with pytest.raises(ValueError):
        reflection.validate_output(snapshot, output(rows[1:2]))
    with pytest.raises(ValueError):
        reflection.validate_output(snapshot, {})


def test_section_hashes_and_cumulative_references():
    selected, prior = observation(), observation()
    prior['reference'] = reflection.reference(prior)
    snapshot = dict(observations=[selected], cumulative={'evidence': [prior]}, base_prompt={'confidence': 'Original'})
    proposal = dict(section='confidence', original_hash=reflection.digest('Original'), replacement='Cautious guidance',
        explanation='Diagnostic association only.', expected_effect='Better calibration', uncertainty='Small sample',
        evidence=[dict(prediction_id=prior['reference'], excerpt=prior['reasoning'])])
    value = dict(themes=[], findings=[], replacements=[proposal])
    assert reflection.validate_output(snapshot, value).replacements
    proposal['original_hash'] = '0' * 64
    with pytest.raises(ValueError):
        reflection.validate_output(snapshot, value)
    assert reflection.digest(selected) == reflection.digest(reflection.freeze(selected))


@pytest.fixture
def agent_run(api):
    client, engine, games = api
    seed_agent_strategy(engine)
    class FakePredictor:
        async def predict(self, value):
            return AgentDecision(selection_id=value.selections[0].selection_id,
                confidence=80, reasoning='Verified availability supports the saved spread.')
    payload = {**body(games[:2]), 'strategy_id': str(AGENT_STRATEGY_ID)}
    response = post(client, payload)
    assert response.status_code == 201, response.text
    run_id = response.json()['run']['id']
    asyncio.run(process_run(engine, claim_run(engine), lambda *_: FakePredictor()))
    with Session(engine) as session, session.begin():
        for game in session.scalars(select(Game).where(Game.id.in_([g.id for g in games[:2]]))):
            game.status, game.home_score, game.away_score = 'completed', 31, 0
    assert client.post(f'/api/runs/{run_id}/settle').status_code == 200
    return client, engine, run_id


def start(client, run_id, key=None, **extra):
    return client.post(f'/api/strategies/{AGENT_STRATEGY_ID}/reflections',
        json=dict(source_run_id=run_id, **extra), headers={'Idempotency-Key': str(key or uuid4())})


def saved(engine, job_id):
    with Session(engine) as session:
        return reflection.view(session, session.get(Reflection, UUID(job_id)))


class LocalDouble:
    def __init__(self, malformed=False):
        self.calls = 0
        self.malformed = malformed

    async def chat(self, **kwargs):
        import json
        assert 'tools' not in kwargs
        self.calls += 1
        snapshot = json.loads(kwargs['messages'][1]['content'])['snapshot']
        content = '{}' if self.malformed else json.dumps(output(snapshot['observations']))
        return SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=None))


def execute(engine, model=None):
    claim = reflection.claim_next(engine)
    with Session(engine) as session:
        configured = session.get(Reflection, claim.id).snapshot['reflection_model']
    client = model or LocalDouble()
    asyncio.run(reflection.process_claim(engine, claim, client, configured))
    return claim, client


def test_api_frozen_replay_theme_dedup_and_corrections(agent_run, monkeypatch):
    client, engine, run_id = agent_run
    # Any accidental research call is a hard test failure.
    async def forbidden(*args, **kwargs):
        pytest.fail('Reflection must never search')
    monkeypatch.setattr('app.agent_services.BraveSearch.web_search', forbidden)
    key = uuid4()
    response = start(client, run_id, key)
    assert response.status_code == 202, response.text
    first = response.json()
    assert first['snapshot']['selected_count'] == 2 and first['snapshot']['warning']
    assert start(client, run_id, key).json() == first
    assert start(client, run_id, key, review_base_version_id=str(uuid4())).status_code == 409
    _, model = execute(engine)
    assert model.calls == 1
    done = client.get('/api/reflections/' + first['id']).json()
    assert done['status'] == 'completed' and not done['stale']
    assert done['result']['selected_count'] == 2
    assert done['result']['cumulative_count'] == 0
    second = start(client, run_id).json()
    assert second['snapshot']['cumulative']['count'] == 2
    execute(engine)
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(ReflectionEvidence)) == 2
        assert session.scalar(select(func.count()).select_from(ReflectionTheme)) == 1
        theme = session.scalar(select(ReflectionTheme))
        assert 'availability' in theme.aliases
        evidence = list(session.scalars(select(ReflectionEvidence)))
        for item in evidence:
            data = item.evidence
            assert data['raw'] == (1 if data['outcome'] == 'won' else -1)
            assert data['weighted'] == data['raw'] * .8
    # Result revisions invalidate proposals and remove earlier evidence from summaries.
    with Session(engine) as session, session.begin():
        game = session.scalar(select(Game).where(Game.status == 'completed'))
        game.home_score, game.away_score = 0, 31
    assert client.post(f'/api/runs/{run_id}/settle').status_code == 200
    assert client.get('/api/reflections/' + first['id']).json()['stale']
    revised = start(client, run_id).json()
    assert revised['snapshot']['cumulative']['count'] == 1
    execute(engine)
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(ReflectionEvidence)) == 3
    # Another owner's job cannot be inspected through shared strategy identity.
    other = uuid4()
    with Session(engine) as session, session.begin():
        session.add(User(id=other, name='Other', email='other@example.test'))
    monkeypatch.setattr('app.routes.local_user', lambda _: other)
    assert client.get('/api/reflections/' + first['id']).status_code == 404
    assert client.get(f'/api/strategies/{AGENT_STRATEGY_ID}/reflections').json() == []
    assert start(client, run_id).status_code == 404


def test_worker_recovery_fencing_and_bounded_malformed_retry(agent_run):
    client, engine, run_id = agent_run
    job = start(client, run_id).json()
    old = reflection.claim_next(engine)
    reflection.heartbeat(engine, old)
    with engine.begin() as connection:
        connection.execute(text("UPDATE reflections SET lease_expires_at=clock_timestamp()-interval '1 second' WHERE id=:id"), {'id': old.id})
    fresh = reflection.claim_next(engine)
    assert fresh.generation > old.generation
    with pytest.raises(LostClaim):
        reflection.finish(engine, old, {})
    model = LocalDouble(malformed=True)
    with Session(engine) as session:
        configured = session.get(Reflection, fresh.id).snapshot['reflection_model']
    asyncio.run(reflection.process_claim(engine, fresh, model, configured))
    assert saved(engine, job['id'])['status'] == 'failed'
    assert reflection.claim_next(engine) is None


def test_zero_samples_skips_model_and_retains_unknown_history_base(agent_run):
    client, engine, run_id = agent_run
    with Session(engine) as session, session.begin():
        run = session.get(Run, UUID(run_id))
        base = run.strategy_version_id
        run.strategy_version_id = None
        for game in session.scalars(select(Game).where(Game.status == 'completed')):
            game.status, game.home_score, game.away_score = 'canceled', None, None
    assert client.post(f'/api/runs/{run_id}/settle').status_code == 200
    assert start(client, run_id).status_code == 422
    job = start(client, run_id, review_base_version_id=str(base)).json()
    assert job['snapshot']['historical_provenance'] == 'unknown'
    assert job['snapshot']['selected_count'] == 0
    _, model = execute(engine)
    assert model.calls == 0
    result = saved(engine, job['id'])
    assert result['status'] == 'completed' and result['result']['insufficient_evidence']


@pytest.mark.parametrize('count', [0, 29, 30])
def test_sample_boundary_is_not_an_approval_gate(count):
    rows = [observation() for _ in range(count)]
    assert len(reflection.eligible(rows)) == count
    value = output(rows) if count else dict(themes=[], findings=[], replacements=[])
    snapshot = dict(observations=rows, cumulative={'evidence': []}, base_prompt={})
    assert reflection.validate_output(snapshot, value)
    summary = reflection.sample_summary(rows)
    assert summary['selected_count'] == count
    assert bool(summary['warning']) == (count < 30)


def test_aliases_across_runs_keep_one_strategy_theme(agent_run):
    client, engine, run_id = agent_run
    start(client, run_id)
    execute(engine)
    from app.models import RunGame
    with Session(engine) as session, session.begin():
        games = list(session.scalars(select(Game).join(RunGame).where(RunGame.run_id == UUID(run_id))))
        for game in games:
            game.status, game.home_score, game.away_score = 'scheduled', None, None
        payload = {**body(games), 'strategy_id': str(AGENT_STRATEGY_ID)}
    second = post(client, payload).json()['run']['id']
    class Predictor:
        async def predict(self, value):
            return AgentDecision(selection_id=value.selections[0].selection_id, confidence=60,
                                 reasoning='Availability and saved spread support the choice.')
    asyncio.run(process_run(engine, claim_run(engine), lambda *_: Predictor()))
    with Session(engine) as session, session.begin():
        for game in session.scalars(select(Game).where(Game.id.in_([UUID(g) for g in payload['game_ids']]))):
            game.status, game.home_score, game.away_score = 'completed', 31, 0
    client.post(f'/api/runs/{second}/settle')
    requested = start(client, second).json()
    claim = reflection.claim_next(engine)
    value = output(requested['snapshot']['observations'])
    value['themes'][0]['name'] = 'Availability'
    value['themes'][0]['aliases'] = [' VERIFIED   AVAILABILITY ']
    reflection.finish(engine, claim, value)
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(ReflectionTheme)) == 1
        assert session.scalar(select(func.count()).select_from(ReflectionEvidence)) == 4


@pytest.mark.parametrize('outcome,confidence,raw,weighted', [
    ('won', 80, 1, .8), ('lost', 80, -1, -.8), ('pushed', 80, None, None),
    ('won', None, 1, None), ('lost', 0, -1, 0)])
def test_push_and_abstention_scoring_without_missing_confidence_coercion(outcome, confidence, raw, weighted):
    row = observation()
    row.update(outcome=outcome, confidence=confidence, disposition='abstained')
    assert reflection.eligible([row]) == [row]
    assert reflection.signed_scores(row) == dict(raw=raw, weighted=weighted)


@pytest.mark.parametrize('count', [0, 29, 30])
def test_worker_uses_separate_settings_and_never_searches(monkeypatch, count):
    from contextlib import nullcontext
    rows = [observation() for _ in range(count)]
    snapshot = dict(observations=rows, cumulative={'evidence': []},
        base_prompt={key: 'Original guidance' for key in reflection.PROMPT_SECTION_ORDER},
        reflection_model='reflection-local', reflection_temperature=.7,
        reflection_prompt='Cautious review', **reflection.sample_summary(rows))
    job = SimpleNamespace(snapshot=snapshot)
    session = SimpleNamespace(begin=lambda: nullcontext())
    monkeypatch.setattr(reflection, 'Session', lambda _: nullcontext(session))
    monkeypatch.setattr(reflection, 'owned', lambda *_: (job, None))
    results = []
    def finish(engine, claim, value=None, **kw):
        assert not kw.get('failed')
        results.append(reflection.validate_output(snapshot, value))
    monkeypatch.setattr(reflection, 'finish', finish)
    # The real finally path releases the lease; only database boundaries are doubled.
    class Client(LocalDouble):
        async def chat(self, **kwargs):
            assert kwargs['model'] == 'reflection-local'
            assert kwargs['options']['temperature'] == .7
            return await super().chat(**kwargs)
    model = Client()
    asyncio.run(reflection.process_claim(None, None, model, 'reflection-local'))
    assert len(results) == 1 and model.calls == (count > 0)
