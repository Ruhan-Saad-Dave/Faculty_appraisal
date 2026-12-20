from fastapi import FastAPI, Request, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
from sqlalchemy.exc import SQLAlchemyError
import logging
import time
import os
import traceback
import pathlib
from contextlib import asynccontextmanager
from .api.v1 import router as api_v1_router
from .setup.admin_views import create_admin
from .setup.errors import AppError
from .setup.activity_logger import log_security_event

# Configure Logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

@asynccontextmanager
async def lifespan(app: FastAPI):
    # 1. Run Flyway-style automatic database schema migrations on startup
    try:
        from .setup.database import run_auto_migrations
        await run_auto_migrations()
    except Exception as e:
        logger.error(f"Error running auto migrations during lifespan startup: {e}", exc_info=True)

    # 2. Run DB cleanup and deduplication on startup
    try:
        from .setup.db_cleanup import run_db_cleanup
        await run_db_cleanup()
    except Exception as e:
        logger.error(f"Error running db cleanup during lifespan startup: {e}")
    yield

_is_prod_env = (
    os.getenv("ENVIRONMENT", "").lower() == "production"
    or os.getenv("ENV", "").lower() == "production"
)

app = FastAPI(
    title="Faculty Appraisal API",
    description="Final Backend API for Faculty Appraisal System",
    version="2.0.0",
    lifespan=lifespan,
    docs_url=None if _is_prod_env else "/docs",
    redoc_url=None if _is_prod_env else "/redoc",
    openapi_url=None if _is_prod_env else "/openapi.json",
)

# Ensure local storage directory exists when local storage is enabled.
# Uploaded files are served exclusively via /api/v1/upload/view/{path} which
# enforces path containment, X-Content-Type-Options: nosniff, and safe downloads.
local_storage_dir = os.getenv("LOCAL_STORAGE_DIR", "./uploads")
if os.getenv("USE_LOCAL_STORAGE", "false").replace('"', '').replace("'", "").lower() == "true":
    os.makedirs(local_storage_dir, exist_ok=True)

# CORS Configuration
ALLOWED_ORIGINS = [
    "http://localhost:5173",
    "http://localhost:3000",
    "http://localhost:8000",
    "http://localhost:5174",
    "http://127.0.0.1:3000",
    "http://127.0.0.1:8000",
    "http://pbas.dypiu.ac.in",
    "https://pbas.dypiu.ac.in",
    "http://pbas.dypiu.ac.in:3000",
    "https://pbas.dypiu.ac.in:3000",
    "https://facultyappraisal-495011.web.app",
    "https://faculty-appraisal-frontend-376777978967.asia-south1.run.app",
    "https://faculty-appraisal-frontend-919405994318.asia-south1.run.app"
]

# Load additional origins from environment variables to support dynamic local IPs (like the 150.x.x.x public IP)
for env_var in ["FRONTEND_URL", "CORS_ALLOWED_ORIGINS"]:
    env_val = os.getenv(env_var)
    if env_val:
        for origin_uri in env_val.split(","):
            cleaned = origin_uri.strip().rstrip("/")
            if cleaned and cleaned not in ALLOWED_ORIGINS:
                ALLOWED_ORIGINS.append(cleaned)

# Trust X-Forwarded-Proto from Cloud Run's load balancer so that URL generation
# (and sqladmin's post-login redirects) use https:// instead of http://.
app.add_middleware(ProxyHeadersMiddleware, trusted_hosts="*")

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Process-Time"],
)

# SessionMiddleware is required by sqladmin for its /admin web UI login flow.
_is_production = os.getenv("ENVIRONMENT", "development").lower() == "production"
_session_secret = os.getenv("JWT_SECRET_KEY")
if not _session_secret:
    if _is_production:
        raise RuntimeError("CRITICAL: JWT_SECRET_KEY environment variable must be set in production!")
    _session_secret = "dev-insecure-session-secret"

app.add_middleware(
    SessionMiddleware,
    secret_key=_session_secret,
    https_only=_is_production,
)

def _cors_headers(request: Request) -> dict:
    """Return CORS headers for the request's origin, if it is allowed."""
    origin = request.headers.get("origin", "")
    if origin in ALLOWED_ORIGINS:
        return {"Access-Control-Allow-Origin": origin, "Access-Control-Allow-Credentials": "true"}
    return {}

# Logging & Latency Middleware
@app.middleware("http")
async def log_requests(request: Request, call_next):
    start_time = time.time()
    logger.info(f"Incoming request: {request.method} {request.url.path}")
    
    try:
        response = await call_next(request)
        process_time = time.time() - start_time
        logger.info(f"Request {request.method} {request.url.path} completed in {process_time:.4f}s")
        response.headers["X-Process-Time"] = str(process_time)
        # Prevent browsers, shared campus proxies, or CDNs from caching confidential PBAS API/upload responses
        req_path = request.url.path or ""
        if req_path.startswith("/api/") or req_path.startswith("/uploads/"):
            response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, private"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
            existing_vary = response.headers.get("Vary", "")
            if "authorization" not in existing_vary.lower():
                response.headers["Vary"] = f"{existing_vary}, Authorization".strip(", ")
        return response
    except Exception as e:
        # Return JSONResponse instead of re-raising — re-raising inside BaseHTTPMiddleware
        # bypasses CORSMiddleware's response wrapper, making 500 errors appear as CORS errors.
        logger.error(f"Request failed: {request.method} {request.url.path} - Error: {str(e)}")
        logger.error(traceback.format_exc())
        return JSONResponse(
            status_code=500,
            content={
                "user_message": "An unexpected error occurred. Please try again or contact support.",
                "detail": "Internal server error",
                "type": type(e).__name__,
                "path": request.url.path,
            },
            headers=_cors_headers(request),
        )

