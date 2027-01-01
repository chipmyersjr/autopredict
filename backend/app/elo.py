"""Deterministic, local NCAA basketball replay and holdout evaluation."""

from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime, time
from hashlib import sha256
from itertools import groupby
import json
import math
from typing import Iterable, Mapping
from zoneinfo import ZoneInfo


PACIFIC = ZoneInfo("America/Los_Angeles")
INITIAL_RATING = 1500
CODE_VERSION = "elo-v1"


class EloDataError(ValueError):
    """Known input sufficiency or calibration failure with actionable feedback."""


@dataclass(frozen=True)
class EloParameters:
    k: float = 20
    home_advantage: float = 60
    carry: float = 0.75

    def __post_init__(self):
        if (not all(math.isfinite(v) for v in (self.k, self.home_advantage, self.carry))
                or self.k <= 0 or self.home_advantage < 0 or not 0 <= self.carry <= 1):
            raise ValueError("Use positive K, nonnegative home advantage and carry between 0 and 1.")


@dataclass(frozen=True)
class MarketLine:
    id: str
    provider: str
    book: str
    kind: str
    home_spread: float
    home_price: float | None = None
    away_price: float | None = None
    known_at: datetime | None = None

    @property
    def priced(self):
        return (self.known_at is not None and bool(self.provider.strip()) and bool(self.book.strip())
                and all(p is not None and math.isfinite(p) and p > 1
                        for p in (self.home_price, self.away_price)))


@dataclass(frozen=True)
class GameCandidate:
    id: str
    season: int
    day: date | None
    tip: datetime | None
    home_id: str | None
    away_id: str | None
    home_score: int | None
    away_score: int | None
    neutral: bool | None
    completed: bool
    division_i: bool | None
    conflicted: bool = False


@dataclass(frozen=True)
class FrozenGame:
    id: str
    season: int
    day: date
    tip: datetime | None
    home_id: str
    away_id: str
    home_score: int
    away_score: int
    neutral: bool | None
    line: MarketLine | None

    @property
    def margin(self) -> int:
        return self.home_score - self.away_score


@dataclass(frozen=True)
class EloSnapshot:
    cutoff: datetime
    games: tuple[FrozenGame, ...]
    skipped: tuple[tuple[str, int], ...]
    fingerprint: str


def _skip_reason(game: GameCandidate, cutoff: datetime):
    if not game.completed:
        return "not_final"
    if game.conflicted:
        return "unresolved_conflict"
    if not game.home_id or not game.away_id or game.home_id == game.away_id:
        return "unresolved_team"
    if game.division_i is not True:
        return "unknown_division" if game.division_i is None else "outside_division_i"
    if (any(type(score) is not int or score < 0 for score in (game.home_score, game.away_score))
            or game.home_score == game.away_score):
        return "invalid_final"
    if game.day is None:
        return "unknown_date"
    if game.tip is None:
        return "after_cutoff" if game.day >= cutoff.astimezone(PACIFIC).date() else None
    if game.tip.utcoffset() is None or game.tip.astimezone(PACIFIC).date() != game.day:
        return "invalid_tip"
    if game.tip >= cutoff:
        return "after_cutoff"
    return None


def _select_line(lines: Iterable[MarketLine], pregame_boundary: datetime):
    usable = [line for line in lines if math.isfinite(line.home_spread)
              and (line.known_at is None or
                   (line.known_at.utcoffset() is not None and line.known_at < pregame_boundary))]
    if not usable:
        return None
    # Prefer the latest verifiable pregame observation. For untimed research
    # rows, prefer a documented closing line, then reported, then opening.
    kinds = {"closing": 2, "reported": 1, "opening": 0}
    selected = max(usable, key=lambda line: (
        line.known_at is not None, line.known_at or pregame_boundary,
        kinds.get(line.kind, -1), line.provider, line.book, line.id,
    ))
    return replace(selected, known_at=selected.known_at.astimezone(UTC) if selected.known_at else None,
                   home_price=_valid_price(selected.home_price), away_price=_valid_price(selected.away_price))


def _valid_price(price: float | None) -> float | None:
    return price if price is not None and math.isfinite(price) and price > 1 else None


def freeze_snapshot(candidates: Iterable[GameCandidate], cutoff: datetime,
                    lines: Mapping[str, Iterable[MarketLine]] | None = None) -> EloSnapshot:
    """Copy eligible results and one line per game into an immutable snapshot."""
    if cutoff.utcoffset() is None:
        raise ValueError("The Elo cutoff must include a time zone.")
    cutoff = cutoff.astimezone(UTC)
    games = []
    skipped = Counter()
    seen = set()
    for game in candidates:
        if game.id in seen:
            raise ValueError("Expected one canonical result per game.")
        seen.add(game.id)
        reason = _skip_reason(game, cutoff)
        if reason:
            skipped[reason] += 1
            continue
        tip = game.tip.astimezone(UTC) if game.tip is not None else None
        boundary = tip or datetime.combine(game.day, time.min, PACIFIC)
        line = _select_line(lines.get(game.id, ()) if lines else (), boundary)
        games.append(FrozenGame(game.id, game.season, game.day, tip, game.home_id, game.away_id,
                                game.home_score, game.away_score, game.neutral, line))
    games.sort(key=lambda game: (game.season, game.day, game.tip is not None, game.tip, game.id))
    # Only eligible inputs affect the fingerprint. Coverage and the snapshot
    # cutoff are reported separately, so an unchanged dataset stays comparable.
    payload = json.dumps([asdict(game) for game in games], default=lambda value: value.isoformat(),
                         sort_keys=True, separators=(",", ":"), allow_nan=False)
    return EloSnapshot(cutoff, tuple(games), tuple(sorted(skipped.items())),
                       sha256(payload.encode()).hexdigest())


