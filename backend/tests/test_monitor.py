import asyncio
from datetime import date, datetime
import io
import json
import logging

import httpx
import pytest
from pydantic import SecretStr

from app import monitor
from app.agent_services import BraveSearch, ResearchFailure, StopRunResearch, local_model_client
from app.run_worker import reserve_monthly_search
from app.settings import Settings


@pytest.fixture
def output():
    stream = io.StringIO()
    handler = monitor.MonitorHandler(stream)
    handler.setFormatter(monitor.MonitorFormatter())
    previous = monitor.logger.handlers[:]
    monitor.logger.handlers = [handler]
    yield stream
    monitor.logger.handlers = previous


def records(output):
    def unique(pairs):
        assert len(dict(pairs)) == len(pairs)
        return dict(pairs)
    rows = []
    for line in output.getvalue().splitlines():
        assert line.startswith('MONITOR {')
        assert len(line[8:].encode()) <= 4096
        row = json.loads(line[8:], object_pairs_hook=unique)
        assert set(row) <= {'version', 'timestamp', 'app', 'level', 'event', 'detail', 'attributes'}
        assert row['version'] == 1 and row['app'] == 'autopredict'
        assert datetime.fromisoformat(row['timestamp'].replace('Z', '+00:00')).utcoffset().total_seconds() == 0
        assert row['timestamp'].endswith('Z')
        rows.append(row)
    return rows


def test_final_output_limits_redaction_and_no_propagation(output):
    root_output = io.StringIO()
    root_handler = logging.StreamHandler(root_output)
    logging.getLogger().addHandler(root_handler)
    try:
        monitor.emit('llm_call', 'token=private\n' + '😀'*3000, level=logging.WARNING,
                     **{f'field_{i}': '😀'*1000 for i in range(30)},
                     prompt='private prompt', unavailable=None, bad=float('nan'))
    finally:
        logging.getLogger().removeHandler(root_handler)
    row, = records(output)
    assert row['level'] == 'WARN' and 'private' not in output.getvalue()
    assert len(row['detail'].encode()) <= 2048
    assert len(row['attributes']) <= 16
    assert all(len(value.encode()) <= 512 for value in row['attributes'].values())
    assert not root_output.getvalue()


def test_unsupported_values_names_and_failure_isolation(output, monkeypatch):
    monitor.emit('invalid-event')
    assert not output.getvalue()
    monitor.emit('test_event', token='private', missing=None, array=[], nested={}, infinite=float('inf'))
    assert 'attributes' not in records(output)[0]
    def fail(*args, **kwargs):
        raise RuntimeError('private')
    monkeypatch.setattr(monitor.logger, 'log', fail)
    monitor.emit('test_event')
    class Client:
        async def chat(self, **kwargs):
            raise ValueError('original application error')
    with pytest.raises(ValueError, match='original application error'):
        asyncio.run(monitor.model_chat(Client(), workflow='prediction', model='fixture'))


@pytest.mark.parametrize('failed', [False, True])
def test_model_attempts_correlation(output, failed):
    class Client:
        async def chat(self, **kwargs):
            if failed:
                raise ValueError('raw prompt secret')
            return 'ok'
    async def run():
        for _ in range(2):
            try:
                with monitor.context(run_id='run', attempt=2):
                    await monitor.model_chat(Client(), workflow='reflection', model='fixture')
            except ValueError:
                pass
    asyncio.run(run())
    rows = records(output)
    assert [r['event'] for r in rows] == ['llm_call', 'llm_result']*2
    assert rows[0]['attributes']['operation_id'] != rows[2]['attributes']['operation_id']
    for start, end in zip(rows[::2], rows[1::2]):
        assert start['attributes']['operation_id'] == end['attributes']['operation_id']
        assert end['attributes']['status'] == ('failed' if failed else 'successful')
        assert end['attributes']['duration_ms'] >= 0
        assert end['attributes']['run_id'] == 'run'
    assert 'raw prompt secret' not in output.getvalue()


