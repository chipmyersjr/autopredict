"""Point-in-time NCAA basketball inputs shared by XGBoost fit and inference."""

from bisect import insort
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
import math
from typing import Iterable, Mapping

from app.elo import (
    INITIAL_RATING, PACIFIC, EloParameters, GameCandidate, carry_rating, freeze_snapshot,
    home_rating_difference, rating_delta,
)


FEATURE_VERSION = "ncaab-xgboost-v1"
FORM_GAMES = 10
BOX_FIELDS = ("effective_fg_pct", "turnovers", "rebounds", "possessions", "offensive_efficiency")
TEAM_FIELDS = (
    "elo", "opponent_elo", "adjusted_margin", "margin", "win_rate", "points_for",
    "points_against", "rest_days", "season_games", *BOX_FIELDS,
)
FEATURE_COLUMNS = (
    "elo_difference", "neutral_site",
    *(f"{side}_{name}" for side in ("home", "away") for name in TEAM_FIELDS),
)


@dataclass(frozen=True)
class BoxScore:
    known_at: datetime | None
    values: tuple[float, ...]


@dataclass(frozen=True)
class FeatureRow:
    game_id: str
    tip: datetime
    values: tuple[float, ...]
    margin: int | None = None
    result_available_at: datetime | None = None

    @property
    def day(self):
        return self.tip.astimezone(PACIFIC).date()


@dataclass(frozen=True)
class FeatureSchema:
    """Persist version and columns with the model. Fit separately within each fold."""

    columns: tuple[str, ...]
    version: str = FEATURE_VERSION

    def __post_init__(self):
        ordered = tuple(name for name in FEATURE_COLUMNS if name in self.columns)
        if self.version != FEATURE_VERSION or not ordered or ordered != self.columns:
            raise ValueError("Unsupported XGBoost feature schema.")

    @classmethod
    def fit(cls, fit_rows: Iterable[FeatureRow]):
        present = set()
        for row in fit_rows:
            present.update(name for name, value in zip(FEATURE_COLUMNS, row.values) if math.isfinite(value))
        return cls(tuple(name for name in FEATURE_COLUMNS if name in present))

    def align(self, row: FeatureRow) -> tuple[float, ...]:
        return tuple(row.values[FEATURE_COLUMNS.index(name)] for name in self.columns)


def _mean(values):
    known = [value for value in values if math.isfinite(value)]
    return math.fsum(known) / len(known) if known else math.nan


def _valid_target(game: GameCandidate) -> bool:
    return bool(game.division_i is True and not game.conflicted and game.home_id and game.away_id
                and game.home_id != game.away_id and game.tip is not None and game.tip.utcoffset() is not None
                and game.day == game.tip.astimezone(PACIFIC).date())


@dataclass(frozen=True, order=True)
class _Form:
    played_at: datetime
    game_id: str
    scored: int = field(compare=False)
    allowed: int = field(compare=False)
    opponent_elo: float = field(compare=False)
    adjusted_margin: float = field(compare=False)