def result_fingerprint(games: Iterable[FrozenGame]) -> str:
    """Compare rating inputs independently of coverage and market evidence."""
    digest = sha256()
    for game in games:
        result = (game.id, game.season, game.day, game.tip, game.home_id, game.away_id,
                  game.home_score, game.away_score, game.neutral)
        digest.update(json.dumps(result, default=lambda value: value.isoformat()).encode())
        digest.update(b"\n")
    return digest.hexdigest()


def home_rating_difference(home: float, away: float, neutral: bool | None,
                           parameters: EloParameters) -> float:
    return home - away + (0 if neutral is True else parameters.home_advantage)


def carry_rating(rating: float, carry: float, seasons: int) -> float:
    return INITIAL_RATING + carry ** seasons * (rating - INITIAL_RATING)


def home_win_probability(difference: float) -> float:
    odds = 10 ** (-abs(difference) / 400)
    return (1 if difference >= 0 else odds) / (1 + odds)


def rating_delta(difference: float, margin: int, k: float, *, use_mov: bool = True) -> float:
    weight = min(2, max(0.5, math.log1p(abs(margin)) / math.log(11))) if use_mov else 1
    return k * weight * ((margin > 0) - home_win_probability(difference))


@dataclass(frozen=True)
class Pregame:
    game: FrozenGame
    difference: float
    home_win: float


def _day_key(game: FrozenGame):
    return game.season, game.day


def replay(snapshot: EloSnapshot, parameters: EloParameters = EloParameters(), *,
           use_mov: bool = True) -> tuple[tuple[Pregame, ...], dict[str, float]]:
    ratings = {}
    pregame = []
    previous_season = None
    for (season, _), day_games in groupby(snapshot.games, key=_day_key):
        if previous_season is not None and season != previous_season:
            ratings = {team: carry_rating(value, parameters.carry, season - previous_season)
                       for team, value in ratings.items()}
        previous_season = season
        day = tuple(day_games)
        if day[0].tip is None:
            batches = (day,)
        else:
            batches = (group for _, group in groupby(day, key=lambda game: game.tip))
        for batch in batches:
            deltas = defaultdict(list)
            for game in batch:
                home = ratings.get(game.home_id, INITIAL_RATING)
                away = ratings.get(game.away_id, INITIAL_RATING)
                difference = home_rating_difference(home, away, game.neutral, parameters)
                pregame.append(Pregame(game, difference, home_win_probability(difference)))
                delta = rating_delta(difference, game.margin, parameters.k, use_mov=use_mov)
                deltas[game.home_id].append(delta)
                deltas[game.away_id].append(-delta)
            for team, changes in deltas.items():
                ratings[team] = ratings.get(team, INITIAL_RATING) + math.fsum(changes)
    return tuple(pregame), ratings


@dataclass(frozen=True)
class Calibration:
    intercept: float
    slope: float
    residual_sd: float

    def mean_margin(self, difference: float) -> float:
        return self.intercept + self.slope * difference


def fit_calibration(training: tuple[Pregame, ...], calibration: tuple[Pregame, ...]) -> Calibration:
    if len(training) < 2 or len(calibration) < 2:
        raise EloDataError("Import more eligible finals. Training and calibration each need two games.")
    x_mean = math.fsum(row.difference for row in training) / len(training)
    y_mean = math.fsum(row.game.margin for row in training) / len(training)
    variance = math.fsum((row.difference - x_mean) ** 2 for row in training)
    covariance = math.fsum((row.difference - x_mean) * (row.game.margin - y_mean) for row in training)
    slope = covariance / variance if variance else 0.0
    intercept = y_mean - slope * x_mean
    # Normal errors are centered on the frozen training fit. The calibration
    # residual RMS estimates scale and includes any held-out bias in that fit.
    residual_sd = math.sqrt(math.fsum(
        (row.game.margin - (intercept + slope * row.difference)) ** 2 for row in calibration
    ) / len(calibration))
    if not math.isfinite(residual_sd) or residual_sd <= 1e-9:
        raise EloDataError("Calibration residuals are degenerate. Import more varied eligible finals.")
    return Calibration(intercept, slope, residual_sd)


@dataclass(frozen=True)
class SpreadProbabilities:
    home: float
    away: float
    push: float
    home_decisive: float

    @property
    def away_decisive(self) -> float:
        return 1 - self.home_decisive


def spread_probabilities(mean: float, residual_sd: float, home_spread: float) -> SpreadProbabilities:
    if residual_sd <= 0 or not all(math.isfinite(v) for v in (mean, residual_sd, home_spread)):
        raise ValueError("Spread probabilities require finite inputs and positive residual scale.")
    threshold = -home_spread
    integer_line = threshold == math.floor(threshold)
    upper = threshold + 0.5 if integer_line else math.floor(threshold) + 0.5
    lower = threshold - 0.5 if integer_line else upper
    scale = math.sqrt(2) * residual_sd
    home = math.erfc((upper - mean) / scale) / 2
    away = math.erfc((mean - lower) / scale) / 2
    if not integer_line:
        return SpreadProbabilities(home, away, 0.0, home)
    decisive = home + away
    # Both tails can underflow when almost all mass lies in the push interval.
    conditional = home / decisive if decisive else (1.0 if mean > threshold else
                                                     0.0 if mean < threshold else 0.5)
    return SpreadProbabilities(home, away, max(0.0, 1 - decisive), conditional)
