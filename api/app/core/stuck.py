"""Stuck-job guard: a video that stays PROCESSING too long is marked FAILED.

There is no scheduler. The check runs whenever somebody reads a video (GET /videos,
GET /videos/{id}), as one atomic UPDATE, so it is cheap and safe to run often.
`updated_at` is used as "when processing last made progress" (the row is touched when
processing starts and when the probe results are saved).
"""
import logging
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.models import Rendition, Status, Video

logger = logging.getLogger("streamforge.guard")


def fail_stuck_videos(db: Session, limit_seconds: int, video_id: uuid.UUID | None = None) -> list[uuid.UUID]:
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=limit_seconds)
    stmt = update(Video).where(Video.status == Status.PROCESSING, Video.updated_at < cutoff)
    if video_id is not None:
        stmt = stmt.where(Video.id == video_id)
    message = f"Processing did not finish within {limit_seconds}s and was stopped"
    ids = list(db.execute(stmt.values(status=Status.FAILED, error=message).returning(Video.id)).scalars())
    if ids:
        db.execute(
            update(Rendition)
            .where(Rendition.video_id.in_(ids), Rendition.status != Status.READY)
            .values(status=Status.FAILED, error="Video was stopped by the stuck-job guard")
        )
    db.commit()
    for i in ids:
        logger.warning("video marked FAILED by stuck-job guard", extra={"video_id": str(i)})
    return ids
