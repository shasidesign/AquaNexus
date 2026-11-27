import logging, time
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from .config import DEV_SECRET, get_settings
from .db import SessionLocal, init_db
from .routers import alerts, auth, farms, ponds, organizations

log = logging.getLogger("aquasentinel")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    if settings.environment.lower() == "production":
        if settings.jwt_secret == DEV_SECRET or len(settings.jwt_secret.encode("utf-8")) < 32:
            raise RuntimeError("Production requires a JWT_SECRET of at least 32 bytes, different from the development default.")
        if settings.allow_bootstrap_admin:
            raise RuntimeError("Disable ALLOW_BOOTSTRAP_ADMIN in production.")
    init_db()
    log.info("started (env=%s, db=%s)", settings.environment, settings.database_url.split("://")[0])
    yield

app = FastAPI(title="AquaSentinel AI", version="0.2.0", lifespan=lifespan,
              description="From Water Monitoring to Intelligent Pond Management")

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    errors = [{k: v for k, v in error.items() if k not in {"input", "ctx"}} for error in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": errors})

@app.middleware("http")
async def access_log(request: Request, call_next):
    start = time.perf_counter(); response = await call_next(request)
    log.info("%s %s -> %s (%.0f ms)", request.method, request.url.path, response.status_code,
             (time.perf_counter() - start) * 1000)
    return response


@app.get("/health", tags=["meta"])
def health():
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
        return {"status": "ok", "db": True}
    except Exception:
        log.exception("Health check failed")
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", "db": False},
        )


for router in (auth.router, organizations.router, farms.router, ponds.router, alerts.router):
    app.include_router(router)
