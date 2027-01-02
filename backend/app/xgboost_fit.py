"""Chronological, CPU-only model fitting on a frozen feature snapshot."""

from dataclasses import asdict, dataclass
from itertools import groupby
import math
from random import Random
from statistics import median

from app.xgboost_features import FEATURE_COLUMNS, FeatureRow, FeatureSchema


class InsufficientTrainingData(ValueError):
    pass


@dataclass(frozen=True)
class FitSettings:
    seed: int = 14
    candidates: int = 20
    max_trees: int = 1000
    threads: int = 4
    patience: int = 30


def chronological_splits(rows):
    labeled = sorted((row for row in rows if row.margin is not None),
                     key=lambda row: (row.tip, row.game_id))
    days = [tuple(group) for _, group in groupby(labeled, key=lambda row: row.day)]
    test_count = 0
    boundary = len(days)
    while test_count < math.ceil(len(labeled) * 0.15):
        boundary -= 1
        test_count += len(days[boundary])
    if not test_count or boundary < 4:
        raise InsufficientTrainingData

    def flatten(groups):
        return tuple(row for group in groups for row in group)

    def known(rows, tip):
        return tuple(row for row in rows if row.result_available_at is None or row.result_available_at < tip)

    test = flatten(days[boundary:])
    folds = []
    for fold in range(1, 4):
        start, end = boundary * fold // 4, boundary * (fold + 1) // 4
        validation = known(flatten(days[start:end]), test[0].tip)
        fit = known(flatten(days[:start]), days[start][0].tip)
        if not fit or not validation:
            raise InsufficientTrainingData
        folds.append((fit, validation))
    return folds, known(flatten(days[:boundary]), test[0].tip), test


def candidate_parameters(settings):
    rng = Random(settings.seed)
    grid = [(depth, rate, weight, sample, columns)
            for depth in (2, 3, 4, 6)
            for rate in (0.02, 0.05, 0.1)
            for weight in (1, 4, 8)
            for sample in (0.8, 1.0)
            for columns in (0.8, 1.0)]
    for depth, rate, weight, sample, columns in rng.sample(grid, settings.candidates):
        yield dict(max_depth=depth, learning_rate=rate, min_child_weight=weight,
                   subsample=sample, colsample_bytree=columns)


def fit_model(rows: tuple[FeatureRow, ...], settings: FitSettings):
    folds, pretest, test = chronological_splits(rows)

    import numpy as np
    from xgboost import XGBRegressor, __version__

    def matrix(samples, schema):
        return np.asarray([schema.align(row) for row in samples], dtype=np.float32)

    def margins(samples):
        return np.asarray([row.margin for row in samples], dtype=np.float32)

    prepared = []
    for fit, validation in folds:
        schema = FeatureSchema.fit(fit)
        prepared.append((matrix(fit, schema), margins(fit), matrix(validation, schema), margins(validation)))

    common = dict(objective="reg:squarederror", device="cpu", tree_method="hist", eval_metric="mae",
                  n_jobs=settings.threads, random_state=settings.seed)
    best_mae = math.inf
    for candidate in candidate_parameters(settings):
        residuals, trees = [], []
        for fit_x, fit_y, val_x, val_y in prepared:
            model = XGBRegressor(**common, **candidate, n_estimators=settings.max_trees,
                                 early_stopping_rounds=settings.patience)
            model.fit(fit_x, fit_y, eval_set=[(val_x, val_y)], verbose=False)
            residuals.extend((val_y - model.predict(val_x)).tolist())
            trees.append(model.best_iteration + 1)
        mae = math.fsum(map(abs, residuals)) / len(residuals)
        if mae < best_mae:
            best_mae, best_candidate, best_residuals, best_trees = mae, candidate, residuals, trees
    if not math.isfinite(best_mae):
        raise ValueError("Nonfinite validation MAE")

    schema = FeatureSchema.fit(pretest)
    parameters = {**common, **best_candidate, "n_estimators": int(median(best_trees))}
    model = XGBRegressor(**parameters)
    model.fit(matrix(pretest, schema), margins(pretest))
    test_mae = float(np.mean(np.abs(margins(test) - model.predict(matrix(test, schema))), dtype=np.float64))
    if not math.isfinite(test_mae):
        raise ValueError("Nonfinite test MAE")

    report = {
        "code_version": schema.version,
        "feature_schema": asdict(schema),
        "package_version": __version__,
        "seed": settings.seed,
        "parameters": parameters,
        "tuning": asdict(settings),
        "splits": {
            "training": {"games": len(pretest)},
            "validation": {"games": len(best_residuals)},
            "test": {"games": len(test)},
            "folds": [{"training_games": len(fit), "validation_games": len(val), "best_trees": trees}
                      for (fit, val), trees in zip(folds, best_trees)],
        },
        "metrics": {"validation_mae": best_mae, "test_mae": test_mae},
        "calibration": {"residuals": best_residuals},
        "coverage": {
            "games": sum(row.margin is not None for row in rows),
            "missing_features": {name: sum(not math.isfinite(row.values[i]) for row in rows)
                                 for i, name in enumerate(FEATURE_COLUMNS)},
        },
    }
    return model, report
