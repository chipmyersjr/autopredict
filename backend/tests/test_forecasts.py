"""Threshold and immutable forecast acceptance with disposable PostgreSQL."""
from uuid import UUID, uuid4, uuid5
from decimal import Decimal

import pytest
from alembic import command
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.models import Bet, Game, Prediction as SavedPrediction, PredictionOutcome, Run, RunGame, Selection, StrategyVersion
from app.predictors import AgentDecision, Prediction
from app.run_worker import LostClaim, begin_attempt, claim_next, finalize, save_attempt
from app.seed_strategy import AGENT_STRATEGY_ID, seed_agent_strategy
from app.strategy_versions import baseline_config
from test_runs import api, body, post


@pytest.mark.parametrize('confidences,expected', [([65, 64], 1), ([0, 64], 0), ([65, 100], 2)])
def test_threshold_forecasts_and_atomic_bet_links(api, confidences, expected):
    client, engine, games = api
    seed_agent_strategy(engine)
    config = baseline_config('agent', 'fixture-local')
    config['min_confidence'] = 65
    with Session(engine) as session, session.begin():
        version = StrategyVersion(strategy_id=AGENT_STRATEGY_ID, version_number=2,
                                  description='Threshold test', config=config)
        session.add(version)
        session.flush()
        version_id = version.id
    payload = {**body(games[:2]), 'strategy_id': str(AGENT_STRATEGY_ID),
               'strategy_version_id': str(version_id)}
    response = post(client, payload, uuid4())
    assert response.status_code == 201
    run_id = UUID(response.json()['run']['id'])
    claim = claim_next(engine)
    for confidence in confidences:
        row_id, value, *_ = begin_attempt(engine, claim)
        save_attempt(engine, claim, row_id, prediction=AgentDecision(
            selection_id=value.selections[0].selection_id, confidence=confidence,
            reasoning='Controlled evidence supports this forecast.'))
    assert finalize(engine, claim)
    with pytest.raises(LostClaim):
        finalize(engine, claim)
    with Session(engine) as session:
        forecasts = session.scalars(select(SavedPrediction).join(RunGame).where(
            RunGame.run_id == run_id).order_by(RunGame.position)).all()
        bets = session.scalars(select(Bet).where(Bet.run_id == run_id)).all()
        assert len(forecasts) == 2 and len(bets) == expected
        assert [f.confidence for f in forecasts] == confidences
        assert {b.prediction_id for b in bets} == {f.id for f in forecasts if f.disposition == 'accepted'}
        for forecast in forecasts:
            row = session.get(RunGame, forecast.run_game_id)
            assert forecast.execution_attempt_id == uuid5(row.id, str(row.attempts))
            assert row.state == ('bet_created' if forecast.disposition == 'accepted' else 'abstained')
            assert forecast.effective_model == 'fixture-local'
            assert forecast.probability_contract_revision == 'decisive-spread-v1'
            assert forecast.line is not None and forecast.price > 1
        for bet in bets:
            forecast = next(f for f in forecasts if f.id == bet.prediction_id)
            assert (bet.selection_id, bet.line, bet.price, bet.confidence) == (
                forecast.selection_id, forecast.line, forecast.price, forecast.confidence)
        assert session.get(Run, run_id).execution_status == 'completed'
        forecast_id = forecasts[0].id
    execution = client.get(f'/api/runs/{run_id}/execution').json()
    assert execution['predicted_games'] == execution['completed_games'] == 2
    assert execution['accepted_games'] == expected
    assert execution['abstained_games'] == 2 - expected
    run = client.get(f'/api/runs/{run_id}').json()
    assert run['committed_stake'] == f'{expected * 10}.00'
    if expected == 0:
        assert run['available_bankroll'] == run['starting_bankroll']
    with engine.begin() as connection:
        for statement in ('UPDATE predictions SET confidence=1 WHERE id=:id',
                          'DELETE FROM predictions WHERE id=:id'):
            with pytest.raises(DBAPIError), connection.begin_nested():
                connection.execute(text(statement), {'id': forecast_id})
    # Explicit settlement discovers forecasts even when no Bets were created.
    path = f'/api/runs/{run_id}/settle'
    pending = client.post(path)
    assert pending.status_code == 200, pending.text
    assert len(pending.json()['pending_games']) == 2
    with Session(engine) as session, session.begin():
        for game in session.scalars(select(Game).where(Game.id.in_([g.id for g in games[:2]]))):
            game.status = 'completed'
            game.home_score, game.away_score = 99, 0
    settled = client.post(path)
    assert settled.status_code == 200, settled.text
    assert settled.json()['pending_games'] == []
    financial = settled.json()['run']
    assert financial['status'] == 'completed'
    if expected == 0:
        assert financial['total_profit'] == '0.00'
        assert financial['final_bankroll'] == financial['starting_bankroll']
    bet_evidence = settled.json()['bets']
    with Session(engine) as session, session.begin():
        for game in session.scalars(select(Game).where(Game.id.in_([g.id for g in games[:2]]))):
            game.home_score, game.away_score = 0, 99
    corrected = client.post(path)
    assert corrected.status_code == 200, corrected.text
    assert corrected.json()['run'] == financial
    assert corrected.json()['bets'] == bet_evidence
    assert client.post(path).json() == corrected.json()
    evaluation = client.get(f'/api/runs/{run_id}/evaluation').json()
    assert evaluation['all_forecasts']['forecast_count'] == 2
    assert evaluation['executed_only']['forecast_count'] == expected
    assert evaluation['coverage']['numerator'] == expected
    assert evaluation['coverage']['denominator'] == 2
    assert all(row['settlement_revision'] == 3 for row in evaluation['rows'])
    assert evaluation['all_forecasts']['probability_contracts']['decisive-spread-v1']['scored_count'] == 2
    with Session(engine) as session:
        for forecast in session.scalars(select(SavedPrediction).join(RunGame).where(RunGame.run_id == run_id)):
            history = session.scalars(select(PredictionOutcome).where(
                PredictionOutcome.prediction_id == forecast.id).order_by(PredictionOutcome.revision)).all()
            assert [h.revision for h in history] == [1, 2, 3]
            assert history[0].outcome == 'unresolved'
            assert (history[2].home_score, history[2].away_score) == (0, 99)
            assert history[1].outcome != history[2].outcome
        assert [f.confidence for f in session.scalars(select(SavedPrediction).join(RunGame).where(
            RunGame.run_id == run_id).order_by(RunGame.position))] == confidences
        outcome_id = history[-1].id
    with engine.begin() as connection:
        for statement in ('UPDATE prediction_outcomes SET outcome=\'void\' WHERE id=:id',
                          'DELETE FROM prediction_outcomes WHERE id=:id'):
            with pytest.raises(DBAPIError), connection.begin_nested():
                connection.execute(text(statement), {'id': outcome_id})