def build_feature_rows(
    candidates: Iterable[GameCandidate], *, cutoff: datetime,
    result_times: Mapping[str, datetime] | None = None,
    boxes: Mapping[tuple[str, str], BoxScore] | None = None,
    prediction_ids: Iterable[str] = (),
    parameters: EloParameters = EloParameters(),
) -> tuple[FeatureRow, ...]:
    """Replay once for labeled training rows and requested, unlabeled predictions.

    Finals with no reliable timestamp enter history on the next Pacific day.
    A known later timestamp delays the result further. Date-only finals can
    update history, but training and inference targets require exact tips.
    Prediction IDs without eligible inputs have no row.
    """
    candidates = tuple(candidates)
    snapshot = freeze_snapshot(candidates, cutoff)
    cutoff = snapshot.cutoff
    result_times = result_times or {}
    boxes = boxes or {}
    requested = set(prediction_ids)
    finals = {game.id: game for game in snapshot.games}
    events = []
    labeled = {}
    for game in candidates:
        if game.id in finals:
            played_at = finals[game.id].tip or datetime.combine(game.day, time.min, PACIFIC).astimezone(UTC)
            next_day = datetime.combine(game.day + timedelta(days=1), time.min, PACIFIC).astimezone(UTC)
            known_at = result_times.get(game.id, next_day).astimezone(UTC)
            release = max(next_day, known_at)
            if release < cutoff:
                labeled[game.id] = release
                # Timestamped results at the exact prediction time stay hidden.
                events.append((release, 2 if known_at == release and game.id in result_times else 0, game.id, game))
            events.append((played_at, 1, game.id, game))
        elif game.id in requested and _valid_target(game):
            events.append((game.tip.astimezone(UTC), 1, game.id, game))

    ratings = {}
    form = defaultdict(list)
    counts = Counter()
    pregame = {}
    rows = []

    def rating(team, season):
        value, last_season = ratings.get(team, (INITIAL_RATING, season))
        return carry_rating(value, parameters.carry, max(0, season - last_season))

    def team_features(team, season, tip, boundary):
        recent = form[team]
        rest = ((tip.astimezone(PACIFIC).date() - recent[-1].played_at.astimezone(PACIFIC).date()).days - 1
                if recent else math.nan)
        known_boxes = []
        for past in recent:
            box = boxes.get((past.game_id, team))
            if box and box.known_at is not None and box.known_at < boundary:
                known_boxes.append(box.values)
        return (
            rating(team, season), _mean(p.opponent_elo for p in recent),
            _mean(p.adjusted_margin for p in recent), _mean(p.scored - p.allowed for p in recent),
            _mean(p.scored > p.allowed for p in recent), _mean(p.scored for p in recent),
            _mean(p.allowed for p in recent), rest, float(counts[team, season]),
            *(_mean(box[i] for box in known_boxes) for i in range(len(BOX_FIELDS))),
        )

    for at, kind, game_id, game in sorted(events, key=lambda event: event[:3]):
        home, away, season = game.home_id, game.away_id, game.season
        if kind == 1:
            home_elo, away_elo = rating(home, season), rating(away, season)
            difference = home_rating_difference(home_elo, away_elo, game.neutral, parameters)
            if game_id in labeled:
                pregame[game_id] = (at, home_elo, away_elo, difference)
            if _valid_target(game) and (game_id in labeled or game_id in requested):
                boundary = min(at, cutoff)
                values = (
                    difference, math.nan if game.neutral is None else float(game.neutral),
                    *team_features(home, season, at, boundary),
                    *team_features(away, season, at, boundary),
                )
                training = game_id not in requested
                rows.append(FeatureRow(game_id, at, values,
                                       finals[game_id].margin if training else None,
                                       labeled[game_id] if training else None))
            continue

        played_at, home_elo, away_elo, difference = pregame.pop(game_id)
        final = finals[game_id]
        delta = rating_delta(difference, final.margin, parameters.k)
        # Center each team's historical margin by its opponent's pregame Elo.
        # A 25-point rating difference contributes one point to this feature.
        for team, opponent, scored, allowed, change in (
            (home, away_elo, final.home_score, final.away_score, delta),
            (away, home_elo, final.away_score, final.home_score, -delta),
        ):
            current_season = max(season, ratings.get(team, (INITIAL_RATING, season))[1])
            ratings[team] = (
                rating(team, current_season) + change * parameters.carry ** (current_season - season),
                current_season,
            )
            adjusted = scored - allowed + (opponent - INITIAL_RATING) / 25
            insort(form[team], _Form(played_at, game_id, scored, allowed, opponent, adjusted))
            if len(form[team]) > FORM_GAMES:
                form[team].pop(0)
            counts[team, season] += 1
    return tuple(rows)
