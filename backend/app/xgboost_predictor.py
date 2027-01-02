"""Execute a native artifact using the feature schema and calibration of its pin."""

import asyncio
from datetime import UTC, datetime
import math
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.model_artifacts import MissingModelArtifact, ModelArtifactError, load_xgboost_artifact
from app.predictors import Prediction, PredictionFailure
from app.xgboost_data import load_xgboost_features
from app.xgboost_features import FeatureSchema


XGBOOST_SKIPS = frozenset({
    "xgboost_missing_inputs", "xgboost_missing_artifact", "xgboost_invalid_artifact",
    "xgboost_exact_tie", "xgboost_insufficient_calibration",
})
# Training requires three nonempty validation folds. Require at least that
# many decisive observations before reporting a conditional probability.
MIN_DECISIVE_RESIDUALS = 3


def spread_prediction(value, margin, residuals):
    markets = {}
    for selection in value.selections:
        markets.setdefault(selection.market_id, []).append(selection)
    forecasts = []
    non_tied = False
    for pair in markets.values():
        home_side = "home" if {s.side for s in pair} == {"home", "away"} else value.home_team
        home, away = sorted(pair, key=lambda selection: selection.side != home_side)
        edge = margin + float(home.line)
        if edge == 0:
            continue
        non_tied = True
        home_covers = sum(r > -edge for r in residuals)
        away_covers = sum(r < -edge for r in residuals)
        decisive = home_covers + away_covers
        if decisive >= MIN_DECISIVE_RESIDUALS:
            selected, covers = (home, home_covers) if edge > 0 else (away, away_covers)
            forecasts.append((selected, covers / decisive, edge))
    if not forecasts:
        raise PredictionFailure("xgboost_insufficient_calibration" if non_tied else "xgboost_exact_tie")
    selected, probability, edge = max(forecasts, key=lambda forecast: forecast[1])
    return Prediction(
        selection_id=selected.selection_id, confidence=round(100 * probability),
        reasoning=f"XGBoost projects a home margin of {margin:.2f} points. "
                  f"The selected spread has a {abs(edge):.2f}-point edge and "
                  f"{probability:.1%} cover probability excluding pushes.",
    )


class XGBoostPredictor:
    def __init__(self, config, engine, artifact_dir):
        self.config = config
        self.engine = engine
        self.artifact_dir = artifact_dir

    async def predict(self, value):
        return await asyncio.to_thread(self._predict, value)

    def _predict(self, value):
        import numpy as np
        from xgboost.core import XGBoostError

        config = self.config
        try:
            version_id = UUID(config["version_id"])
            checksum = config["artifact_checksum"]
            metadata = config["feature_schema"]
            schema = FeatureSchema(tuple(metadata["columns"]), metadata["version"])
            model = load_xgboost_artifact(self.artifact_dir, version_id, checksum)
            if model.n_features_in_ != len(schema.columns):
                raise ModelArtifactError("XGBoost artifact does not match the pinned schema")
        except MissingModelArtifact as exc:
            raise PredictionFailure("xgboost_missing_artifact") from exc
        except (ModelArtifactError, KeyError, ValueError, TypeError, XGBoostError) as exc:
            raise PredictionFailure("xgboost_invalid_artifact") from exc

        with Session(self.engine) as session:
            session.execute(text("SET LOCAL statement_timeout = '2min'"))
            rows = load_xgboost_features(session, start_season=1, cutoff=datetime.now(UTC),
                                         prediction_id=value.game_id)
        if not rows or rows[0].tip != value.kickoff:
            raise PredictionFailure("xgboost_missing_inputs")
        try:
            margin = float(model.predict(np.asarray([schema.align(rows[0])], dtype=np.float32))[0])
            if not math.isfinite(margin):
                raise ValueError("Nonfinite XGBoost margin")
        except (ValueError, XGBoostError) as exc:
            raise PredictionFailure("xgboost_invalid_artifact") from exc

        calibration = config.get("calibration")
        residuals = calibration.get("residuals") if isinstance(calibration, dict) else None
        if not isinstance(residuals, list) or any(
            type(r) not in (int, float) or not math.isfinite(r) for r in residuals
        ):
            residuals = ()
        return spread_prediction(value, margin, residuals)