@pytest.mark.parametrize('side,line,expected', [
    ('home', '-4.00', 'pushed'), ('away', '4.00', 'pushed'),
    ('home', '-3.50', 'won'), ('away', '3.50', 'lost'),
    ('home', '-4.50', 'lost'), ('away', '4.50', 'won'),
])
def test_forecast_saved_line_revision_lifecycle(api, side, line, expected):
    client, engine, games = api
    # Configure the quote before forecasting; saved inputs stay immutable.
    with Session(engine) as session, session.begin():
        from app.models import Market
        selections = session.scalars(select(Selection).join(Market).where(Market.game_id == games[0].id)).all()
        selection = next(s for s in selections if s.side in (side, getattr(games[0], side + '_team')))
        selection.line = Decimal(line)
        for other in selections:
            if other.id != selection.id:
                other.line = -Decimal(line)
        selection_id = selection.id
    response = post(client, body(games[:1]))
    assert response.status_code == 201, response.text
    saved = response.json()
    run_id = UUID(saved['run']['id'])
    claim = claim_next(engine)
    row_id, *_ = begin_attempt(engine, claim)
    save_attempt(engine, claim, row_id, prediction=Prediction(selection_id=selection_id, confidence=90))
    assert finalize(engine, claim)
    path = f'/api/runs/{run_id}/settle'

    def settle(status, home, away, outcome, revision):
        with Session(engine) as session, session.begin():
            game = session.get(Game, games[0].id)
            game.status, game.home_score, game.away_score = status, home, away
            # Current labels and quotes are irrelevant to forecast settlement.
            game.home_team = 'Changed home label'
            session.get(Selection, selection_id).line = Decimal('99')
        response = client.post(path)
        assert response.status_code == 200, response.text
        assert len(response.json()['pending_games']) == (1 if outcome == 'unresolved' else 0)
        with Session(engine) as session:
            history = session.scalars(select(PredictionOutcome).order_by(PredictionOutcome.revision)).all()
            assert len(history) == revision
            assert history[-1].outcome == outcome
        # Replay preserves evidence and accounting, but reports no newly
        # settled Bets after the first financial settlement.
        assert client.post(path).json() == {**response.json(), 'settled_bet_ids': []}
        with Session(engine) as session:
            assert len(session.scalars(select(PredictionOutcome)).all()) == revision
        return response.json()

    settle('completed', 24, None, 'unresolved', 1)
    financial = settle('completed', 24, 20, expected, 2)
    canceled = settle('canceled', None, None, 'void', 3)
    assert canceled['bets'] == financial['bets']
    assert canceled['run'] == financial['run']
    settle('in_progress', 3, 0, 'unresolved', 4)
    settle('completed', 24, 20, expected, 5)