@pytest.mark.parametrize('status,body,outcome', [
    (200, {'web': {'results': []}}, 'empty'),
    (200, {'web': {'results': [{'title': 'private body', 'url': 'https://example.test', 'description': 'private body'}]}}, 'successful'),
    (500, {}, 'failed'),
])
def test_search_dispatch_and_blocking(output, status, body, outcome):
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(status, json=body))) as client:
            def blocked():
                reserve_monthly_search({'2026-12-30': 967}, date(2026, 12, 30))
            search = BraveSearch(client, SecretStr('private credential'), blocked)
            with pytest.raises(StopRunResearch, match='allowance is 967.*midnight Pacific time'):
                await search.web_search('query')
            assert not output.getvalue()
            with pytest.raises(ResearchFailure):
                await search.web_search('')
            search.reserve = lambda: None
            try:
                await search.web_search('private query')
            except ResearchFailure:
                pass
    asyncio.run(run())
    start, end = records(output)
    assert start['event'] == 'web_search' and end['event'] == 'web_search_result'
    assert start['attributes']['operation_id'] == end['attributes']['operation_id']
    assert end['attributes']['status'] == outcome
    assert end['attributes']['duration_ms'] >= 0
    assert 'private' not in output.getvalue()


@pytest.mark.parametrize('mode', ['success', 'http_failure', 'connection_failure', 'invalid_response', 'blocked'])
def test_native_sdk_dispatch_hooks(output, mode):
    dispatches = []
    def respond(request):
        dispatches.append(request)
        if mode == 'connection_failure':
            raise httpx.ConnectError('private credential', request=request)
        if mode == 'http_failure':
            return httpx.Response(500, json={'error': 'private response'})
        if mode == 'invalid_response':
            return httpx.Response(200, text='private invalid JSON')
        return httpx.Response(200, json={'message': {'role': 'assistant', 'content': 'private response'}, 'done': True})
    async def run():
        settings = Settings(_env_file=None, ollama_host='http://fixture:11434')
        async with local_model_client(settings, transport=httpx.MockTransport(respond)) as client:
            for _ in range(2):
                try:
                    await monitor.model_chat(client, workflow='prediction', model='fixture',
                        messages=[{'role': 'user', 'content': {'invalid': 'private prompt'}}] if mode == 'blocked'
                        else [{'role': 'user', 'content': 'private prompt'}])
                except Exception:
                    assert mode != 'success'
    asyncio.run(run())
    rows = records(output)
    if mode == 'blocked':
        assert not rows and not dispatches
        return
    assert len(dispatches) == 2
    assert [r['event'] for r in rows] == ['llm_call', 'llm_result']*2
    assert rows[0]['attributes']['operation_id'] != rows[2]['attributes']['operation_id']
    for start, end in zip(rows[::2], rows[1::2]):
        assert start['attributes']['operation_id'] == end['attributes']['operation_id']
        assert end['attributes']['status'] == ('successful' if mode == 'success' else 'failed')
    assert 'private' not in output.getvalue()


def test_prediction_actual_corrections_and_failed_tools(output):
    from test_predictors import Client, Search, agent, answer, exchange, game, tool
    from app.predictors import PredictionFailure
    value = game()
    client = Client(exchange(tool(arguments={'query': ''})), exchange(tool()), answer(value), answer(value))
    asyncio.run(agent(client).predict(value))
    rows = records(output)
    assert len([r for r in rows if r['event'] == 'agent_correction']) == 1
    assert len([r for r in rows if r['event'] == 'llm_call']) == len(client.calls)
    output.seek(0)
    output.truncate()
    client = Client(*[exchange(tool(arguments={'query': ''}))]*3)
    with pytest.raises(PredictionFailure):
        asyncio.run(agent(client).predict(value))
    assert len([r for r in records(output) if r['event'] == 'agent_correction']) == 2
    output.seek(0)
    output.truncate()
    with pytest.raises(PredictionFailure):
        asyncio.run(agent(Client(exchange(tool())), Search(ResearchFailure('private error'))).predict(value))
    failures = [r for r in records(output) if r['event'] == 'tool_failure']
    assert len(failures) == 1 and failures[0]['attributes']['reason'] == 'research_unavailable'
    assert 'private error' not in output.getvalue()


def test_handler_stream_failure_is_silent(output, capsys, monkeypatch):
    def fail(*args):
        raise OSError('private stream error')
    monkeypatch.setattr(output, 'write', fail)
    monitor.emit('test_event', 'safe')
    assert not capsys.readouterr().err


def test_duration_uses_monotonic_clock(output, monkeypatch):
    ticks = iter([10., 10.25])
    monkeypatch.setattr(monitor, 'monotonic', lambda: next(ticks))
    class Client:
        async def chat(self, **kwargs):
            return 'ok'
    asyncio.run(monitor.model_chat(Client(), workflow='prediction', model='fixture'))
    assert records(output)[1]['attributes']['duration_ms'] == 250


