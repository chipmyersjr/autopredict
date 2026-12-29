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


class ReviewDouble:
    async def chat(self, **kwargs):
        import json
        snapshot = json.loads(kwargs['messages'][1]['content'])['snapshot']
        value = output(snapshot['observations'])
        refs = value['themes'][0]['evidence']
        value['findings'] = [dict(group=group, explanation='Conflicting evidence; no change needed.', evidence=refs)
            for group in ('research_efficiency', 'evidence_interpretation', 'confidence_calibration', 'reasoning_themes')]
        value['replacements'] = [dict(section=section, original_hash=reflection.digest(snapshot['base_prompt'][section]),
            replacement=snapshot['base_prompt'][section] + ' Acknowledge evidence gaps.',
            explanation='Cautious diagnostic association.', expected_effect='Better uncertainty reporting.',
            uncertainty='Sparse evidence.', evidence=refs) for section in ('confidence', 'research')]
        return SimpleNamespace(message=SimpleNamespace(content=json.dumps(value), tool_calls=None))


def candidate(client, engine, run_id):
    job = start(client, run_id).json()
    execute(engine, ReviewDouble())
    job = client.get('/api/reflections/' + job['id']).json()
    proposal = job['result']['replacements'][0]
    payload = dict(description='Reviewed calibration guidance', expected_latest_id=job['base_version_id'],
        selected_replacements=[dict(section=proposal['section'], original_hash=proposal['original_hash'])])
    return job, payload


def test_partial_edited_approval_replay_and_immutable_audit(agent_run):
    from app.models import StrategyVersion, ReflectionReview
    from sqlalchemy.exc import DBAPIError
    client, engine, run_id = agent_run
    job, payload = candidate(client, engine, run_id)
    payload['selected_replacements'][0]['replacement'] = 'Account explicitly for conflicting evidence.'
    url = '/api/reflections/' + job['id'] + '/approve'
    result = client.post(url, json=payload)
    assert result.status_code == 200, result.text
    assert client.post(url, json=payload).json() == result.json()
    assert client.post(url, json={**payload, 'description': 'Different'}).status_code == 409
    assert client.post(url.replace('/approve', '/reject'), json={'reason': 'Discard'}).status_code == 409
    with Session(engine) as session:
        version = session.get(StrategyVersion, UUID(result.json()['approval_version_id']))
        base = session.get(StrategyVersion, UUID(job['base_version_id']))
        expected = reflection.freeze(base.config)
        expected['system_prompt']['confidence'] = payload['selected_replacements'][0]['replacement']
        assert version.config == expected  # All prediction settings and unselected sections unchanged.
        assert version.parent_version_id == base.id and version.reflection_id == UUID(job['id'])
        assert session.get(Run, UUID(run_id)).strategy_version_id == base.id
        assert session.scalar(select(func.count()).select_from(ReflectionReview)) == 1
        assert session.get(Reflection, UUID(job['id'])).result == job['result']
        decision = session.scalar(select(ReflectionReview))
        decision.action = 'rejected'
        with pytest.raises(DBAPIError):
            session.commit()


def test_approval_rejects_noop_bad_hash_and_malformed(agent_run):
    client, engine, run_id = agent_run
    job, payload = candidate(client, engine, run_id)
    url = '/api/reflections/' + job['id'] + '/approve'
    selected = payload['selected_replacements'][0]
    selected['replacement'] = job['snapshot']['base_prompt']['confidence']
    assert client.post(url, json=payload).status_code == 422
    selected['replacement'] = 'New guidance'
    selected['original_hash'] = '0' * 64
    assert client.post(url, json=payload).status_code == 409
    selected['original_hash'] = reflection.digest(job['snapshot']['base_prompt']['confidence'])
    assert client.post(url, json={**payload, 'description': ' '}).status_code == 422
    assert client.post(url, json={**payload, 'selected_replacements': []}).status_code == 422
    assert client.post(url, json={**payload, 'temperature': .5}).status_code == 422
    assert client.post(url, json={**payload, 'selected_replacements': [selected, selected]}).status_code == 422
    selected['section'] = 'role'
    assert client.post(url, json=payload).status_code == 422
    assert client.get('/api/reflections/' + job['id']).json()['approval_version_id'] is None


@pytest.mark.parametrize('change', ['settlement', 'latest', 'snapshot_hash'])
def test_stale_review_requires_fresh_candidate(agent_run, change):
    client, engine, run_id = agent_run
    job, payload = candidate(client, engine, run_id)
    if change == 'settlement':
        with Session(engine) as session, session.begin():
            game = session.scalar(select(Game).where(Game.status == 'completed'))
            game.home_score, game.away_score = 0, 31
        assert client.post(f'/api/runs/{run_id}/settle').status_code == 200
    elif change == 'latest':
        response = client.post(f'/api/strategies/{AGENT_STRATEGY_ID}/versions', json=dict(
            description='New base', config=job['snapshot']['base_config'],
            expected_latest_id=job['base_version_id']))
        assert response.status_code == 201, response.text
    else:
        # Corrupted in-memory review inputs must fail without weakening database immutability.
        with Session(engine) as session:
            original = session.get(Reflection, UUID(job['id']))
            original.snapshot['base_prompt']['confidence'] = 'Corrupt base'
            with pytest.raises(Exception) as caught:
                reflection.review(session, original.id, original.user_id, reflection.ReflectionApprove(**payload))
            assert caught.value.status_code == 409
        return
    response = client.post('/api/reflections/' + job['id'] + '/approve', json=payload)
    assert response.status_code == 409, response.text
    if change == 'latest':
        # Explicitly regenerate against the latest base, preserving the source pin.
        latest_id = client.get(f'/api/strategies/{AGENT_STRATEGY_ID}/versions').json()[0]['id']
        fresh = start(client, run_id, review_base_version_id=latest_id)
        assert fresh.status_code == 202, fresh.text
        execute(engine, ReviewDouble())
        regenerated = client.get('/api/reflections/' + fresh.json()['id']).json()
        assert regenerated['snapshot']['source_version_id'] == job['base_version_id']
        selected = regenerated['result']['replacements'][0]
        approved = client.post('/api/reflections/' + regenerated['id'] + '/approve', json=dict(
            description='Fresh review against latest base', expected_latest_id=latest_id,
            selected_replacements=[dict(section=selected['section'], original_hash=selected['original_hash'])]))
        assert approved.status_code == 200, approved.text