def test_old_staged_random_forecasts_preserve_null_and_zero(api):
    client, engine, games = api
    response = post(client, body(games[:2]), uuid4())
    run_id = UUID(response.json()['run']['id'])
    claim = claim_next(engine)
    for confidence in (None, 0):
        row_id, value, *_ = begin_attempt(engine, claim)
        save_attempt(engine, claim, row_id, prediction=Prediction(
            selection_id=value.selections[0].selection_id, confidence=confidence))
        # Old staged JSON may omit the optional fields entirely.
        if confidence is None:
            with Session(engine) as session, session.begin():
                row = session.get(RunGame, row_id)
                row.validated_prediction = {k: v for k, v in row.validated_prediction.items()
                                            if k not in {'confidence', 'reasoning'}}
    assert finalize(engine, claim)
    with Session(engine) as session:
        forecasts = session.scalars(select(SavedPrediction).join(RunGame).where(
            RunGame.run_id == run_id).order_by(RunGame.position)).all()
        assert [f.confidence for f in forecasts] == [None, 0]
        assert all(f.disposition == 'accepted' for f in forecasts)


def test_abstention_rechecks_quote_and_retains_only_winning_attempt(api):
    client, engine, games = api
    seed_agent_strategy(engine)
    config = baseline_config('agent', 'fixture-local')
    config['min_confidence'] = 90
    with Session(engine) as session, session.begin():
        version = StrategyVersion(strategy_id=AGENT_STRATEGY_ID, version_number=2,
                                  description='Abstention quote check', config=config)
        session.add(version)
        session.flush()
        version_id = version.id
    response = post(client, {**body(games[:1]), 'strategy_id': str(AGENT_STRATEGY_ID),
                            'strategy_version_id': str(version_id)})
    assert response.status_code == 201
    claim = claim_next(engine)
    row_id, value, *_ = begin_attempt(engine, claim)
    save_attempt(engine, claim, row_id, prediction=AgentDecision(
        selection_id=value.selections[0].selection_id, confidence=10, reasoning='Sparse evidence.'))
    with Session(engine) as session, session.begin():
        session.get(Selection, value.selections[0].selection_id).price = Decimal('2.5')
    assert finalize(engine, claim) is False
    with Session(engine) as session:
        assert session.scalars(select(SavedPrediction)).all() == []
    retried, fresh, *_ = begin_attempt(engine, claim)
    assert retried == row_id
    save_attempt(engine, claim, row_id, prediction=AgentDecision(
        selection_id=fresh.selections[0].selection_id, confidence=10, reasoning='Still sparse evidence.'))
    assert finalize(engine, claim)
    with Session(engine) as session:
        forecast = session.scalar(select(SavedPrediction))
        assert forecast.disposition == 'abstained' and forecast.price == Decimal('2.5')
        assert forecast.execution_attempt_id == uuid5(row_id, '2')
        assert session.scalars(select(Bet)).all() == []


