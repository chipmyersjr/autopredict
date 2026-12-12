"""Pooled probability oracles and owner-scoped saved-evidence API checks."""
from uuid import UUID, uuid4
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.evaluation import score, summarize, diagnostics
from app.models import Bet, Game, Run, StrategyVersion, User
from app.seed_strategy import RANDOM_STRATEGY_ID
from test_runs import api, body, finished_post, legacy_execution_fixture


def row(confidence=90, outcome='lost', contract='decisive-spread-v1', **kw):
    return dict(confidence=confidence, outcome=outcome, contract=contract,
                disposition='accepted', executed=True, eligible=True, state='bet_created', **kw)


def test_pool_individual_errors_and_keep_probability_contracts_separate():
    # Unequal run sizes: one error and nine perfect observations.
    rows = [row()] + [row(100, 'won') for _ in range(9)]
    result = score(rows)['probability_contracts']['decisive-spread-v1']
    assert result['brier']['numerator'] == pytest.approx(.81)
    assert result['brier']['denominator'] == 10
    assert result['brier']['value'] == pytest.approx(.081)
    mixed = score(rows + [row(90, 'pushed', 'legacy'), row(90, 'pushed'),
                         row(None, 'lost'), row(100, 'void'), row(100, 'unresolved')])
    assert mixed['probability_contracts']['legacy']['brier']['value'] == pytest.approx(.81)
    assert mixed['probability_contracts']['decisive-spread-v1']['scored_count'] == 10
    assert score([row(100, 'won')])['probability_contracts']['decisive-spread-v1']['brier']['value'] == 0


def test_bin_boundaries_and_empty_denominators():
    rows = [row(p, 'won') for p in (0, 9, 10, 19, 20, 89, 90, 99, 100)]
    bins = score(rows)['probability_contracts']['decisive-spread-v1']['calibration']
    assert len(bins) == 10
    assert [b['count'] for b in bins] == [2, 2, 1, 0, 0, 0, 0, 0, 1, 3]
    assert bins[3]['observed_rate'] is bins[3]['gap'] is None
    assert bins[9]['mean_confidence'] == pytest.approx((.90 + .99 + 1) / 3)
    assert not score([row()] * 30)['probability_contracts']['decisive-spread-v1']['calibration'][9]['sparse']
    empty = summarize([])
    assert empty['coverage']['value'] is empty['valid_yield']['value'] is None
    assert empty['all_forecasts']['win_percentage']['value'] is None


def test_abstentions_and_failures_have_distinct_populations():
    abstained = {**row(50, 'won'), 'executed': False, 'disposition': 'abstained', 'state': 'abstained'}
    failed = {**row(None, 'unresolved'), 'executed': False, 'disposition': None, 'state': 'skipped'}
    result = summarize([row(), abstained, failed])
    assert result['all_forecasts']['forecast_count'] == 2
    assert result['executed_only']['forecast_count'] == 1
    assert result['coverage']['value'] == .5
    assert result['valid_yield']['value'] == pytest.approx(2 / 3)
    assert result['failed_games'] == 1


def test_search_denominators_duplicates_failures_and_missing_history():
    run_id, game_id, failed_id, missing_id = (uuid4() for _ in range(4))
    rows = [row(run_id=run_id, run_game_id=game_id),
            row(run_id=run_id, run_game_id=missing_id),
            {**row(run_id=run_id, run_game_id=failed_id), 'disposition': None, 'state': 'skipped'}]
    traces = [SimpleNamespace(run_game_id=game_id, query='  TEAM   availability ', status='successful',
                              results=[{'url': 'https://example.test/a'}]),
              SimpleNamespace(run_game_id=game_id, query='team availability', status='empty', results=[]),
              SimpleNamespace(run_game_id=failed_id, query='team availability', status='failed', results=[]),
              SimpleNamespace(run_game_id=failed_id, query='stats', status='unknown', results=[])]
    session = MagicMock()
    session.scalars.side_effect = [SimpleNamespace(all=lambda: traces), SimpleNamespace(all=lambda: [
        SimpleNamespace(id=run_id, search_calls=4, strategy_version=SimpleNamespace(config={
            'max_searches_per_game': 3, 'max_searches_per_run': 5}))])]
    session.execute.return_value.all.return_value = [(run_id, 3, 'agent')]
    metrics = diagnostics(session, rows)
    assert metrics['trace_coverage']['value'] == .5
    assert metrics['calls_per_forecast']['value'] == 2
    assert metrics['failed_game_calls'] == 2
    assert metrics['duplicate_query_rate']['value'] == .25  # repeats across games are distinct
    assert metrics['empty_rate']['value'] == metrics['failed_rate']['value'] == .25
    assert metrics['unknown_calls'] == 1
    assert metrics['budget_utilization']['value'] == .8
    assert metrics['heuristic_evidence_overlap']['value'] == 0


