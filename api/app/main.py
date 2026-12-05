from fastapi import FastAPI

from app.core.errors import register_error_handlers
from app.core.logging import RequestLoggingMiddleware, setup_logging
from app.routers import health, videos

setup_logging()

app = FastAPI(title="StreamForge API", version="0.2.0")
app.add_middleware(RequestLoggingMiddleware)
register_error_handlers(app)

app.include_router(health.router)
app.include_router(videos.router)
