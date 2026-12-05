import logging
import time

from app.core.celery_app import celery_app
from app.core.logging import video_context

logger = logging.getLogger("streamforge.worker")


@celery_app.task(name="process_video")
def process_video(video_id: str) -> str:
    with video_context(video_id):
        logger.info("received video_id=%s", video_id)
        time.sleep(2)  # placeholder: real work arrives in a later phase
        logger.info("finished placeholder processing")
    return video_id
