"""Chronological validation for the NCAA basketball Elo model."""

from dataclasses import asdict, dataclass
from itertools import accumulate, groupby
import math

from app.elo import (
    CODE_VERSION, Calibration, EloDataError, EloParameters, EloSnapshot, FrozenGame, Pregame,
    SpreadProbabilities, fit_calibration, replay, spread_probabilities,
)


@dataclass(frozen=True)
class Forecast:
    game: FrozenGame
    mean_margin: float
    home_win: float
    spread: SpreadProbabilities | None


@dataclass(frozen=True)
class EloEvaluation:
    ratings: dict[str, float]
    calibration: Calibration
    report: dict
    test_forecasts: tuple[Forecast, ...]


def _split_indices(snapshot: EloSnapshot):
    size = len(snapshot.games)
    # Aim for 60/20/20 by games. Keep whole days together and reserve at
    # least two games each for fitting and calibration, and one for test.
    day_counts = (sum(1 for _ in rows) for _, rows in groupby(
        snapshot.games, key=lambda game: (game.season, game.day)))
    boundaries = [end for end in accumulate(day_counts) if 2 <= end < size]
    possible_test = [end for end in boundaries if end - boundaries[0] >= 2]
    if not possible_test:
        raise EloDataError("Import more eligible finals across distinct game days for training, calibration and test.")
    test_start = min(possible_test, key=lambda end: abs(5 * end - 4 * size))
    training_end = min((end for end in boundaries if test_start - end >= 2),
                       key=lambda end: abs(5 * end - 3 * size))
    return training_end, test_start


def _coverage(games: tuple[FrozenGame, ...]):
    return {
        "games": len(games),
        "teams": len({team for game in games for team in (game.home_id, game.away_id)}),
        "date_only": sum(game.tip is None for game in games),
        "unknown_neutral_site": sum(game.neutral is None for game in games),
        "line_games": sum(game.line is not None for game in games),
        "pregame_line_games": sum(game.line is not None and game.line.known_at is not None for game in games),
        "priced_pregame_games": sum(game.line is not None and game.line.priced for game in games),
    }


def _split_summary(games: tuple[FrozenGame, ...]):
    return {**_coverage(games), "start_day": games[0].day.isoformat(), "end_day": games[-1].day.isoformat(),
            "start_season": games[0].season, "end_season": games[-1].season}


def _predict(calibration: Calibration, rows: tuple[Pregame, ...]):
    forecasts = []
    for row in rows:
        mean = calibration.mean_margin(row.difference)
        line = row.game.line
        spread = spread_probabilities(mean, calibration.residual_sd, line.home_spread) if line else None
        forecasts.append(Forecast(row.game, mean, row.home_win, spread))
    return tuple(forecasts)


def _average(values):
    values = list(values)
    return math.fsum(values) / len(values) if values else None


def _binary_metrics(samples):
    bins = [[] for _ in range(10)]
    for probability, outcome in samples:
        bins[min(int(probability * 10), 9)].append((probability, outcome))
    return {
        "games": len(samples),
        "accuracy": _average((probability >= 0.5) == outcome for probability, outcome in samples),
        "brier": _average((probability - outcome) ** 2 for probability, outcome in samples),
        "calibration": [
            {"lower": index / 10, "upper": (index + 1) / 10, "games": len(rows),
             "mean_probability": _average(p for p, _ in rows), "observed_rate": _average(y for _, y in rows)}
            for index, rows in enumerate(bins)
        ],
    }


def _spread_outcome(game: FrozenGame):
    return game.margin + game.line.home_spread


def _ats_metrics(samples):
    return {**_binary_metrics([(probability, outcome > 0) for probability, outcome in samples if outcome != 0]),
            "pushes": sum(outcome == 0 for _, outcome in samples)}


def _roi(forecasts: tuple[Forecast, ...]):
    realized, expected = [], []
    for forecast in forecasts:
        line, spread = forecast.game.line, forecast.spread
        if line is None or not line.priced:
            continue
        home = spread.home_decisive >= 0.5
        outcome = _spread_outcome(forecast.game) * (1 if home else -1)
        price = line.home_price if home else line.away_price
        p_win, p_loss = (spread.home, spread.away) if home else (spread.away, spread.home)
        realized.append(price - 1 if outcome > 0 else -1 if outcome < 0 else 0)
        expected.append(p_win * (price - 1) - p_loss)
    return {"bets": len(realized), "realized_roi": _average(realized), "expected_roi": _average(expected)}