def test_zero_budget_is_known_trace_coverage_without_calls():
    run_id, game_id = uuid4(), uuid4()
    session = MagicMock()
    session.scalars.side_effect = [SimpleNamespace(all=lambda: []), SimpleNamespace(all=lambda: [
        SimpleNamespace(id=run_id, search_calls=0, strategy_version=SimpleNamespace(config={
            'max_searches_per_game': 0}))])]
    session.execute.return_value.all.return_value = [(run_id, 1, 'agent')]
    metrics = diagnostics(session, [row(run_id=run_id, run_game_id=game_id)])
    assert metrics['trace_coverage']['value'] == 1
    assert metrics['calls_per_forecast']['value'] == 0
    assert metrics['budget_utilization']['value'] is None


def test_comparison_pairs_common_quotes_and_excludes_source_games(monkeypatch):
    import app.routes as routes
    strategy, baseline, candidate, source, common, reflected, unmatched = (uuid4() for _ in range(7))
    quote, reflected_quote = uuid4(), uuid4()
    def observation(game, observation_id, confidence=90, outcome='lost'):
        return row(confidence, outcome, game_id=game, observation_id=observation_id,
                   run_id=uuid4(), run_game_id=uuid4())
    baseline_rows = [observation(common, quote), observation(common, quote),
                     observation(reflected, reflected_quote), observation(unmatched, uuid4())]
    candidate_rows = [observation(common, quote, 100, 'won'), observation(reflected, reflected_quote),
                      observation(unmatched, uuid4())]  # same game, different quote is unmatched
    monkeypatch.setattr(routes, 'local_user', lambda session: uuid4())
    monkeypatch.setattr(routes, 'run_filters', lambda *args: [])
    monkeypatch.setattr(routes, 'read_run', lambda *args: SimpleNamespace(
        strategy_id=strategy, games=[SimpleNamespace(game_id=reflected)]))
    populations = iter([baseline_rows, candidate_rows])
    monkeypatch.setattr(routes, 'observations', lambda *args: next(populations))
    monkeypatch.setattr(routes, 'diagnostics', lambda session, rows: {'paired_forecasts': len(rows)})
    result = routes.version_comparison(strategy, baseline, candidate, MagicMock(), source)
    assert result['common_game_count'] == 1
    left, right = result['versions']
    assert left['source_excluded_count'] == right['source_excluded_count'] == 1
    assert left['unmatched_count'] == right['unmatched_count'] == 1
    assert left['repeated_observation_count'] == 1
    assert left['all_forecasts']['forecast_count'] == right['all_forecasts']['forecast_count'] == 1
    assert left['all_forecasts']['probability_contracts']['decisive-spread-v1']['brier']['value'] == pytest.approx(.81)
    assert right['all_forecasts']['probability_contracts']['decisive-spread-v1']['brier']['value'] == 0


