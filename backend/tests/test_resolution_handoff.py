"""Real HTTP handoff using the same disposable server as FE-04 (no providers)."""
import importlib.util
import json
import os
from pathlib import Path
import socket
import signal
import subprocess
import sys
import time
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session
from uuid import UUID

from app.models import Bet, Game
from app.settings import Settings

HELPER = Path(__file__).resolve().parents[2] / 'frontend/tests/support/live_backend.py'
spec = importlib.util.spec_from_file_location('live_backend', HELPER)
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)


@pytest.mark.parametrize('database', ['autopredict', 'autopredict_browser_' + 'g' * 32,
                                      'autopredict_browser_' + 'a' * 31])
def test_mutation_guard_before_connection(tmp_path, monkeypatch, database):
    metadata = tmp_path / 'metadata.json'
    metadata.write_text(json.dumps({'database': database}))
    def forbidden(*args, **kwargs):
        pytest.fail('Unsafe database must be rejected before connecting')
    monkeypatch.setattr(fixture, 'create_database_engine', forbidden)
    with pytest.raises(ValueError):
        fixture.mutate(metadata, str(uuid4()))
    with pytest.raises(ValueError):
        fixture.finalize(metadata, str(uuid4()), {})


@pytest.mark.parametrize('kind,worker', [('random', False), ('random', True), ('agent', True)])
def test_http_resolution_handoff(tmp_path, kind, worker):
    if os.environ.get('RUN_POSTGRES_TESTS') != '1':
        pytest.skip('Set RUN_POSTGRES_TESTS=1 for disposable PostgreSQL tests')
    metadata = tmp_path / 'backend.json'
    results_file = tmp_path / 'results.json'
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    env = {**os.environ, 'CFBD_API_KEY': '', 'ODDS_API_KEY': '',
           'PYTHONDONTWRITEBYTECODE': '1'}
    base = [sys.executable, str(HELPER), '--metadata', str(metadata)]
    database = None
    worker_pids = set()
    with (tmp_path / 'server.log').open('w+') as log:
        process = subprocess.Popen(base + ['--port', str(port), '--origin', 'http://127.0.0.1:5187']
                                   + (['--agent-worker'] if worker else []),
                                   env=env, stdout=log, stderr=log)
        try:
            with httpx.Client(base_url=f'http://127.0.0.1:{port}', timeout=5) as client:
                deadline = time.monotonic() + 45
                while True:
                    if process.poll() is not None:
                        log.seek(0)
                        pytest.fail(log.read())
                    try:
                        if metadata.exists() and client.get('/api/ready').status_code == 200:
                            break
                    except httpx.TransportError:
                        pass
                    assert time.monotonic() < deadline, 'Fixture readiness timed out'
                    time.sleep(.1)
                database = json.loads(metadata.read_text())['database']
                if worker:
                    worker_pids.add(json.loads(metadata.read_text())['worker_pid'])
                games = client.get('/api/games?window=current').json()
                assert len(games) == 5
                strategy = next(s for s in client.get('/api/strategies').json() if s['type'] == kind)
                payload = dict(strategy_id=strategy['id'], game_ids=[g['id'] for g in games],
                               starting_bankroll='100.00', stake_per_bet='10.00')
                headers = {'Idempotency-Key': str(uuid4())}
                response = client.post('/api/runs', json=payload, headers=headers)
                assert response.status_code == 201, response.text
                saved = response.json()
                assert saved['run']['execution_status'] == 'queued' and saved['bets'] == []
                if not worker:
                    assert client.post('/api/runs/'+saved['run']['id']+'/settle').status_code == 409
                    engine = fixture.guarded_engine(metadata)
                    try:
                        from test_runs import drain
                        drain(engine)
                    finally:
                        engine.dispose()
                else:
                    if kind == 'agent':
                        # Terminate during a committed attempt, then let the fixture
                        # restart the production worker against the same database.
                        deadline = time.monotonic() + 20
                        while True:
                            progress = client.get('/api/runs/'+saved['run']['id']+'/execution').json()
                            if any(g['state'] == 'analysing' for g in progress['games']):
                                break
                            assert time.monotonic() < deadline
                            time.sleep(.05)
                        assert client.post('/api/runs/'+saved['run']['id']+'/settle').status_code == 409
                        old_pid = json.loads(metadata.read_text())['worker_pid']
                        os.kill(old_pid, signal.SIGTERM)
                        while json.loads(metadata.read_text())['worker_pid'] == old_pid:
                            assert time.monotonic() < deadline
                            time.sleep(.1)
                        worker_pids.add(json.loads(metadata.read_text())['worker_pid'])
                    deadline = time.monotonic() + 30
                    while True:
                        progress = client.get('/api/runs/'+saved['run']['id']+'/execution').json()
                        assert progress['completed_games'] <= progress['total_games']
                        assert all(g['attempts'] <= 2 for g in progress['games'])
                        if progress['status'] in ('completed', 'failed'):
                            assert progress['status'] == 'completed', progress
                            break
                        assert time.monotonic() < deadline
                        time.sleep(.1)
                saved = client.post('/api/runs', json=payload, headers=headers).json()
                assert saved['run']['execution_status'] == 'completed'
                bets = saved['bets']
                assert len(bets) == 4
                assert len({b['game_id'] for b in bets}) == 4
                assert all(bool(b['reasoning']) == (kind == 'agent') for b in bets)
                assert all(b['line'] == '0.00' and b['price'] == '1.9500' for b in bets)
                path = '/api/runs/' + saved['run']['id']
                assert client.post(path + '/settle').json()['settled_bet_ids'] == []

                # A known Run alone must not authorize mutation of an unrelated Game.
                engine = fixture.guarded_engine(metadata)
                try:
                    with pytest.raises(ValueError):
                        fixture.finalize(metadata, str(uuid4()), {
                            bets[0]['game_id']: dict(status='canceled', home_score=None, away_score=None)})
                    with pytest.raises(ValueError):
                        fixture.finalize(metadata, saved['run']['id'], {
                            bets[0]['game_id']: dict(status='canceled', home_score=None, away_score=None),
                            str(uuid4()): dict(status='completed', home_score=1, away_score=0)})
                    with Session(engine) as session:
                        assert session.get(Game, UUID(bets[0]['game_id'])).status == 'scheduled'
                finally:
                    engine.dispose()

                def finalize(results):
                    results_file.write_text(json.dumps(results))
                    command = subprocess.run(base + ['--finalize-run', saved['run']['id'],
                                                     '--results', str(results_file)],
                                             env=env, capture_output=True, text=True, timeout=15)
                    assert command.returncode == 0, command.stderr

                results = {}
                for index, bet in enumerate(bets[:3]):
                    home = bet['side'] in ('home', bet['home_team'])
                    # Independent zero-line oracle: chosen team wins, loses, ties.
                    scores = ((21, 14) if home else (14, 21)) if index == 0 else (
                        ((14, 21) if home else (21, 14)) if index == 1 else (7, 7))
                    results[bet['game_id']] = dict(status='completed', home_score=scores[0], away_score=scores[1])
                finalize(results)
                # Existing quote/participant mutation interface must preserve snapshots.
                mutation = subprocess.run(base + ['--mutate-run', saved['run']['id']],
                                          env=env, capture_output=True, text=True, timeout=15)
                assert mutation.returncode == 0, mutation.stderr
                assert client.get(path + '/bets').json() == bets
                partial = client.post(path + '/settle').json()
                assert [b['result'] for b in partial['bets']] == ['won', 'lost', 'pushed', None]
                assert [b['profit'] for b in partial['bets']] == ['9.50', '-10.00', '0.00', None]
                for field, expected in dict(total_profit='-0.50', committed_stake='10.00',
                                            available_bankroll='89.50', current_bankroll='99.50',
                                            roi='-0.0050').items():
                    assert partial['run'][field] == expected
                assert partial['run']['final_bankroll'] is partial['run']['end_time'] is None
                # Treat the first POST response as lost; retry cannot duplicate profit.
                assert client.post(path + '/settle').json() == {**partial, 'settled_bet_ids': []}
                assert client.get(path).json() == partial['run']
                pending = bets[3]['game_id']
                finalize({pending: dict(status='completed', home_score=None, away_score=None)})
                assert client.post(path + '/settle').json()['pending_games'] == [
                    {'game_id': pending, 'reason': 'final_scores_missing'}]
                finalize({pending: dict(status='canceled', home_score=None, away_score=None)})
                complete = client.post(path + '/settle').json()
                assert complete['run']['status'] == 'completed'
                assert complete['run']['final_bankroll'] == complete['run']['available_bankroll'] == '99.50'
                assert complete['run']['committed_stake'] == '0.00'
                assert complete['bets'][3]['result'] == 'void'
                assert client.post(path + '/settle').json() == {**complete, 'settled_bet_ids': []}
                assert client.get(path).json() == complete['run']
                assert client.get(path + '/bets').json() == complete['bets']
                replay = client.post('/api/runs', json=payload, headers=headers).json()
                assert replay['run'] == complete['run'] and replay['bets'] == complete['bets']
                dashboard = client.get('/api/dashboard').json()
                assert dashboard['realized_profit'] == '-0.50'
                assert dashboard['current_bankroll_total'] == '99.50'
                assert dashboard['roi'] == '-0.0050'
                assert [dashboard[k] for k in ('win_count', 'loss_count', 'push_count', 'void_count')] == [1, 1, 1, 1]
                if kind == 'agent':
                    reflection_path = '/api/strategies/' + strategy['id'] + '/reflections'
                    reflection_headers = {'Idempotency-Key': str(uuid4())}
                    reflection_input = {'source_run_id': saved['run']['id']}
                    requested = client.post(reflection_path, json=reflection_input, headers=reflection_headers)
                    assert requested.status_code == 202, requested.text
                    reflection_id = requested.json()['id']
                    deadline = time.monotonic() + 20
                    while True:
                        reflected = client.get('/api/reflections/' + reflection_id).json()
                        if reflected['status'] in ('completed', 'failed'):
                            break
                        assert time.monotonic() < deadline
                        time.sleep(.1)
                    assert reflected['status'] == 'completed', reflected
                    assert reflected['snapshot']['selected_count'] == 3  # void excluded, push retained
                    assert reflected['result']['insufficient_evidence']
                    eligible_games = {row['run_game_id'] for row in reflected['snapshot']['observations']}
                    assert {trace['run_game_id'] for trace in reflected['snapshot']['searches']} == eligible_games
                    assert len(reflected['result']['themes']) == 1
                    assert not reflected['stale']
                    assert client.post(reflection_path, json=reflection_input,
                        headers=reflection_headers).json()['id'] == reflection_id
                    assert client.get(reflection_path).json()[0]['id'] == reflection_id
                    proposal = reflected['result']['replacements'][0]
                    approval = dict(description='Reviewed fixture uncertainty guidance',
                        expected_latest_id=reflected['base_version_id'],
                        selected_replacements=[dict(section=proposal['section'], original_hash=proposal['original_hash'])])
                    approval_path = '/api/reflections/' + reflection_id + '/approve'
                    approved = client.post(approval_path, json=approval)
                    assert approved.status_code == 200, approved.text
                    assert client.post(approval_path, json=approval).json() == approved.json()
                    successor_id = approved.json()['approval_version_id']
                    versions = client.get('/api/strategies/' + strategy['id'] + '/versions').json()
                    successor = next(v for v in versions if v['id'] == successor_id)
                    assert successor['parent_version_id'] == reflected['base_version_id']
                    original_config = reflected['snapshot']['base_config']
                    expected_config = json.loads(json.dumps(original_config))
                    expected_config['system_prompt'][proposal['section']] = proposal['replacement']
                    assert successor['config'] == expected_config
                    assert client.get(path).json()['strategy_version_id'] == reflected['base_version_id']
                engine = fixture.guarded_engine(metadata)
                try:
                    with Session(engine) as session:
                        for index, original in enumerate(bets):
                            persisted = session.get(Bet, UUID(original['id']))
                            assert persisted.side == original['side']
                            assert str(persisted.line) == original['line']
                            assert str(persisted.price) == original['price']
                            assert str(persisted.profit) == ['9.50', '-10.00', '0.00', '0.00'][index]
                            assert persisted.settled_at is not None
                            assert persisted.settlement_game_status == ('canceled' if index == 3 else 'completed')
                finally:
                    engine.dispose()
        finally:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
                pytest.fail('Fixture did not cleanly terminate')
        assert not metadata.exists()
        for pid in worker_pids:
            with pytest.raises(ProcessLookupError):
                os.kill(pid, 0)
        admin = create_engine(Settings(_env_file=None).database_url.set(database='postgres'))
        try:
            with admin.connect() as connection:
                assert connection.scalar(text('SELECT count(*) FROM pg_database WHERE datname=:name'),
                                         {'name': database}) == 0
        finally:
            admin.dispose()
