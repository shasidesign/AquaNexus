import logging, re, threading, time
from contextlib import asynccontextmanager
from uuid import uuid4
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import text
from .config import DEV_SECRET, get_settings
from .db import SessionLocal, init_db
from .rate_limit import SlidingWindowRateLimiter
from .routers import alerts, auth, devices, farms, mqtt_internal, ponds, organizations, sensors, forecasts, risk, notifications

log = logging.getLogger("aquasentinel")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
rate_limiter = SlidingWindowRateLimiter()


class _ApiMetrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.requests_total = 0
        self.errors_5xx = 0
        self.auth_failures = 0
        self.rate_limited = 0
        self.latency_sum = 0.0

    def record(self, status_code: int, elapsed: float, path: str) -> None:
        with self._lock:
            self.requests_total += 1
            self.latency_sum += elapsed
            if status_code >= 500:
                self.errors_5xx += 1
            if status_code == 429:
                self.rate_limited += 1
            if status_code == 401 and path.startswith("/auth"):
                self.auth_failures += 1

    def render(self) -> str:
        with self._lock:
            return "\n".join([
                "# TYPE aquanexus_api_requests_total counter",
                f"aquanexus_api_requests_total {self.requests_total}",
                "# TYPE aquanexus_api_errors_5xx_total counter",
                f"aquanexus_api_errors_5xx_total {self.errors_5xx}",
                "# TYPE aquanexus_api_auth_failures_total counter",
                f"aquanexus_api_auth_failures_total {self.auth_failures}",
                "# TYPE aquanexus_api_rate_limited_total counter",
                f"aquanexus_api_rate_limited_total {self.rate_limited}",
                "# TYPE aquanexus_api_request_duration_seconds_sum counter",
                f"aquanexus_api_request_duration_seconds_sum {self.latency_sum:.6f}",
                "",
            ])


api_metrics = _ApiMetrics()


def validate_production_settings(settings) -> None:
    if settings.environment.lower() != "production":
        return
    if settings.jwt_secret == DEV_SECRET or len(settings.jwt_secret.encode("utf-8")) < 32:
        raise RuntimeError("Production requires a JWT_SECRET of at least 32 bytes, different from the development default.")
    if len(settings.device_token_pepper.encode("utf-8")) < 32:
        raise RuntimeError("Production requires a DEVICE_TOKEN_PEPPER of at least 32 bytes.")
    if settings.device_token_pepper == settings.jwt_secret:
        raise RuntimeError("DEVICE_TOKEN_PEPPER must be different from JWT_SECRET.")
    if len(settings.mqtt_callback_secret.encode("utf-8")) < 32:
        raise RuntimeError("Production requires an MQTT_CALLBACK_SECRET of at least 32 bytes.")
    if len(settings.mqtt_worker_password.encode("utf-8")) < 32:
        raise RuntimeError("Production requires an MQTT_WORKER_PASSWORD of at least 32 bytes.")
    if not settings.mqtt_management_key or len(settings.mqtt_management_secret.encode("utf-8")) < 32:
        raise RuntimeError("Production requires a scoped MQTT management API key and secret.")
    if settings.mqtt_callback_secret in {settings.jwt_secret, settings.device_token_pepper}:
        raise RuntimeError("MQTT_CALLBACK_SECRET must be distinct from other application secrets.")
    if settings.allow_bootstrap_admin:
        raise RuntimeError("Disable ALLOW_BOOTSTRAP_ADMIN in production.")


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    validate_production_settings(settings)
    init_db()
    log.info("started (env=%s, db=%s)", settings.environment, settings.database_url.split("://")[0])
    yield

app = FastAPI(title="AquaSentinel AI", version="0.2.0", lifespan=lifespan,
              description="From Water Monitoring to Intelligent Pond Management")
app.add_middleware(CORSMiddleware, allow_origins=get_settings().web_allowed_origins,
                   allow_credentials=False, allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
                   allow_headers=["Authorization", "Content-Type"])

@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    errors = [{k: v for k, v in error.items() if k not in {"input", "ctx"}} for error in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": errors})


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    request_id = getattr(request.state, "request_id", "-")
    log.exception("Unhandled error request_id=%s method=%s path=%s", request_id, request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal server error", "request_id": request_id})


def _client_key(request: Request) -> str:
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


@app.middleware("http")
async def security_and_access_log(request: Request, call_next):
    start = time.perf_counter()
    raw_id = request.headers.get("X-Request-ID", "")
    request_id = raw_id if _REQUEST_ID_RE.fullmatch(raw_id) else uuid4().hex
    request.state.request_id = request_id

    settings = get_settings()
    path = request.url.path

    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            if int(content_length) > settings.max_request_body_bytes:
                response = JSONResponse(status_code=413, content={"detail": "Request payload too large"})
                response.headers["X-Request-ID"] = request_id
                return response
        except ValueError:
            response = JSONResponse(status_code=400, content={"detail": "Invalid Content-Length header"})
            response.headers["X-Request-ID"] = request_id
            return response

    if settings.enable_rate_limiting and request.method != "OPTIONS" and path not in {"/health", "/metrics"} and not path.startswith("/internal/mqtt"):
        client = _client_key(request)
        if path in {"/auth/login", "/auth/register"} or path.startswith("/auth/select-organization"):
            allowed, retry_after = rate_limiter.allow(
                f"auth:{client}:{path}", settings.auth_rate_limit_max_requests, settings.auth_rate_limit_window_seconds
            )
        else:
            allowed, retry_after = rate_limiter.allow(
                f"api:{client}", settings.api_rate_limit_max_requests, settings.api_rate_limit_window_seconds
            )
        if not allowed:
            api_metrics.record(429, time.perf_counter() - start, path)
            response = JSONResponse(
                status_code=429,
                content={"detail": "Too many requests. Please retry later."},
                headers={"Retry-After": str(retry_after), "X-Request-ID": request_id},
            )
            return response

    response = await call_next(request)
    elapsed = time.perf_counter() - start
    api_metrics.record(response.status_code, elapsed, path)

    response.headers["X-Request-ID"] = request_id
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "geolocation=(), microphone=(), camera=()")
    if not path.startswith(("/docs", "/redoc", "/openapi.json")):
        response.headers.setdefault("Cache-Control", "no-store")

    log.info("req=%s %s %s -> %s (%.0f ms)", request_id, request.method, path, response.status_code, elapsed * 1000)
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


@app.get("/metrics", include_in_schema=False)
def metrics():
    return PlainTextResponse(api_metrics.render(), media_type="text/plain; version=0.0.4")


for router in (auth.router, organizations.router, farms.router, ponds.router, alerts.router, devices.router, mqtt_internal.router, sensors.router, forecasts.router, risk.router, notifications.router):
    app.include_router(router)
