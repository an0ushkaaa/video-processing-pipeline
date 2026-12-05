from celery import Celery
from celery.signals import setup_logging as celery_setup_logging

from app.core.config import get_settings
from app.core.logging import setup_logging

_s = get_settings()

celery_app = Celery(
    "streamforge",
    broker=_s.celery_broker_url or _s.redis_url,
    backend=_s.celery_result_backend or _s.redis_url,
    include=["app.tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    task_track_started=True,
    # Ack after the task finishes, and fetch one task at a time: long encodes
    # must not be hoarded by one worker, and a crashed worker's job is redelivered.
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    worker_hijack_root_logger=False,
    # Fail fast when Redis is down instead of retrying for minutes inside a web request.
    broker_connection_timeout=3,
    broker_transport_options={"socket_connect_timeout": 3, "socket_timeout": 5},
    # The Redis result backend subscribes on send and retries 20x by default.
    result_backend_transport_options={
        "retry_policy": {"max_retries": 1, "interval_start": 0, "interval_step": 0.5, "interval_max": 1},
        "socket_connect_timeout": 3,
    },
    task_publish_retry=True,
    task_publish_retry_policy={"max_retries": 2, "interval_start": 0, "interval_step": 0.5, "interval_max": 1},
)


@celery_setup_logging.connect
def _configure_logging(**kwargs):
    # Connecting to this signal stops Celery from setting up its own logging.
    setup_logging()


def enqueue_process_video(video_id) -> None:
    """Send the job. The task id is derived from the video id, so the same video
    can never be queued twice under the same id."""
    celery_app.send_task(
        "process_video",
        args=[str(video_id)],
        task_id=f"process_video-{video_id}",
    )