@pytest.mark.parametrize('job, status', [
    ('historical_sync', 'quota_paused'), ('elo_training', 'completed'), ('xgboost_training', 'completed'),
])
def test_job_results_pair_by_job_and_attempt(output, monkeypatch, job, status):
    ticks = iter([10, 20, 20.25])
    monkeypatch.setattr(monitor, 'monotonic', lambda: next(ticks))
    attributes = {'job_id': '00000000-0000-0000-0000-000000000001', 'league': 'ncaab'}
    monitor.Operation(f'{job}_started', start_status='running', **attributes)
    resumed = monitor.Operation(f'{job}_started', start_status='running', **attributes)
    result_attributes = {'eligible_games': 10, 'missing_feature_values': 20} if job == 'xgboost_training' else {}
    resumed.finish(status, **result_attributes)
    resumed.finish(status)
    interrupted, start, result = records(output)
    assert [row['event'] for row in (interrupted, start, result)] == [f'{job}_started'] * 2 + [f'{job}_result']
    assert interrupted['attributes']['operation_id'] != start['attributes']['operation_id']
    assert start['attributes'] == dict(attributes, status='running', operation_id=resumed.attributes['operation_id'])
    assert result['attributes'] == dict(start['attributes'], status=status, duration_ms=250, **result_attributes)


@pytest.mark.parametrize('level,name', [(logging.DEBUG, 'DEBUG'), (logging.INFO, 'INFO'),
    (logging.WARNING, 'WARN'), (logging.ERROR, 'ERROR'), (logging.CRITICAL, 'ERROR')])
def test_levels_and_attribute_types(output, level, name):
    monitor.emit('test_event', level=level, **{'': 'bad', 'é'*33: 'bad', 'a'*65: 'bad',
        'é'*32: 'valid', 'boolean': True, 'integer': 3, 'number': 2.5, 'source': 'bad',
        'container_id': 'bad', 'huge': 10**5000, 'none': None})
    row, = records(output)
    assert row['level'] == name
    assert row['attributes'] == {'é'*32: 'valid', 'boolean': True, 'integer': 3, 'number': 2.5}


@pytest.mark.parametrize('event', ['', 'A', 'a__b', 'a_', 'é', 'a'*65])
def test_invalid_event_names_are_dropped(output, event):
    monitor.emit(event)
    assert not output.getvalue()


@pytest.mark.parametrize('failing_component', ['monotonic', 'uuid4'])
def test_clock_and_identifier_failure_cannot_affect_application(output, monkeypatch, failing_component):
    def fail():
        raise RuntimeError('private instrumentation failure')
    monkeypatch.setattr(monitor, failing_component, fail)
    class Client:
        async def chat(self, **kwargs):
            return 'application value'
    assert asyncio.run(monitor.model_chat(Client(), workflow='prediction', model='fixture')) == 'application value'
    assert not output.getvalue()


def test_cancelled_search_has_dispatch_without_outcome(output):
    async def respond(request):
        raise asyncio.CancelledError()
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            await BraveSearch(client, SecretStr('private'), lambda: None).web_search('query')
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(run())
    assert [r['event'] for r in records(output)] == ['web_search']


@pytest.mark.parametrize('detail', ['\x00'*2048, '\n'*2048, '\u2028\u2029\x85'*1000, '\x1b[31m'*1000])
def test_serialization_expansion_remains_bounded_and_one_line(output, detail):
    monitor.emit('test_event', detail, text=detail)
    row, = records(output)
    assert '\x1b' not in output.getvalue()
    assert len(row['detail'].encode()) <= 2048


def test_http_hooks_observe_retries_within_one_model_invocation(output):
    responses = iter([500, 200])
    class RetryingDouble:
        _autopredict_monitor_hooks = True
        async def chat(self, **kwargs):
            async with httpx.AsyncClient(
                transport=httpx.MockTransport(lambda _: httpx.Response(next(responses))),
                event_hooks={'request': [monitor.model_request_hook], 'response': [monitor.model_response_hook]},
            ) as client:
                for _ in range(2):
                    response = await client.post('http://fixture/api/chat')
                    if response.is_success:
                        return 'ok'
            raise AssertionError('Expected successful retry')
    assert asyncio.run(monitor.model_chat(RetryingDouble(), workflow='reflection', model='fixture')) == 'ok'
    first, failed, second, success = records(output)
    assert [r['event'] for r in (first, failed, second, success)] == ['llm_call', 'llm_result']*2
    assert failed['attributes']['status'] == 'failed' and success['attributes']['status'] == 'successful'
    assert first['attributes']['operation_id'] == failed['attributes']['operation_id']
    assert second['attributes']['operation_id'] == success['attributes']['operation_id']
    assert first['attributes']['operation_id'] != second['attributes']['operation_id']
