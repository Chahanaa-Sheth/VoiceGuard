"""Engine and session construction, plus the readiness probe."""

import logging
from collections.abc import Iterator

from fastapi import Request
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings

logger = logging.getLogger("voiceguard.db")


def create_db_engine(settings: Settings) -> Engine:
    """Build a synchronous engine. No connection is opened until first use."""
    return create_engine(
        settings.database_url,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout_seconds,
        pool_pre_ping=True,
        # SQLAlchemy errors normally embed the bound parameters, which here
        # would be event payloads and transcripts. Never put those in logs.
        hide_parameters=True,
        connect_args={
            "connect_timeout": settings.db_connect_timeout_seconds,
            "application_name": "voiceguard-api",
            "options": (
                f"-c statement_timeout={settings.db_statement_timeout_ms} "
                f"-c lock_timeout={settings.db_lock_timeout_ms}"
            ),
        },
    )


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)


def get_session(request: Request) -> Iterator[Session]:
    """Request-scoped session. Transactions are owned by the service layer.

    The session is only closed here (which rolls back anything uncommitted);
    committing in dependency teardown could happen after the response is sent.
    """
    factory: sessionmaker[Session] = request.app.state.session_factory
    with factory() as session:
        yield session


def check_database(engine: Engine) -> bool:
    """Real round-trip to PostgreSQL. Returns False on any database error."""
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        # Log the exception class only; messages may contain connection details.
        logger.warning("database readiness check failed: %s", type(exc).__name__)
        return False
    return True
