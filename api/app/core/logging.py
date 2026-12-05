import logging
import time
import uuid

from starlette.middleware.base import BaseHTTPMiddleware

logger = logging.getLogger("streamforge.request")


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        request_id = uuid.uuid4().hex[:12]
        request.state.request_id = request_id
        start = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            ms = (time.perf_counter() - start) * 1000
            logger.exception("id=%s %s %s -> 500 %.1fms", request_id, request.method, request.url.path, ms)
            raise
        ms = (time.perf_counter() - start) * 1000
        logger.info("id=%s %s %s -> %s %.1fms", request_id, request.method, request.url.path, response.status_code, ms)
        response.headers["X-Request-ID"] = request_id
        return response
