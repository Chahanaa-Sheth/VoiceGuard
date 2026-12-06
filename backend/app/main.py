"""VoiceGuard FastAPI application."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI, Request, Response, status
from sqlalchemy import Engine

from app.api.v1 import router as v1_router
from app.config import Settings, get_settings
from app.db.session import check_database, create_db_engine, create_session_factory
from app.errors import register_exception_handlers
from app.middleware import BodySizeLimitMiddleware
from app.policy.config import PolicyConfig, load_policy_config

router = APIRouter(tags=["ops"])


@router.get("/health")
async def health(request: Request) -> dict[str, str]:
    """Liveness: the process is up. Deliberately independent of PostgreSQL."""
    return {"status": "ok", "version": request.app.version}


@router.get("/ready")
def ready(request: Request, response: Response) -> dict[str, str]:
    """Readiness: startup finished AND a real round-trip to PostgreSQL works.

    Sync ``def`` so the blocking database call runs in the threadpool.
    """
    if not getattr(request.app.state, "ready", False) or not check_database(
        request.app.state.engine
    ):
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "not_ready"}
    return {"status": "ready"}


def create_app(
    settings: Settings | None = None,
    engine: Engine | None = None,
    policy_config: PolicyConfig | None = None,
) -> FastAPI:
    """Application factory.

    No database connection is opened here; the engine connects lazily. Schema
    migrations are never run automatically (use ``alembic upgrade head``).
    An injected ``engine`` is owned by the caller and is not disposed on shutdown.
    """
    settings = settings or get_settings()
    owns_engine = engine is None
    engine = engine or create_db_engine(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.ready = True
        yield
        app.state.ready = False
        if owns_engine:
            engine.dispose()

    app = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        debug=settings.debug,
        lifespan=lifespan,
    )
    app.state.ready = False
    app.state.settings = settings
    app.state.engine = engine
    # Invalid policy files fail fast at startup, never at evaluation time.
    app.state.policy_config = policy_config or load_policy_config(settings.policy_file)
    app.state.session_factory = create_session_factory(engine)

    register_exception_handlers(app)
    app.add_middleware(BodySizeLimitMiddleware, max_body_bytes=settings.max_request_body_bytes)
    # Unversioned probe paths for orchestrators, plus the versioned API surface.
    app.include_router(router, include_in_schema=False)
    app.include_router(router, prefix=settings.api_v1_prefix)
    app.include_router(v1_router, prefix=settings.api_v1_prefix)
    return app


app = create_app()
