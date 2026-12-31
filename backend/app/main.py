"""BackCheck FastAPI application factory."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app import __version__
from app.api.routes import router as api_router
from app.box import BoxClient, BoxGatewayClient, LocalBoxClient
from app.config import Settings, get_settings
from app.fixtures import seed_local_box, verify_public_demo_fixtures
from app.orchestrator import Orchestrator
from app.profiles import ProfileRegistry
from app.runtime import LocalRuntime, RecoveryRuntime, SpritesRuntime
from app.security import demo_limiter
from app.state import AppState
from app.store import RunStore

logger = logging.getLogger("backcheck")


def build_box(settings: Settings) -> BoxClient:
    if settings.resolved_mode == "local":
        return LocalBoxClient(settings.backcheck_local_box_dir, settings)
    return BoxGatewayClient(settings)


def build_runtime(settings: Settings) -> RecoveryRuntime:
    if settings.resolved_mode == "local":
        return LocalRuntime(settings)
    return SpritesRuntime(settings)


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved = settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if (
            resolved.backcheck_public_demo
            and resolved.resolved_mode == "local"
            and resolved.sprites_management_token is not None
        ):
            raise RuntimeError("A local public demo must not have Sprite credentials configured.")
        if (
            resolved.backcheck_public_demo
            or resolved.resolved_mode == "sprite"
            or resolved.app_env == "production"
        ) and (
            resolved.backcheck_api_token is None
            or not resolved.backcheck_api_token.get_secret_value()
        ):
            raise RuntimeError("A public, Sprite, or production API requires BACKCHECK_API_TOKEN.")
        resolved.ensure_data_dirs()
        registry = ProfileRegistry(resolved.profiles_dir)
        store = RunStore(resolved.backcheck_state_db)
        store.initialize()
        if resolved.backcheck_public_demo:
            store.activate_public_demo()
            if resolved.resolved_mode == "local":
                verify_public_demo_fixtures(resolved.backcheck_local_box_dir, resolved)
        elif resolved.resolved_mode == "local" and resolved.backcheck_auto_seed_local:
            seed_local_box(resolved.backcheck_local_box_dir, resolved)
        interrupted = store.recover_interrupted_runs()
        if interrupted:
            logger.warning(
                "Marked %d interrupted run(s) as INCOMPLETE after restart", len(interrupted)
            )
        box = build_box(resolved)
        runtime = build_runtime(resolved)
        orchestrator = Orchestrator(
            settings=resolved,
            store=store,
            box=box,
            runtime=runtime,
            registry=registry,
        )
        app.state.backcheck = AppState(
            settings=resolved,
            registry=registry,
            store=store,
            box=box,
            runtime=runtime,
            orchestrator=orchestrator,
        )
        logger.info("BackCheck %s started in %s runtime mode", __version__, resolved.resolved_mode)
        try:
            yield
        finally:
            await orchestrator.aclose()
            await box.aclose()
            await runtime.aclose()

    app = FastAPI(
        title="BackCheck API",
        version=__version__,
        description=(
            "Recovery verification for SQLite backups: fetch from Box, restore in a "
            "disposable Fly.io Sprite, check deterministically, and return a receipt."
        ),
        lifespan=lifespan,
    )
    app.state.public_demo_limiter = (
        demo_limiter(resolved) if resolved.backcheck_public_demo else None
    )

    @app.middleware("http")
    async def limit_public_demo_requests(request, call_next):
        limiter = request.app.state.public_demo_limiter
        if limiter is None or not request.url.path.startswith("/api/"):
            return await call_next(request)
        retry_after = await limiter.check(request)
        if retry_after is not None:
            return JSONResponse(
                status_code=429,
                content={"detail": "The demo request limit was reached. Try again shortly."},
                headers={"Retry-After": str(retry_after)},
            )
        return await call_next(request)

    app.include_router(api_router)

    @app.get("/health", tags=["health"])
    async def health() -> dict[str, str]:
        return {"status": "ok", "service": "backcheck-api"}

    return app


app = create_app()
