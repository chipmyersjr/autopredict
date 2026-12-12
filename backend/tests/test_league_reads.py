"""League-scoped history and simulations using disposable, fictional data."""
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import Game, Run, Selection
from test_runs import api, body, post, finished_post
from test_strategies import NOW


def basketball(engine, game_id):
    with Session(engine) as session, session.begin():
        game = session.get(Game, game_id)
        game.league, game.week, game.season = 'ncaab', None, 2027


@pytest.mark.parametrize('path', ['/api/games', '/api/runs', '/api/dashboard'])
def test_validated_league_queries(api, path):
    client, engine, games = api
    basketball(engine, games[0].id)
    assert client.get(path).json() == client.get(path, params={'league': 'ncaaf'}).json()
    assert client.get(path, params={'league': 'ncaab'}).status_code == 200
    assert client.get(path, params={'league': 'nba'}).status_code == 422


def test_current_and_historical_games_and_missing_results(api, monkeypatch):
    client, engine, games = api
    monkeypatch.setattr('app.routes.utc_now', lambda: NOW)
    basketball(engine, games[0].id)
    current = client.get('/api/games', params={'league': 'ncaab', 'window': 'current'}).json()
    assert [g['id'] for g in current] == [str(games[0].id)]
    with Session(engine) as session, session.begin():
        game = session.get(Game, games[0].id)
        game.start_time = NOW - timedelta(days=14)
        game.status, game.home_score = 'completed', 80
    assert client.get('/api/games', params={'league': 'ncaab', 'window': 'current'}).json() == []
    history = client.get('/api/games?league=ncaab').json()
    assert len(history) == 1
    assert history[0]['league'] == 'ncaab' and history[0]['week'] is None
    assert history[0]['result_available'] is False
    with Session(engine) as session, session.begin():
        session.get(Game, games[0].id).away_score = 75
    detail = client.get('/api/games/' + str(games[0].id)).json()
    assert detail['result_available'] is True
    assert all(not s['is_active'] for m in detail['markets'] for s in m['selections'])
    assert len(client.get('/api/games').json()) == len(games) - 1


def test_mixed_leagues_rejected_before_run_insert(api):
    from sqlalchemy import event
    client, engine, games = api
    basketball(engine, games[-1].id)  # Even an ineligible game must not mix leagues.
    inserts = []
    def capture(conn, cursor, statement, parameters, context, many):
        if statement.startswith('INSERT INTO runs '):
            inserts.append(statement)
    event.listen(engine, 'before_cursor_execute', capture)
    try:
        response = post(client, body(games))
    finally:
        event.remove(engine, 'before_cursor_execute', capture)
    assert response.status_code == 422
    assert inserts == []
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(Run)) == 0


def test_shared_version_basketball_settlement_and_scoped_evaluation(api):
    client, engine, games = api
    basketball(engine, games[0].id)
    basketball_saved = finished_post(client, body(games[:1])).json()
    football_saved = finished_post(client, body(games[1:])).json()
    bb, fb = basketball_saved['run'], football_saved['run']
    assert bb['league'] == 'ncaab' and fb['league'] == 'ncaaf'
    assert bb['strategy_version_id'] == fb['strategy_version_id']
    assert [r['id'] for r in client.get('/api/runs').json()] == [fb['id']]
    assert [r['id'] for r in client.get('/api/runs?league=ncaab').json()] == [bb['id']]
    bet = basketball_saved['bets'][0]
    with Session(engine) as session, session.begin():
        game = session.get(Game, UUID(bet['game_id']))
        game.status, game.home_score = 'completed', 80
        for selection in session.scalars(select(Selection)):
            selection.line, selection.price = Decimal('99'), Decimal('3')
    path = '/api/runs/' + bb['id']
    pending = client.post(path + '/settle').json()
    assert pending['settled_bet_ids'] == []
    assert pending['pending_games'][0]['reason'] == 'final_scores_missing'
    with Session(engine) as session, session.begin():
        session.get(Game, UUID(bet['game_id'])).away_score = 70
    settled = client.post(path + '/settle').json()
    assert settled['run']['league'] == 'ncaab'
    assert settled['bets'][0]['line'] == bet['line']
    assert settled['bets'][0]['price'] == bet['price']
    assert settled['run']['status'] == 'completed'
    assert client.get(path).json() == settled['run']
    bb_dashboard = client.get('/api/dashboard?league=ncaab').json()
    fb_dashboard = client.get('/api/dashboard').json()
    assert bb_dashboard['run_count'] == fb_dashboard['run_count'] == 1
    assert bb_dashboard['completed_run_count'] == 1
    assert fb_dashboard['completed_run_count'] == 0
    assert bb_dashboard['bet_count'] == 1 and fb_dashboard['bet_count'] == 3
    assert bb_dashboard['recent_results'] and fb_dashboard['recent_results'] == []
    assert bb_dashboard['evaluation']['selected_games'] == 1
    assert fb_dashboard['evaluation']['selected_games'] == 4