def test_downgrade_cannot_discard_final_forecasts(api, migrated_database):
    client, engine, games = api
    _, config = migrated_database
    post(client, body(games[:1]))
    claim = claim_next(engine)
    row_id, value, *_ = begin_attempt(engine, claim)
    save_attempt(engine, claim, row_id, prediction=Prediction(selection_id=value.selections[0].selection_id))
    assert finalize(engine, claim)
    with pytest.raises(DBAPIError, match='Cannot downgrade with retained forecasts'):
        command.downgrade(config, '0011')
    with Session(engine) as session:
        assert len(session.scalars(select(SavedPrediction)).all()) == 1
        assert session.scalar(select(Bet)).prediction_id is not None
    command.check(config)


@pytest.mark.parametrize('legacy,outcome', [
    (False, 'accepted'), (False, 'abstained'), (False, 'invalid'), (True, 'accepted'),
])
def test_basketball_worker_pinned_and_legacy_forecasts(api, monkeypatch, legacy, outcome):
    import asyncio
    import json
    import httpx
    from app.agent_profiles import load_profile
    from app.agent_services import BraveSearch, local_model_client
    from app.models import Market, QuoteObservation, RefreshRun, WeeklyRefreshBucket
    from app.predictors import get_predictor
    from app.run_worker import process_claim
    from app.seed_strategy import BASKETBALL_STRATEGY_ID, seed_basketball_strategy
    from app.settings import Settings
    from test_predictors import exchange, tool
    from test_strategies import NOW
    from datetime import timedelta

    client, engine, games = api
    seed_agent_strategy(engine)  # Retain the shared Brave quota anchor.
    seed_basketball_strategy(engine)
    config = baseline_config('agent', 'fixture-local', profile='BasketballExpert')
    config.update(min_confidence=65, max_searches_per_game=1)
    with Session(engine) as session, session.begin():
        game = session.get(Game, games[0].id)
        game.league, game.week = 'ncaab', None
        market = session.scalar(select(Market).where(Market.game_id == game.id))
        pair = session.scalars(select(Selection).where(Selection.market_id == market.id)).all()
        home = next(s for s in pair if s.side in ('home', game.home_team))
        away = next(s for s in pair if s.id != home.id)
        bucket = WeeklyRefreshBucket(week_start=NOW, week_end=NOW + timedelta(days=7), accepted_attempts=1)
        session.add(bucket)
        session.flush()
        refresh = RefreshRun(bucket_id=bucket.id, league='ncaab', started_at=NOW,
                             deadline_at=NOW + timedelta(seconds=45), status='running')
        session.add(refresh)
        session.flush()
        quote = QuoteObservation(game_id=game.id, market_id=market.id, run_id=refresh.id,
            external_event_id='basketball-fixture', bookmaker='fixture-book',
            home_line=home.line, away_line=away.line, home_price=home.price, away_price=away.price,
            source_timestamp=NOW, fetched_at=NOW, content_hash='a' * 64, is_current=True)
        version = StrategyVersion(strategy_id=BASKETBALL_STRATEGY_ID, version_number=2,
                                  description='Pinned basketball', config=config)
        session.add_all([quote, version])
        session.flush()
        version_id, quote_id = version.id, quote.id
    response = post(client, {**body(games[:1]), 'strategy_id': str(BASKETBALL_STRATEGY_ID),
                            'strategy_version_id': str(version_id)})
    assert response.status_code == 201, response.text
    run_id = UUID(response.json()['run']['id'])
    with Session(engine) as session, session.begin():
        if legacy:
            session.get(Run, run_id).strategy_version_id = None
        later = baseline_config('agent', 'later-model', profile='BasketballExpert')
        later['system_prompt']['role'] = 'Later basketball instructions must not leak.'
        session.add(StrategyVersion(strategy_id=BASKETBALL_STRATEGY_ID, version_number=3,
                                   description='Published after creation', config=later))

    loaded, requests, searches, inputs = [], [], [], []

    def profile_loader(profile):
        assert legacy, 'Pinned execution attempted a Markdown load'
        loaded.append(profile)
        return load_profile(profile)

    monkeypatch.setattr('app.predictors.load_profile', profile_loader)
    # Fail the first complete attempt, then exercise the existing worker retry.
    attempts = []

    async def execute():
        settings = Settings(_env_file=None, ollama_host='http://fixture:11434',
                            brave_search_api_key='fixture', ollama_model='fixture-local')

        def brave(request):
            searches.append(request)
            return httpx.Response(200, json={'web': {'results': [
                {'title': 'Availability', 'url': 'https://example.test/pregame',
                 'description': 'Controlled pregame rotation report.'}]}})

        async with httpx.AsyncClient(transport=httpx.MockTransport(brave)) as http:
            search = BraveSearch(http, settings.brave_search_api_key, lambda: None)

            def factory(kind, captured, claim):
                attempts.append(captured)
                turn = 0

                def ollama(request):
                    nonlocal turn
                    payload = json.loads(request.content)
                    requests.append(payload)
                    turn += 1
                    if turn == 1:
                        value = json.loads(payload['messages'][1]['content'])
                        inputs.append(value)
                        return httpx.Response(200, json={'model': 'fixture-local', 'done': True,
                            **exchange(tool(arguments={'query': 'NCAA basketball rotation availability'}))})
                    value = inputs[-1]
                    decision = {'message': {'role': 'assistant', 'content': json.dumps({
                        'selection_id': value['selections'][0]['selection_id'],
                        'confidence': 101 if len(attempts) == 1 or outcome == 'invalid' else (
                            64 if outcome == 'abstained' else 65),
                        'reasoning': ' Controlled rotation evidence supports the saved spread. ',
                    })}}
                    return httpx.Response(200, json={'model': 'fixture-local', 'done': True, **decision})

                transport = httpx.MockTransport(ollama)
                class Deferred:
                    async def predict(self, value):
                        async with local_model_client(settings, transport=transport) as model:
                            return await get_predictor(kind, captured, client=model, search=search,
                                model='fixture-local').predict(value)
                return Deferred()

            await process_claim(engine, claim_next(engine), factory)

    asyncio.run(execute())
    assert len(attempts) == 2 and len(searches) == 2
    assert loaded == (['BasketballExpert'] * 2 if legacy else [])
    assert all(c == ({'profile': 'BasketballExpert'} if legacy else config) for c in attempts)
    assert all(r['model'] == 'fixture-local' for r in requests)
    for request in requests:
        prompt = request['messages'][0]['content']
        assert 'Later basketball instructions' not in prompt
        assert (load_profile('BasketballExpert') if legacy else config['system_prompt']['role']) in prompt
    with Session(engine) as session:
        row = session.scalar(select(RunGame).where(RunGame.run_id == run_id))
        forecasts = session.scalars(select(SavedPrediction).where(SavedPrediction.run_game_id == row.id)).all()
        bets = session.scalars(select(Bet).where(Bet.run_id == run_id)).all()
        assert row.attempts == 2
        assert session.get(Run, run_id).execution_status == ('failed' if outcome == 'invalid' else 'completed')
        if outcome == 'invalid':
            assert row.skip_reason == 'invalid_agent_decision'
            assert forecasts == bets == []
        else:
            assert len(forecasts) == 1
            forecast = forecasts[0]
            supplied = inputs[-1]['selections'][0]
            assert str(forecast.selection_id) == supplied['selection_id']
            assert (forecast.line, forecast.price) == (Decimal(supplied['line']), Decimal(supplied['price']))
            assert forecast.disposition == outcome
            assert forecast.confidence == (64 if outcome == 'abstained' else 65)
            assert forecast.reasoning == 'Controlled rotation evidence supports the saved spread.'
            assert (forecast.observation_id, forecast.bookmaker, forecast.source_timestamp, forecast.fetched_at) == (
                quote_id, 'fixture-book', NOW, NOW)
            assert len(bets) == (1 if outcome == 'accepted' else 0)
            if bets:
                assert bets[0].prediction_id == forecast.id
                assert (bets[0].observation_id, bets[0].confidence, bets[0].reasoning) == (
                    quote_id, forecast.confidence, forecast.reasoning)
