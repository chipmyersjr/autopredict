"""Owner-scoped saved observations and pooled, read-only evaluation."""
from collections import Counter, defaultdict
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select, func
from sqlalchemy.orm import joinedload

from app.models import Bet, Prediction, PredictionOutcome, PredictionSearch, Run, RunGame, Strategy, StrategyVersion


def run_filters(session, owner, strategy_id=None, strategy_version_id=None):
    filters = [Run.user_id == owner]
    if strategy_id is not None:
        filters.append(Run.strategy_id == strategy_id)
    if strategy_version_id is not None:
        if strategy_version_id == 'legacy':
            filters.append(Run.strategy_version_id.is_(None))
        else:
            try:
                version = session.get(StrategyVersion, UUID(str(strategy_version_id)))
            except ValueError:
                raise HTTPException(422, 'Invalid strategy version')
            if version is None or (strategy_id is not None and version.strategy_id != strategy_id):
                raise HTTPException(422, 'Version does not belong to strategy')
            filters.append(Run.strategy_version_id == version.id)
    return filters


def observations(session, filters):
    """One row per selected game; latest settlement and no linked-Bet duplication."""
    latest = (select(PredictionOutcome).distinct(PredictionOutcome.prediction_id)
              .order_by(PredictionOutcome.prediction_id, PredictionOutcome.revision.desc()).subquery())
    statement = (select(Run, RunGame, Prediction, Bet, latest.c.outcome, latest.c.revision,
                        latest.c.game_status, latest.c.home_score, latest.c.away_score, latest.c.recorded_at)
                 .join(RunGame, RunGame.run_id == Run.id)
                 .outerjoin(Prediction, Prediction.run_game_id == RunGame.id)
                 .outerjoin(Bet, (Bet.run_id == Run.id) & (Bet.game_id == RunGame.game_id))
                 .outerjoin(latest, latest.c.prediction_id == Prediction.id)
                 .where(*filters).order_by(Run.start_time, Run.id, RunGame.position))
    rows = []
    for run, game, prediction, bet, outcome, revision, status, home, away, recorded in session.execute(statement):
        saved = prediction or bet
        input_observation = None
        if game.prediction_input:
            provenance = [s.get('quote_provenance') for s in game.prediction_input.get('selections', [])]
            observation_ids = {p.get('observation_id') for p in provenance if p and p.get('observation_id')}
            if len(observation_ids) == 1:
                input_observation = UUID(next(iter(observation_ids)))
        rows.append(dict(run_id=run.id, strategy_version_id=run.strategy_version_id,
                         run_game_id=game.id, game_id=game.game_id, state=game.state,
                         skip_reason=game.skip_reason, eligible=game.prediction_input is not None or saved is not None or game.attempts > 0
                         or game.skip_reason in ('agent_unavailable', 'research_failed', 'invalid_agent_decision', 'quote_changed'),
                         prediction_id=prediction.id if prediction else None,
                         disposition=prediction.disposition if prediction else ('accepted' if bet else None),
                         executed=bet is not None, confidence=saved.confidence if saved else None,
                         contract=('legacy' if not prediction or prediction.probability_contract_revision in (None, 'legacy-spread-v1')
                                   else prediction.probability_contract_revision),
                         outcome=(outcome or 'unresolved') if prediction else (bet.status if bet else 'unresolved'),
                         settlement_revision=revision, reasoning=saved.reasoning if saved else None,
                         settlement_evidence=dict(game_status=status, home_score=home, away_score=away, recorded_at=recorded)
                         if prediction else (dict(game_status=bet.settlement_game_status,
                             home_score=bet.settlement_home_score, away_score=bet.settlement_away_score,
                             recorded_at=bet.settled_at) if bet else None),
                         selection_id=saved.selection_id if saved else None,
                         market_id=saved.market_id if saved else None,
                         side=saved.side if saved else None, line=str(saved.line) if saved else None,
                         price=str(saved.price) if saved else None,
                         observation_id=saved.observation_id if saved else input_observation,
                         quote_provenance=dict(observation_id=saved.observation_id, bookmaker=saved.bookmaker,
                             source_timestamp=saved.source_timestamp, fetched_at=saved.fetched_at)
                         if saved and saved.observation_id else None,
                         home_team=saved.home_team if saved else None,
                         away_team=saved.away_team if saved else None))
    return rows


def ratio(numerator, denominator):
    return dict(numerator=numerator, denominator=denominator,
                value=numerator / denominator if denominator else None)


