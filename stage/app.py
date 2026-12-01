"""stage: the wall, the round controller, and the LaunchDarkly API client.

stage never evaluates the release flag for users. It uses the LaunchDarkly SDK only to hear that
the flag changed, then reads the release through the REST API.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import (
    Cookie,
    FastAPI,
    Header,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from shop.logging_setup import configure_logging
from stage.config import Settings
from stage.hub import WallHub
from stage.ld_api import LDApi
from stage.links import ld_monitoring_url, nr_query_url, nr_traces_url
from stage.nr_api import NewRelic, NewRelicError, NewRelicPanel
from stage.phones import COOKIE_NAME, SESSION_TTL_SECONDS, Phones, qr_svg
from stage.registry import RoundTracker, UserRegistry
from stage.replay import Recorder
from stage.rounds import RoundBusy, RoundController, RoundError

log = logging.getLogger("stage")
HERE = Path(__file__).resolve().parent
BRAND_FILES = {"launchdarkly": "launchdarkly.svg", "newrelic": "newrelic.svg"}


class StartReplay(BaseModel):
    id: str | None = None


class StartRound(BaseModel):
    failure: str = "none"
    severity: int = 0
    initials: str = ""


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
    shop_order: Any = None,
    nr: Any = None,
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
        phones = Phones(
            the_store,
            max_sessions=settings.phone_max_sessions,
            order_interval=settings.phone_order_interval,
            active_seconds=settings.phone_active_seconds,
        )
        the_nr = nr or NewRelic(
            settings.nr_user_key,
            settings.nr_account_id,
            settings.nr_app_name,
            settings.ld_flag_key,
            url=settings.nr_graphql_url,
        )
        panel = NewRelicPanel(
            the_nr, settings.nr_panel_window_seconds, settings.nr_panel_interval_seconds
        )
        recorder = Recorder(settings.recordings_dir)
        hub = WallHub(registry, tracker, controller, phones, panel, recorder)
        app.state.recorder = recorder
        app.state.nr = the_nr
        app.state.panel = panel
        app.state.controller = controller
        app.state.hub = hub
        app.state.phones = phones
        shop_client = None
        if shop_order is None:
            shop_client = httpx.AsyncClient(base_url=settings.shop_url, timeout=8.0)

            async def call_shop(user_key: str) -> tuple[int, dict[str, Any] | None]:
                resp = await shop_client.post(
                    "/api/checkout", json={"user": user_key, "phone": True}
                )
                try:
                    return resp.status_code, resp.json()
                except ValueError:
                    return resp.status_code, None

            app.state.shop_order = call_shop
        else:
            app.state.shop_order = shop_order
        if background:
            await controller.load()
            tasks.append(asyncio.create_task(hub.run_ticker()))
            tasks.append(asyncio.create_task(hub.run_phone_ticker()))
            tasks.append(asyncio.create_task(panel.run()))
            tasks.append(asyncio.create_task(controller.run_watchdog()))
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
            if shop_client is not None:
                await shop_client.aclose()
            if nr is None:
                await the_nr.aclose()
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
        join_url = f"{settings.public_base_url}/join"
        return templates.TemplateResponse(
            request,
            "wall.html",
            {"brand": brand, "join_url": join_url, "join_display": join_url.split("://", 1)[-1]},
        )

    @app.get("/qr.svg")
    async def qr() -> Response:
        svg = qr_svg(f"{settings.public_base_url}/join")
        return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "max-age=300"})

    # -- phones ----------------------------------------------------------------------------

    @app.get("/join")
    async def join(request: Request, btr_session: str | None = Cookie(default=None)) -> Response:
        phones: Phones = app.state.phones
        session = await phones.join(btr_session)
        if session is None:
            return templates.TemplateResponse(request, "full.html", {}, status_code=503)
        response = RedirectResponse("/play", status_code=303)
        response.set_cookie(
            COOKIE_NAME,
            session.token,
            max_age=SESSION_TTL_SECONDS,
            httponly=True,
            samesite="lax",
            secure=request.url.scheme == "https",
        )
        return response

    @app.get("/play", response_class=HTMLResponse)
    async def play(request: Request, btr_session: str | None = Cookie(default=None)) -> Response:
        session = await app.state.phones.get(btr_session)
        if session is None:
            return RedirectResponse("/join", status_code=303)
        return templates.TemplateResponse(
            request,
            "play.html",
            {
                "nick": session.nick,
                "round": app.state.hub.phone_round(),
                "slow_ms": settings.slow_ms,
            },
        )

    @app.post("/play/order")
    async def play_order(btr_session: str | None = Cookie(default=None)) -> JSONResponse:
        phones: Phones = app.state.phones
        hub: WallHub = app.state.hub
        session = await phones.get(btr_session)
        if session is None:
            return JSONResponse({"error": "join first"}, status_code=401)
        wait = phones.allow_order(session)
        if wait > 0:
            return JSONResponse(
                {"error": "slow down", "retry_ms": int(wait * 1000)}, status_code=429
            )
        try:
            status, body = await app.state.shop_order(session.key)
        except httpx.HTTPError:
            return JSONResponse({"outcome": "offline", "round": hub.phone_round()}, status_code=502)
        body = body or {}
        variation = body.get("variation") or hub.last_variation.get(session.key) or "v1"
        duration_ms = body.get("duration_ms")
        if status >= 500:
            outcome = "failed"
        elif isinstance(duration_ms, int | float) and duration_ms >= settings.slow_ms:
            outcome = "slow"
        else:
            outcome = "fast"
        return JSONResponse(
            {
                "outcome": outcome,
                "variation": variation,
                "duration_ms": duration_ms,
                "round": hub.phone_round(),
            }
        )

    @app.websocket("/ws/play")
    async def ws_play(ws: WebSocket) -> None:
        hub: WallHub = app.state.hub
        session = await app.state.phones.get(ws.cookies.get(COOKIE_NAME))
        if session is None:
            await ws.close(code=1008)
            return
        if not await hub.connect_phone(ws):
            return
        try:
            while True:
                await ws.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            hub.phone_sockets.discard(ws)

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

    @app.get("/console", response_class=HTMLResponse)
    async def console(request: Request) -> HTMLResponse:
        # The page itself holds nothing secret. Every action it takes needs the PIN.
        return templates.TemplateResponse(request, "console.html", {})

    @app.get("/admin/state")
    async def admin_state(x_console_pin: str | None = Header(default=None)) -> dict[str, Any]:
        require_pin(x_console_pin)
        hub: WallHub = app.state.hub
        controller: RoundController = app.state.controller
        return {
            "round": controller.public(),
            "leaderboard": controller.leaderboard,
            "rounds_finished": controller.rounds_finished,
            "failure_active": await controller.store.failure_active(),
            "replay": {
                "active": hub.replaying,
                "playing": hub.player.badge(),
                "recordings": app.state.recorder.list()[:6],
            },
            "users": len(registry),
            "events_seen": hub.events_seen,
            "walls": len(hub.sockets),
            "phones_active": app.state.phones.active_count(),
            "phone_sockets": len(hub.phone_sockets),
        }

    @app.post("/admin/round/start")
    async def admin_start(
        body: StartRound, x_console_pin: str | None = Header(default=None)
    ) -> JSONResponse:
        require_pin(x_console_pin)
        controller: RoundController = app.state.controller
        if app.state.hub.replaying:
            return JSONResponse({"error": "A recorded run is playing"}, status_code=409)
        try:
            await controller.start(body.failure, body.severity, body.initials)
        except RoundBusy as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        except RoundError as exc:
            return JSONResponse({"error": str(exc), "detail": exc.detail}, status_code=400)
        return JSONResponse({"round": controller.public()}, status_code=201)

    @app.post("/admin/round/arm")
    async def admin_arm(
        body: StartRound, x_console_pin: str | None = Header(default=None)
    ) -> JSONResponse:
        """The console's path: countdown first, then the release starts."""
        require_pin(x_console_pin)
        controller: RoundController = app.state.controller
        if app.state.hub.replaying:
            return JSONResponse({"error": "A recorded run is playing"}, status_code=409)
        try:
            await controller.arm(body.failure, body.severity, body.initials)
        except RoundBusy as exc:
            return JSONResponse({"error": str(exc)}, status_code=409)
        except RoundError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse({"round": controller.public()}, status_code=201)

    @app.get("/admin/links")
    async def admin_links(x_console_pin: str | None = Header(default=None)) -> dict[str, Any]:
        """Deep links for the operator. The New Relic ones cover the latest round's window."""
        require_pin(x_console_pin)
        the_nr: NewRelic = app.state.nr
        state = app.state.controller.state
        now_ms = int(time.time() * 1000)
        begin = (state.started_at_ms or now_ms - 10 * 60 * 1000) - 30_000
        end = (state.ended_at_ms or now_ms) + 90_000
        links: dict[str, Any] = {
            "launchdarkly_monitoring": ld_monitoring_url(
                settings.ld_api_base,
                settings.ld_project_key,
                settings.ld_flag_key,
                settings.ld_env_key,
            ),
            "newrelic_traces": None,
            "newrelic_query": None,
            "window": {"begin_ms": begin, "end_ms": end, "round_id": state.round_id},
        }
        if the_nr.configured:
            links["newrelic_query"] = nr_query_url(
                the_nr.account_id, the_nr.panel_query(since_ms=begin, until_ms=end)
            )
            try:
                guid = await the_nr.entity_guid()
            except (NewRelicError, httpx.HTTPError):
                guid = None
            if guid:
                links["newrelic_traces"] = nr_traces_url(the_nr.account_id, guid, begin, end)
        return links

    @app.get("/admin/newrelic")
    async def admin_newrelic(
        since_ms: int, until_ms: int, x_console_pin: str | None = Header(default=None)
    ) -> JSONResponse:
        """The panel's query for a fixed window, to compare against New Relic's own UI."""
        require_pin(x_console_pin)
        the_nr: NewRelic = app.state.nr
        nrql = the_nr.panel_query(since_ms=since_ms, until_ms=until_ms)
        try:
            rows = await the_nr.panel(since_ms=since_ms, until_ms=until_ms)
        except (NewRelicError, httpx.HTTPError) as exc:
            return JSONResponse({"error": str(exc), "nrql": nrql}, status_code=502)
        return JSONResponse(
            {"rows": rows, "nrql": nrql, "open_in_newrelic": nr_query_url(the_nr.account_id, nrql)}
        )

    @app.post("/admin/replay/start")
    async def admin_replay_start(
        body: StartReplay, x_console_pin: str | None = Header(default=None)
    ) -> JSONResponse:
        """Play a recorded round on the wall. Touches nothing outside stage."""
        require_pin(x_console_pin)
        hub: WallHub = app.state.hub
        if hub.replaying:
            return JSONResponse({"error": "A recorded run is already playing"}, status_code=409)
        if app.state.controller.state.phase != "IDLE":
            return JSONResponse({"error": "Wait for the round to finish"}, status_code=409)
        recording = await asyncio.to_thread(app.state.recorder.load, body.id)
        if recording is None:
            return JSONResponse({"error": "No recorded run is available yet"}, status_code=404)
        await hub.start_replay(recording)
        return JSONResponse({"replay": hub.player.badge()}, status_code=201)

    @app.post("/admin/replay/stop")
    async def admin_replay_stop(x_console_pin: str | None = Header(default=None)) -> dict[str, Any]:
        require_pin(x_console_pin)
        await app.state.hub.stop_replay()
        return {"replay": None}

    @app.post("/admin/leaderboard/clear")
    async def admin_clear_board(x_console_pin: str | None = Header(default=None)) -> dict[str, Any]:
        require_pin(x_console_pin)
        await app.state.controller.clear_leaderboard()
        return {"leaderboard": []}

    @app.post("/admin/round/reset")
    async def admin_reset(x_console_pin: str | None = Header(default=None)) -> dict[str, Any]:
        require_pin(x_console_pin)
        await app.state.controller.reset()
        return {"round": app.state.controller.public()}

    @app.post("/admin/round/abort")
    async def admin_abort(x_console_pin: str | None = Header(default=None)) -> dict[str, Any]:
        require_pin(x_console_pin)
        await app.state.controller.abort()
        return {"round": app.state.controller.public()}

    return app


configure_logging()
logging.getLogger("httpx").setLevel(logging.WARNING)
app = create_app()
