"""stage: the wall, the round controller, and the LaunchDarkly API client.

stage never evaluates the release flag for users. It uses the LaunchDarkly SDK only to hear that
the flag changed, then reads the release through the REST API.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from shop.logging_setup import configure_logging
from stage.config import Settings
from stage.hub import WallHub
from stage.ld_api import LDApi
from stage.registry import RoundTracker, UserRegistry
from stage.rounds import RoundBusy, RoundController, RoundError

log = logging.getLogger("stage")
HERE = Path(__file__).resolve().parent
BRAND_FILES = {"launchdarkly": "launchdarkly.svg", "newrelic": "newrelic.svg"}


class StartRound(BaseModel):
    failure: str = "none"
    severity: int = 0


def _start_flag_listener(
    settings: Settings, controller: RoundController, loop: asyncio.AbstractEventLoop
) -> Any:
    """Wake the round watcher when LaunchDarkly pushes a change to the release flag."""
    if not settings.ld_sdk_key:
        log.warning("LD_SDK_KEY not set: relying on the safety poll for release status")
        return None
    import ldclient
    from ldclient.config import Config

    client = ldclient.LDClient(Config(settings.ld_sdk_key, send_events=False), start_wait=5)

    def on_change(change: Any) -> None:
        if getattr(change, "key", None) == settings.ld_flag_key:
            loop.call_soon_threadsafe(controller.wake.set)

    client.flag_tracker.add_listener(on_change)
    return client


def create_app(
    settings: Settings | None = None,
    *,
    ld: Any = None,
    store: Any = None,
    background: bool = True,
) -> FastAPI:
    settings = settings or Settings.from_env()
    registry = UserRegistry(settings.max_users)
    tracker = RoundTracker()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        tasks: list[asyncio.Task[Any]] = []
        sdk_client = None
        redis_client = None
        the_store = store
        if the_store is None:
            import redis.asyncio as aioredis

            from stage.store import RedisStore

            redis_client = aioredis.Redis.from_url(settings.redis_url)
            the_store = RedisStore(redis_client)
        the_ld = ld or LDApi(
            settings.ld_api_token,
            settings.ld_project_key,
            settings.ld_env_key,
            base_url=settings.ld_api_base,
        )
        controller = RoundController(the_ld, the_store, settings, tracker)
        hub = WallHub(registry, tracker, controller)
        app.state.controller = controller
        app.state.hub = hub
        if background:
            await controller.load()
            tasks.append(asyncio.create_task(hub.run_ticker()))
            if redis_client is not None:
                tasks.append(asyncio.create_task(hub.run_pump(redis_client)))
            sdk_client = await asyncio.to_thread(
                _start_flag_listener, settings, controller, asyncio.get_running_loop()
            )
        log.info("stage ready", extra={"extra_fields": {"phase": controller.state.phase}})
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            if sdk_client is not None:
                await asyncio.to_thread(sdk_client.close)
            if redis_client is not None:
                await redis_client.aclose()

    app = FastAPI(title="Break the Release stage", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")

    def require_pin(pin: str | None) -> None:
        if not settings.console_pin:
            raise HTTPException(503, "CONSOLE_PIN is not configured")
        if not pin or not hmac.compare_digest(pin, settings.console_pin):
            raise HTTPException(401, "wrong or missing PIN")

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        return {"ok": True, "phase": app.state.controller.state.phase}

    @app.get("/", response_class=HTMLResponse)
    @app.get("/wall", response_class=HTMLResponse)
    async def wall(request: Request) -> HTMLResponse:
        brand = {
            name: f"/static/brand/{file}"
            for name, file in BRAND_FILES.items()
            if (HERE / "static" / "brand" / file).exists()
        }
        return templates.TemplateResponse(request, "wall.html", {"brand": brand})

    @app.websocket("/ws/wall")
    async def ws_wall(ws: WebSocket) -> None:
        hub: WallHub = app.state.hub
        if not await hub.connect(ws):
            return
        try:
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            hub.disconnect(ws)

    @app.get("/admin/state")
    async def admin_state(x_console_pin: str | None = Header(default=None)) -> dict[str, Any]:
        require_pin(x_console_pin)
        hub: WallHub = app.state.hub
        return {
            "round": app.state.controller.public(),
            "users": len(registry),
            "events_seen": hub.events_seen,
            "walls": len(hub.sockets),
        }

    @app.post("/admin/round/start")
    async def admin_start(
        body: StartRound, x_console_pin: str | None = Header(default=None)
    ) -> JSONResponse:
        require_pin(x_console_pin)
        controller: RoundController = app.state.controller
        try:
            await controller.start(body.failure, body.severity)
        except RoundBusy as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        except RoundError as exc:
            return JSONResponse({"error": str(exc), "detail": exc.detail}, status_code=400)
        return JSONResponse({"round": controller.public()}, status_code=201)

    @app.post("/admin/round/abort")
    async def admin_abort(x_console_pin: str | None = Header(default=None)) -> dict[str, Any]:
        require_pin(x_console_pin)
        await app.state.controller.abort()
        return {"round": app.state.controller.public()}

    return app


configure_logging()
logging.getLogger("httpx").setLevel(logging.WARNING)
app = create_app()
