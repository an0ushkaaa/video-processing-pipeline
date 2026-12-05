from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import get_settings

from app.core.errors import register_error_handlers
from app.core.logging import RequestLoggingMiddleware, setup_logging
from app.routers import health, videos

setup_logging()

app = FastAPI(title="StreamForge API", version="0.2.0")
app.add_middleware(RequestLoggingMiddleware)
# Demo: allow the static web page (a different origin) to call the API.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[get_settings().cors_allowed_origin],
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type"],
    expose_headers=["X-Request-ID"],
)
register_error_handlers(app)

app.include_router(health.router)
app.include_router(videos.router)