def _model_metrics(forecasts: tuple[Forecast, ...]):
    ats = [(row.spread.home_decisive, _spread_outcome(row.game)) for row in forecasts if row.spread is not None]
    return {
        "margin_mae": _average(abs(row.mean_margin - row.game.margin) for row in forecasts),
        "win": _binary_metrics([(row.home_win, row.game.margin > 0) for row in forecasts]),
        "ats": _ats_metrics(ats),
        "pregame_ats": _ats_metrics([
            (row.spread.home_decisive, _spread_outcome(row.game))
            for row in forecasts if row.spread is not None and row.game.line.known_at is not None
        ]),
        "priced_pregame_ats": _ats_metrics([
            (row.spread.home_decisive, _spread_outcome(row.game))
            for row in forecasts if row.spread is not None and row.game.line.priced
        ]),
        "roi": _roi(forecasts),
    }


def _market_metrics(games: tuple[FrozenGame, ...]):
    lined = [game for game in games if game.line is not None]
    timed = [game for game in lined if game.line.known_at is not None]
    priced = [game for game in timed if game.line.priced]

    def margin_baseline(population):
        # The signed home spread implies a home margin of its negative.
        return {
            "games": len(population),
            "margin_mae": _average(abs(_spread_outcome(game)) for game in population),
            "favorite_win_accuracy": _average(
                (game.line.home_spread <= 0) == (game.margin > 0) for game in population),
        }

    # Paired prices imply decisive probabilities after removing the overround.
    return {
        "spread_implied_margin": margin_baseline(lined),
        "pregame_spread_implied_margin": margin_baseline(timed),
        "even_probability_ats": _ats_metrics([(0.5, _spread_outcome(game)) for game in lined]),
        "pregame_even_probability_ats": _ats_metrics([(0.5, _spread_outcome(game)) for game in timed]),
        "no_vig_pregame_ats": _ats_metrics([
            ((1 / game.line.home_price) / (1 / game.line.home_price + 1 / game.line.away_price),
             _spread_outcome(game)) for game in priced
        ]),
    }


def evaluate_elo(snapshot: EloSnapshot, parameters: EloParameters = EloParameters()) -> EloEvaluation:
    """Score untouched test predictions, then return ratings through the cutoff."""
    train_end, test_start = _split_indices(snapshot)
    mov, ratings = replay(snapshot, parameters)
    win_loss, _ = replay(snapshot, parameters, use_mov=False)
    calibration = fit_calibration(mov[:train_end], mov[train_end:test_start])
    baseline_calibration = fit_calibration(win_loss[:train_end], win_loss[train_end:test_start])
    forecasts = _predict(calibration, mov[test_start:])
    baseline = _predict(baseline_calibration, win_loss[test_start:])
    games = snapshot.games
    mov_metrics = _model_metrics(forecasts)
    baseline_metrics = _model_metrics(baseline)
    for metrics, predictions in ((mov_metrics, forecasts), (baseline_metrics, baseline)):
        # Match the market baseline population for margin and winner metrics.
        for name, pregame in (("market_comparison", False), ("pregame_market_comparison", True)):
            paired = [row for row in predictions if row.spread is not None
                      and (not pregame or row.game.line.known_at is not None)]
            metrics[name] = {
                "games": len(paired),
                "margin_mae": _average(abs(row.mean_margin - row.game.margin) for row in paired),
                "win_accuracy": _average((row.home_win >= 0.5) == (row.game.margin > 0) for row in paired),
            }
    report = {
        "code_version": CODE_VERSION, "cutoff": snapshot.cutoff.isoformat(), "fingerprint": snapshot.fingerprint,
        "parameters": asdict(parameters),
        "coverage": {**_coverage(games), "candidates": len(games) + sum(count for _, count in snapshot.skipped),
                     "skipped": dict(snapshot.skipped)},
        "splits": {"training": _split_summary(games[:train_end]),
                   "calibration": _split_summary(games[train_end:test_start]),
                   "test": _split_summary(games[test_start:])},
        "metrics": {"mov": mov_metrics, "win_loss": baseline_metrics, "market": _market_metrics(games[test_start:])},
        "baseline_calibration": asdict(baseline_calibration),
    }
    return EloEvaluation(ratings, calibration, report, forecasts)
