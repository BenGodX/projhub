import asyncio
import secrets
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.api import actions, git, trash
from app.api.monitor import router
from app.config import PACKAGE, load_settings
from app.db import connect, initialize
from app.engines.github_sync import check_all
from app.engines.job_runner import Runner
from app.store import scan


async def schedule(state):
    # Preserve existing inventories across restarts. Only new libraries need a first scan.
    with connect(state.cfg.db) as c:
        populated = c.execute("SELECT 1 FROM toolchain_snapshots LIMIT 1").fetchone()
    if populated:
        await asyncio.sleep(state.cfg.interval_hours * 3600)
    while True:
        state.runner.submit("scan", None, {"scheduled": True}, lambda log: scan(state.cfg, None, log))
        if state.cfg.github_check:
            state.runner.submit(
                "github/check", None, {"scheduled": True}, lambda log: check_all(state, log)
            )
        await asyncio.sleep(state.cfg.interval_hours * 3600)


def create_app(cfg=None, *, scheduled=False):
    cfg = cfg or load_settings()

    @asynccontextmanager
    async def lifespan(app):
        initialize(cfg.db)
        app.state.runner = Runner(cfg)
        timer = asyncio.create_task(schedule(app.state)) if scheduled and cfg.roots else None
        try:
            yield
        finally:
            if timer:
                timer.cancel()
                await asyncio.gather(timer, return_exceptions=True)
            await asyncio.to_thread(app.state.runner.close)

    web = FastAPI(title="ProjHub", lifespan=lifespan, docs_url=None, redoc_url=None)
    web.state.cfg = cfg
    web.state.approvals = actions.Approvals()
    web.state.github = {"connected": False, "login": None, "remaining": None}
    token = secrets.token_urlsafe(32)
    hosts = {f"127.0.0.1:{cfg.port}", f"localhost:{cfg.port}"}

    @web.middleware("http")
    async def protect(request: Request, call_next):
        host = request.headers.get("host")
        origin = request.headers.get("origin")
        if host not in hosts or (origin and origin != f"http://{host}"):
            return JSONResponse({"detail": "请求来源无效"}, 403)
        if request.method not in ("GET", "HEAD") and (
            origin != f"http://{host}"
            or not secrets.compare_digest(
                request.headers.get("x-projhub-token", "").encode(), token.encode()
            )
        ):
            return JSONResponse({"detail": "请刷新页面后重试"}, 403)
        response = await call_next(request)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Frame-Options": "DENY",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
            }
        )
        return response

    @web.get("/api/health")
    def health():
        with connect(cfg.db) as c:
            return {"status": "ok", "database": c.execute("PRAGMA journal_mode").fetchone()[0]}

    web.include_router(router)
    web.include_router(actions.router)
    web.include_router(git.router)
    web.include_router(trash.router)
    templates = Jinja2Templates(directory=PACKAGE / "web/templates")
    web.mount("/static", StaticFiles(directory=PACKAGE / "web/static"), name="static")

    @web.get("/")
    @web.get("/projects")
    @web.get("/sync")
    @web.get("/toolchains")
    @web.get("/jobs")
    @web.get("/trash")
    def index(request: Request):
        return templates.TemplateResponse(request=request, name="index.html", context={"token": token})

    return web


app = create_app(scheduled=True)
