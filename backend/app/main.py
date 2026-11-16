import logging
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from sqlalchemy import text

from .config import DEV_SECRET, get_settings
from .db import SessionLocal, init_db
from .routers import alerts, auth, farms, ponds

log = logging.getLogger("aquasentinel")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    if s.environment == "production" and s.jwt_secret == DEV_SECRET:
        raise RuntimeError("JWT_SECRET must be set in production")
    init_db()
    log.info("started (env=%s, db=%s)", s.environment, s.database_url.split("://")[0])
    yield


app = FastAPI(title="AquaSentinel AI", version="0.1.0", lifespan=lifespan,
              description="From Water Monitoring to Intelligent Pond Management")


@app.middleware("http")
async def access_log(request: Request, call_next):
    t = time.perf_counter()
    response = await call_next(request)
    log.info("%s %s -> %s (%.0f ms)", request.method, request.url.path, response.status_code, (time.perf_counter() - t) * 1000)
    return response


@app.get("/health", tags=["meta"])
def health():
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
        return {"status": "ok", "db": True}
    except Exception:  # noqa: BLE001
        return {"status": "degraded", "db": False}


for r in (auth.router, farms.router, ponds.router, alerts.router):
    app.include_router(r)
