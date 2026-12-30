import asyncio
import os
import time
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from .config import create_device, load
from .devices import Worker, valid
from .store import DAY, Store, midnight

STATIC = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(app):
    ac = load()
    db = Store()
    app.state.worker = Worker(ac["device_id"], create_device(ac), db)
    task = asyncio.create_task(app.state.worker.run())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
        db.db.close()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=STATIC))


@app.get("/")
async def home():
    return FileResponse(STATIC / "index.html")


@app.get("/health")
async def health():
    app.state.worker.store.db.execute("SELECT 1 FROM samples LIMIT 1")
    return {"ok": True}


@app.get("/api/devices")
async def devices():
    return [app.state.worker.snapshot()]


def worker(uid):
    ac = app.state.worker
    if ac.uid != uid:
        raise HTTPException(404, "Unknown AC")
    return ac


@app.post("/api/devices/{uid}/control")
async def control(uid: str, request: Request):
    headers = request.headers
    host = headers.get("host", "")
    allowed = os.getenv("ALLOWED_HOSTS", "127.0.0.1:8080").split(",")
    if (host not in allowed or headers.getlist("host") != [host] or
            headers.getlist("origin") != [f"{request.url.scheme}://{host}"]):
        raise HTTPException(403, "Invalid origin")
    if headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "JSON required")
    ac = worker(uid)
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(400, "Invalid JSON") from None
    if not isinstance(body, dict) or len(body) != 1 or not valid(*next(iter(body.items()))):
        raise HTTPException(422, "Invalid control")
    result = await ac.exchange(next(iter(body.items())))
    if result == "off":
        raise HTTPException(409, "AC is off")
    if result != "ok":
        raise HTTPException(503 if result == "stale" else 502, result)
    return ac.snapshot()


@app.get("/api/devices/{uid}/history")
@app.get("/api/devices/{uid}/stats")
async def report(uid: str, request: Request, days: int = Query(7, ge=1, le=90),
                 hours: int | None = Query(None, ge=24, le=24),
                 start: int | None = Query(None, alias="from"),
                 to: int | None = None, calendar: bool = False):
    ac = worker(uid)
    now = int(time.time())
    if hours is not None:
        if (not request.url.path.endswith("/stats") or calendar or start is not None
                or "days" in request.query_params or to is not None):
            raise HTTPException(422, "Use hours=24 alone")
        return ac.store.stats(uid, now - DAY, now, ac.seen, hourly=True)
    end = now if to is None else to
    begin = end - days * DAY if start is None else start
    if calendar and start is None:
        begin = midnight(end) - (days - 1) * DAY
    # Today has zero elapsed seconds at exactly Shanghai midnight.
    empty_today = calendar and start is None and days == 1 and begin == end
    if not 0 <= begin <= end <= now or (begin == end and not empty_today) or end - begin > 90 * DAY:
        raise HTTPException(422, "Invalid range")
    if request.url.path.endswith("/stats"):
        return ac.store.stats(uid, begin, end, ac.seen)
    return ac.store.history(uid, begin, end)


@app.get("/api/devices/{uid}/monthly")
async def monthly(uid: str, month: str | None = Query(None, pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$")):
    ac = worker(uid)
    return ac.store.monthly(uid, month, int(time.time()), ac.seen)
