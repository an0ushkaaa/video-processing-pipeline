import json
import logging
import re
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar

from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger("streamforge.request")

_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")

_video_id: ContextVar[str | None] = ContextVar("video_id", default=None)


@contextmanager
def video_context(video_id):
    """Every log line written inside this block carries video_id."""
    token = _video_id.set(str(video_id))
    try:
        yield
    finally:
        _video_id.reset(token)


class _VideoIdFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if not hasattr(record, "video_id"):
            record.video_id = _video_id.get()
        if record.video_id is None and record.name.startswith("celery."):
            # Celery logs "Task process_video[process_video-<uuid>] received" outside
            # our task code, so recover the id from the task id in the message.
            m = _UUID_RE.search(record.getMessage())
            if m:
                record.video_id = m.group(0)
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "video_id": getattr(record, "video_id", None),
            "message": record.getMessage(),
        }
        if record.exc_info:
            data["exc"] = self.formatException(record.exc_info)
        return json.dumps(data)


def setup_logging() -> None:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonFormatter())
    handler.addFilter(_VideoIdFilter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    # uvicorn's own access log duplicates our request line.
    logging.getLogger("uvicorn.access").disabled = True


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        request_id = uuid.uuid4().hex[:12]
        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            ms = (time.perf_counter() - start) * 1000
            logger.exception(
                "request_id=%s %s %s -> 500 %.1fms", request_id, request.method, request.url.path, ms,
                extra={"video_id": request.scope.get("path_params", {}).get("video_id")},
            )
            raise
        ms = (time.perf_counter() - start) * 1000
        # path_params is filled in once routing has happened.
        vid = request.scope.get("path_params", {}).get("video_id")
        logger.info(
            "request_id=%s %s %s -> %s %.1fms", request_id, request.method, request.url.path, response.status_code, ms,
            extra={"video_id": str(vid) if vid else None},
        )
        response.headers["X-Request-ID"] = request_id
        return response