def test_api_filters_pagination_and_ownership(api):
    client, engine, games = api
    saved = finished_post(client, body(games)).json()
    run_id = saved['run']['id']
    path = f'/api/runs/{run_id}/evaluation'
    response = client.get(path, params={'limit': 2})
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['total'] == len(games)
    assert len(result['rows']) == 2
    assert result['all_forecasts']['forecast_count'] == 4
    assert result['executed_only']['forecast_count'] == 4  # linked Bets counted once
    assert result['search_diagnostics']['budget_utilization']['value'] is None
    assert client.get(path + '?limit=0').status_code == 422
    next_page = client.get(path, params={'offset': 2, 'limit': 2}).json()
    assert {r['run_game_id'] for r in result['rows']}.isdisjoint(r['run_game_id'] for r in next_page['rows'])
    version_id = saved['run']['strategy_version_id']
    dash = client.get('/api/dashboard', params={'strategy_id': str(RANDOM_STRATEGY_ID),
                                               'strategy_version_id': version_id}).json()
    assert dash['run_count'] == 1
    assert dash['evaluation']['all_forecasts'] == result['all_forecasts']
    legacy = client.get('/api/dashboard?strategy_version_id=legacy').json()
    assert legacy['run_count'] == legacy['evaluation']['all_forecasts']['forecast_count'] == 0
    assert client.get('/api/dashboard?strategy_version_id=bad').status_code == 422
    assert client.get('/api/dashboard?strategy_version_id=' + str(uuid4())).status_code == 422
    prediction = next(r for r in client.get(path).json()['rows'] if r['prediction_id'])
    traces = f"/api/runs/{run_id}/predictions/{prediction['prediction_id']}/searches"
    assert client.get(traces).json()['total'] == 0
    assert client.get(f"/api/runs/{run_id}/games/{uuid4()}/searches").status_code == 404
    assert client.get(f"/api/runs/{run_id}/predictions/{uuid4()}/searches").status_code == 404
    with Session(engine) as session, session.begin():
        foreign = User(name='Other owner', email='evaluation@example.local')
        session.add(foreign)
        session.flush()
        session.get(Run, UUID(run_id)).user_id = foreign.id
    assert client.get(path).status_code == client.get(traces).status_code == 404
    assert client.get('/api/dashboard').json()['evaluation']['all_forecasts']['forecast_count'] == 0


def test_version_pair_validation_and_comparison(api):
    client, engine, games = api
    saved = finished_post(client, body(games)).json()
    with Session(engine) as session, session.begin():
        version = StrategyVersion(strategy_id=RANDOM_STRATEGY_ID, version_number=2,
                                  description='Comparison baseline', config={})
        session.add(version)
        session.flush()
        version_id = str(version.id)
    finished_post(client, {**body(games), 'strategy_version_id': version_id})
    params = dict(baseline_version_id=saved['run']['strategy_version_id'], candidate_version_id=version_id,
                  source_run_id=saved['run']['id'])
    response = client.get(f'/api/strategies/{RANDOM_STRATEGY_ID}/comparison', params=params)
    assert response.status_code == 200, response.text
    comparison = response.json()
    assert comparison['common_game_count'] == 0
    assert comparison['excluded_game_count'] == len(games)
    assert all(v['source_excluded_count'] == len(games) for v in comparison['versions'])
    versions = client.get(f'/api/strategies/{RANDOM_STRATEGY_ID}/versions').json()
    assert all(v['evaluation']['all_forecasts']['forecast_count'] == 4 for v in versions)
    assert client.get('/api/dashboard', params={'strategy_id': str(uuid4()), 'strategy_version_id': version_id}).status_code == 422


def test_legacy_bets_are_observations_with_missing_confidence_excluded(api):
    client, engine, games = api
    saved = finished_post(client, body(games)).json()
    legacy_execution_fixture(engine)
    run_id = saved['run']['id']
    with Session(engine) as session, session.begin():
        bets = session.scalars(select(Bet).where(Bet.run_id == UUID(run_id)).order_by(Bet.id)).all()
        for index, bet in enumerate(bets):
            bet.confidence = 90 if index == 0 else None
            game = session.get(Game, bet.game_id)
            game.status = 'completed'
            game.home_score, game.away_score = ((0, 99) if bet.side in ('home', bet.home_team) else (99, 0))
    assert client.post(f'/api/runs/{run_id}/settle').status_code == 200
    response = client.get(f'/api/runs/{run_id}/evaluation')
    assert response.status_code == 200, response.text
    evaluation = response.json()
    assert evaluation['all_forecasts']['forecast_count'] == 4
    legacy = evaluation['all_forecasts']['probability_contracts']['legacy']
    assert legacy['scored_count'] == 1
    assert legacy['brier']['value'] == pytest.approx(.81)
    assert evaluation['all_forecasts']['probability_contracts']['decisive-spread-v1']['brier']['value'] is None
    assert client.get('/api/dashboard?strategy_version_id=legacy').json()['run_count'] == 1
