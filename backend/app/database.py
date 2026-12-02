"""Lazy SQLAlchemy connectivity; no domain schema is created here."""

import logging
from collections.abc import Iterator
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from alembic.util.exc import CommandError

from fastapi import HTTPException, Request
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.settings import Settings


def create_database_engine(settings: Settings) -> Engine:
    return create_engine(
        settings.database_url,
        pool_pre_ping=True,
        pool_timeout=settings.db_connect_timeout,
        connect_args={
            "connect_timeout": settings.db_connect_timeout,
            "options": "-c statement_timeout=3000 -c timezone=UTC",
        },
    )


class SchemaMismatch(RuntimeError):
    pass


def migration_head() -> str:
    config = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
    try:
        head = ScriptDirectory.from_config(config).get_current_head()
    except (CommandError, OSError) as exc:
        raise SchemaMismatch("Migration metadata unavailable. Rebuild the application.") from exc
    if not head:
        raise SchemaMismatch("Missing migration head. Rebuild the application.")
    return head


def check_database(engine: Engine) -> None:
    with engine.connect() as connection:
        expected = migration_head()
        actual = None
        if connection.scalar(text("SELECT to_regclass('alembic_version')")):
            actual = connection.execute(text("SELECT version_num FROM alembic_version")).scalars().all()
        if actual != [expected]:
            revision = ", ".join(actual) if actual and all(value.isalnum() and len(value) <= 32 for value in actual) else "missing or invalid"
            raise SchemaMismatch(f"Schema incompatible. Database revision {revision}, expected {expected}. "
                                 "Run make build with the deployment ENV_FILE.")


def get_session(request: Request) -> Iterator[Session]:
    """One session per request; roll back on errors and always release resources."""
    with Session(request.app.state.database_engine) as session:
        try:
            yield session
        except SQLAlchemyError as exc:
            cause = getattr(exc, "orig", exc)
            logging.getLogger(__name__).error(
                "Database request failed: %s %s (%s, SQLSTATE %s)", request.method,
                request.url.path, type(cause).__name__, getattr(cause, "sqlstate", None),
            )
            session.rollback()
            raise HTTPException(status_code=503, detail="Database unavailable") from None
        except Exception:
            session.rollback()
            raise