def score(rows):
    groups = {}
    for contract in sorted({'legacy', 'decisive-spread-v1'} | {r['contract'] for r in rows}):
        population = [r for r in rows if r['contract'] == contract]
        scored = [r for r in population if contract in ('legacy', 'decisive-spread-v1') and r['confidence'] is not None and
                  r['outcome'] in (('won', 'lost', 'pushed') if contract == 'legacy' else ('won', 'lost'))]
        bins = []
        for index in range(10):
            members = [r for r in scored if min(r['confidence'] // 10, 9) == index]
            mean = sum(r['confidence'] / 100 for r in members) / len(members) if members else None
            observed = sum(r['outcome'] == 'won' for r in members) / len(members) if members else None
            bins.append(dict(lower=index * 10, upper=(index + 1) * 10, count=len(members),
                             mean_confidence=mean, observed_rate=observed,
                             gap=mean - observed if members else None, sparse=len(members) < 30))
        errors = sum((r['confidence'] / 100 - (r['outcome'] == 'won')) ** 2 for r in scored)
        groups[contract] = dict(forecast_count=len(population), scored_count=len(scored),
                                brier=ratio(errors, len(scored)), calibration=bins,
                                mean_confidence=sum(r['confidence'] / 100 for r in scored) / len(scored) if scored else None,
                                outcomes=dict(Counter(r['outcome'] for r in population)))
    decisive = [r for r in rows if r['outcome'] in ('won', 'lost')]
    return dict(forecast_count=len(rows), win_percentage=ratio(100 * sum(r['outcome'] == 'won' for r in decisive), len(decisive)),
                probability_contracts=groups)


def summarize(rows):
    valid = [r for r in rows if r['disposition'] is not None]
    accepted = sum(r['disposition'] == 'accepted' for r in valid)
    return dict(all_forecasts=score(valid), executed_only=score([r for r in valid if r['executed']]),
                coverage=ratio(accepted, len(valid)), valid_yield=ratio(len(valid), sum(r['eligible'] for r in rows)),
                eligible_games=sum(r['eligible'] for r in rows), selected_games=len(rows),
                failed_games=sum(r['state'] == 'skipped' and r['eligible'] for r in rows),
                abstained_count=len(valid) - accepted)


def diagnostics(session, rows):
    ids = [r['run_game_id'] for r in rows]
    traces = session.scalars(select(PredictionSearch).where(PredictionSearch.run_game_id.in_(ids))
                             .order_by(PredictionSearch.reserved_at, PredictionSearch.search_number, PredictionSearch.id)).all() if ids else []
    by_game = defaultdict(list)
    for trace in traces:
        by_game[trace.run_game_id].append(trace)
    duplicates = overlap = result_count = 0
    for items in by_game.values():
        queries, urls = set(), set()
        for trace in items:
            normalized = ' '.join(trace.query.split()).casefold()
            duplicates += normalized in queries
            queries.add(normalized)
            for result in trace.results:
                url = result.get('url')
                if url:
                    overlap += url in urls
                    result_count += 1
                    urls.add(url)
    valid = [r for r in rows if r['disposition'] is not None]
    run_ids = {r['run_id'] for r in rows}
    budget = 0
    runs = session.scalars(select(Run).options(joinedload(Run.strategy_version))
                           .where(Run.id.in_(run_ids))).all() if run_ids else []
    counts = {run_id: (count, kind) for run_id, count, kind in session.execute(
        select(RunGame.run_id, func.count(), Strategy.type).join(Run, Run.id == RunGame.run_id)
        .join(Strategy, Strategy.id == Run.strategy_id).where(RunGame.run_id.in_(run_ids))
        .group_by(RunGame.run_id, Strategy.type)).all()} if run_ids else {}
    zero_budget_runs = set()
    reserved = 0
    for run in runs:
        config = run.strategy_version.config if run.strategy_version else {}
        count, kind = counts[run.id]
        derived = count * config.get('max_searches_per_game', 3 if kind == 'agent' else 0)
        effective = min(derived, config.get('max_searches_per_run') if config.get('max_searches_per_run') is not None else derived)
        budget += effective
        reserved += run.search_calls
        if effective == 0 and run.strategy_version is not None:
            zero_budget_runs.add(run.id)
    covered = [r for r in valid if r['run_game_id'] in by_game or r['run_id'] in zero_budget_runs]
    calls = len(traces)
    return dict(reserved_calls=calls, source_run_reserved_calls=reserved,
                trace_coverage=ratio(len(covered), len(valid)),
                calls_per_forecast=ratio(sum(len(by_game[r['run_game_id']]) for r in covered), len(covered)),
                failed_game_calls=sum(len(by_game[r['run_game_id']]) for r in rows if r['state'] == 'skipped'),
                duplicate_query_rate=ratio(duplicates, calls), empty_rate=ratio(sum(t.status == 'empty' for t in traces), calls),
                failed_rate=ratio(sum(t.status == 'failed' for t in traces), calls),
                unknown_calls=sum(t.status in ('reserved', 'unknown') for t in traces),
                budget_utilization=ratio(reserved, budget), budget_scope='source_runs',
                heuristic_evidence_overlap=dict(label='Repeated URL heuristic', **ratio(overlap, result_count)))


def evaluate(session, filters, offset=0, limit=50):
    rows = observations(session, filters)
    return dict(**summarize(rows), search_diagnostics=diagnostics(session, rows),
                total=len(rows), offset=offset, limit=limit, rows=rows[offset:offset + limit])


def searches(session, run_id, owner, game_id=None, prediction_id=None, offset=0, limit=50):
    run = session.scalar(select(Run).where(Run.id == run_id, Run.user_id == owner))
    if run is None:
        raise HTTPException(404, 'Run not found')
    query = select(RunGame).where(RunGame.run_id == run_id)
    if prediction_id is not None:
        query = query.join(Prediction, Prediction.run_game_id == RunGame.id).where(Prediction.id == prediction_id)
    else:
        query = query.where(RunGame.game_id == game_id)
    game = session.scalar(query)
    if game is None:
        raise HTTPException(404, 'Forecast or game not found')
    traces = session.scalars(select(PredictionSearch).where(PredictionSearch.run_game_id == game.id)
                             .order_by(PredictionSearch.reserved_at, PredictionSearch.execution_attempt_id,
                                       PredictionSearch.search_number, PredictionSearch.id)).all()
    attempt_start = {}
    for trace in traces:
        attempt_start.setdefault(trace.execution_attempt_id, trace.reserved_at)
    traces.sort(key=lambda t: (attempt_start[t.execution_attempt_id], str(t.execution_attempt_id), t.search_number))
    fields = ('id', 'execution_attempt_id', 'search_number', 'query', 'research_purpose',
              'reserved_at', 'executed_at', 'completed_at', 'status', 'results', 'evidence_complete')
    return dict(total=len(traces), offset=offset, limit=limit,
                rows=[{key: getattr(t, key) for key in fields} for t in traces[offset:offset + limit]])