def test_rejection_retains_candidate_and_ownership(agent_run, monkeypatch):
    client, engine, run_id = agent_run
    job, payload = candidate(client, engine, run_id)
    url = '/api/reflections/' + job['id']
    other = uuid4()
    monkeypatch.setattr('app.routes.local_user', lambda _: other)
    assert client.post(url + '/approve', json=payload).status_code == 404
    assert client.post(url + '/reject', json={'reason': 'Declined'}).status_code == 404
    monkeypatch.undo()
    response = client.post(url + '/reject', json={'reason': 'Insufficient support'})
    assert response.status_code == 200, response.text
    assert client.post(url + '/reject', json={'reason': 'Insufficient support'}).json() == response.json()
    assert response.json()['result'] == job['result']
    assert response.json()['review']['action'] == 'rejected'
    assert client.post(url + '/approve', json=payload).status_code == 409


def test_concurrent_approvals_publish_once(agent_run):
    from concurrent.futures import ThreadPoolExecutor
    from app.models import StrategyVersion, ReflectionReview
    client, engine, run_id = agent_run
    job, payload = candidate(client, engine, run_id)
    with Session(engine) as session:
        owner = session.get(Reflection, UUID(job['id'])).user_id
    def approve(_):
        with Session(engine) as session:
            return reflection.review(session, UUID(job['id']), owner, reflection.ReflectionApprove(**payload))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(approve, range(2)))
    assert results[0]['approval_version_id'] == results[1]['approval_version_id']
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(StrategyVersion).where(
            StrategyVersion.reflection_id == UUID(job['id']))) == 1
        assert session.scalar(select(func.count()).select_from(ReflectionReview)) == 1


def test_competing_candidates_cannot_both_publish(agent_run):
    from concurrent.futures import ThreadPoolExecutor
    from fastapi import HTTPException
    from app.models import StrategyVersion
    client, engine, run_id = agent_run
    candidates = [candidate(client, engine, run_id) for _ in range(2)]
    with Session(engine) as session:
        owner = session.get(Reflection, UUID(candidates[0][0]['id'])).user_id
    def approve(item):
        job, payload = item
        with Session(engine) as session:
            try:
                reflection.review(session, UUID(job['id']), owner, reflection.ReflectionApprove(**payload))
                return 200
            except HTTPException as error:
                return error.status_code
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(approve, candidates)) == [200, 409]
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(StrategyVersion).where(
            StrategyVersion.reflection_id.in_([UUID(job['id']) for job, _ in candidates]))) == 1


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


@pytest.mark.parametrize("invalid", ["json", "citation"])
def test_worker_corrects_invalid_response_with_frozen_evidence(agent_run, invalid):
    client, engine, run_id = agent_run
    job = start(client, run_id).json()
    class CorrectingClient(LocalDouble):
        async def chat(self, **kwargs):
            if not self.calls:
                self.calls += 1
                if invalid == "json":
                    content = "{"
                else:
                    import json
                    snapshot = json.loads(kwargs['messages'][1]['content'])['snapshot']
                    value = output(snapshot['observations'])
                    value['themes'][0]['evidence'][0]['excerpt'] = 'Fabricated excerpt'
                    content = json.dumps(value)
                return SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=None))
            assert len(kwargs['messages']) == 4
            assert 'verbatim substring' in kwargs['messages'][-1]['content']
            return await super().chat(**kwargs)
    model = CorrectingClient()
    execute(engine, model)
    assert model.calls == 2
    assert saved(engine, job['id'])['status'] == 'completed'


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


def test_worker_recovery_fencing_and_bounded_malformed_retry(agent_run, caplog, monkeypatch):
    import io
    import json
    from app import monitor
    output = io.StringIO()
    monkeypatch.setattr(monitor.logger.handlers[0], 'stream', output)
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
    assert f"job={fresh.id}" in caplog.text
    assert "exception=ValidationError" in caplog.text
    assert "frames=" in caplog.text
    assert reflection.claim_next(engine) is None
    events = [json.loads(line.removeprefix('MONITOR ')) for line in output.getvalue().splitlines()]
    assert [e['event'] for e in events] == ['llm_call', 'llm_result', 'agent_correction', 'llm_call', 'llm_result']
    assert all(e['attributes']['workflow'] == 'reflection' for e in events)
    assert events[0]['attributes']['operation_id'] == events[1]['attributes']['operation_id']
    assert events[3]['attributes']['operation_id'] == events[4]['attributes']['operation_id']
    assert events[0]['attributes']['operation_id'] != events[3]['attributes']['operation_id']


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
    job = SimpleNamespace(snapshot=snapshot, source_run_id=uuid4(), base_version_id=uuid4())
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
