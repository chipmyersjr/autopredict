"""Durable native model artifacts keyed by immutable strategy version IDs."""

import os
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING
from uuid import UUID

if TYPE_CHECKING:
    from xgboost import XGBRegressor


class ModelArtifactError(RuntimeError):
    pass


class MissingModelArtifact(ModelArtifactError):
    pass


def write_xgboost_artifact(root: Path, version_id: UUID, model: "XGBRegressor") -> str:
    """Publish the native model atomically and return its SHA-256 checksum."""
    return _write_artifact(root, version_id, model.save_model)


def write_xgboost_bytes(root: Path, version_id: UUID, data: bytes) -> str:
    return _write_artifact(root, version_id, lambda pending: pending.write_bytes(data))


def _write_artifact(root, version_id, save):
    root.mkdir(parents=True, exist_ok=True)
    destination = root / f"{version_id}.ubj"
    with TemporaryDirectory(dir=root, prefix=f".{version_id}-") as temporary:
        pending = Path(temporary) / destination.name
        save(pending)
        with pending.open("rb+") as source:
            checksum = sha256(source.read()).hexdigest()
            os.fsync(source.fileno())
        # Link within the volume so readers only see full files and a retry
        # cannot overwrite an artifact belonging to an existing version.
        os.link(pending, destination)
        try:
            directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        except OSError:
            destination.unlink()
            raise
    return checksum


def load_xgboost_artifact(root: Path, version_id: UUID, checksum: str) -> "XGBRegressor":
    try:
        data = bytearray((root / f"{version_id}.ubj").read_bytes())
    except FileNotFoundError as exc:
        raise MissingModelArtifact("XGBoost artifact is missing") from exc
    except OSError as exc:
        raise ModelArtifactError("XGBoost artifact is unreadable") from exc
    if sha256(data).hexdigest() != checksum:
        raise ModelArtifactError("XGBoost artifact checksum mismatch")

    from xgboost import XGBRegressor
    from xgboost.core import XGBoostError

    model = XGBRegressor(device="cpu", n_jobs=1)
    try:
        model.load_model(data)
    except (XGBoostError, ValueError, TypeError) as exc:
        raise ModelArtifactError("XGBoost artifact is incompatible") from exc
    return model