# ---------------------------------------------------------------------------
# Exception handlers
#
# Every handler emits the same two-field shape:
#   user_message  — plain-English sentence safe to display in the UI
#   detail        — technical description for the network tab / GCP logs
#
# 4xx errors (HTTPException): detail IS already user-friendly, so both fields
# carry the same text.  500s use a generic user_message and put the raw
# exception info only in detail so internal implementation details never leak.
# ---------------------------------------------------------------------------

@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    # Record server-side security events (401/403/429) centrally in activity_logs.
    # Skip /auth/login 401/403 since auth.py logs richer login_failed events directly.
    path = request.url.path or ""
    if exc.status_code in (401, 403, 429) and path.startswith("/api/") and not (
        path.endswith("/auth/login") and exc.status_code in (401, 403)
    ):
        sec_type = (
            "rate_limited" if exc.status_code == 429
            else "unauthorized" if exc.status_code == 401
            else "forbidden"
        )
        sec_title = (
            "Rate Limit Exceeded" if exc.status_code == 429
            else "Unauthorized Access Attempt" if exc.status_code == 401
            else "Forbidden Access Attempt"
        )
        detail_msg = (
            exc.detail.get("message", exc.detail.get("detail", str(exc.detail)))
            if isinstance(exc.detail, dict)
            else str(exc.detail or sec_title)
        )
        await log_security_event(
            type=sec_type,
            title=sec_title,
            detail=f"{request.method} {path} — {detail_msg}",
            meta={
                "statusCode": exc.status_code,
                "method": request.method,
                "endpoint": path,
            },
            request=request,
        )

    if isinstance(exc.detail, dict):
        msg = exc.detail.get("message", exc.detail.get("detail", "Error"))
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "user_message": msg,
                "detail": msg,
                **exc.detail,
            },
            headers={**_cors_headers(request), **(exc.headers or {})},
        )
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "user_message": exc.detail,
            "detail": exc.detail,
        },
        headers={**_cors_headers(request), **(exc.headers or {})},
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return JSONResponse(
        status_code=422,
        content={
            "user_message": "The request data is invalid. Please check the highlighted fields and try again.",
            "detail": exc.errors(),
        },
        headers=_cors_headers(request),
    )


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError):
    logger.error(
        f"AppError [{exc.status_code}] on {request.method} {request.url.path}: {exc.detail}"
    )
    if exc.status_code >= 500:
        logger.error(traceback.format_exc())
    return JSONResponse(
        status_code=exc.status_code,
        content={
            "user_message": exc.user_message,
            "detail": exc.detail,
            "path": request.url.path,
        },
        headers=_cors_headers(request),
    )


@app.exception_handler(SQLAlchemyError)
async def sqlalchemy_exception_handler(request: Request, exc: SQLAlchemyError):
    logger.error(f"Database error on {request.method} {request.url.path}: {str(exc)}")
    logger.error(traceback.format_exc())
    return JSONResponse(
        status_code=500,
        content={
            "user_message": "A database error occurred. Please try again or contact support.",
            "detail": "Internal database error",
            "type": "SQLAlchemyError",
            "path": request.url.path,
        },
        headers=_cors_headers(request),
    )


@app.exception_handler(Exception)
async def generic_exception_handler(request: Request, exc: Exception):
    logger.error(
        f"Unhandled {type(exc).__name__} on {request.method} {request.url.path}: {exc}"
    )
    logger.error(traceback.format_exc())
    return JSONResponse(
        status_code=500,
        content={
            "user_message": "An unexpected error occurred. Please try again or contact support.",
            "detail": "Internal server error",
            "type": type(exc).__name__,
            "path": request.url.path,
        },
        headers=_cors_headers(request),
    )

# Include Versioned API
app.include_router(api_v1_router, prefix="/api/v1")
app.include_router(api_v1_router, prefix="/api/v2")

# Mount sqladmin at /admin (login-protected, admin role only)
create_admin(app)

_ADMIN_DIST = pathlib.Path("admin_ui/dist")

if _ADMIN_DIST.exists():
    @app.get("/panel", include_in_schema=False)
    @app.get("/panel/{path:path}", include_in_schema=False)
    async def serve_admin_panel(path: str = ""):
        # Serve real files (assets, favicon, etc.) directly;
        # everything else returns index.html so React Router handles the path.
        # Resolve to prevent path traversal (e.g. /panel/../../etc/passwd).
        candidate = (_ADMIN_DIST / path).resolve()
        if not str(candidate).startswith(str(_ADMIN_DIST.resolve())):
            raise HTTPException(status_code=404)
        if candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(_ADMIN_DIST / "index.html")


@app.get("/")
def read_root():
    return {
        "message": "Welcome to the Faculty Appraisal API",
        "status": "online",
        "version": "2.0.0"
    }
