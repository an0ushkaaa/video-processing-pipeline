import logging
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, selectinload

from app.core import s3
from app.core.celery_app import enqueue_process_video
from app.core.config import get_settings
from app.core.errors import ApiError
from app.core.logging import video_context
from app.core.stuck import fail_stuck_videos
from app.db.session import get_db
from app.models import Status, Video
from app.schemas import VideoCreate, VideoCreated, VideoList, VideoOut

logger = logging.getLogger("streamforge.videos")


def _out(video: Video) -> VideoOut:
    out = VideoOut.model_validate(video)
    out.renditions.sort(key=lambda r: -r.height)
    if video.status == Status.READY:
        out.manifest_url = s3.public_url(s3.master_key(video.id))
    return out

router = APIRouter(prefix="/videos", tags=["videos"])


@router.post("", response_model=VideoCreated, status_code=201)
def create_video(body: VideoCreate, db: Session = Depends(get_db)):
    settings = get_settings()
    video_id = uuid.uuid4()
    video = Video(
        id=video_id,
        title=body.title,
        status=Status.CREATED,
        source_key=s3.source_key(video_id),
    )
    db.add(video)
    db.commit()

    return VideoCreated(
        video_id=video_id,
        status=video.status,
        upload_url=s3.presign_upload(video_id),
        upload_headers={"Content-Type": settings.upload_content_type},
        expires_in_seconds=settings.presign_expires_seconds,
    )


@router.get("/{video_id}", response_model=VideoOut)
def get_video(video_id: uuid.UUID, db: Session = Depends(get_db)):
    fail_stuck_videos(db, get_settings().processing_timeout_seconds, video_id)
    video = db.get(Video, video_id)
    if video is None:
        raise HTTPException(status_code=404, detail="Video not found")
    return _out(video)


@router.get("", response_model=VideoList)
def list_videos(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    fail_stuck_videos(db, get_settings().processing_timeout_seconds)
    total = db.scalar(select(func.count()).select_from(Video)) or 0
    rows = db.scalars(select(Video).options(selectinload(Video.renditions)).order_by(Video.created_at.desc()).limit(limit).offset(offset)).all()
    return VideoList(items=[_out(v) for v in rows], limit=limit, offset=offset, total=total)


@router.post("/{video_id}/complete", response_model=VideoOut)
def complete_upload(video_id: uuid.UUID, db: Session = Depends(get_db)):
    settings = get_settings()
    with video_context(video_id):
        video = db.get(Video, video_id)
        if video is None:
            raise HTTPException(status_code=404, detail="Video not found")
        if video.status != Status.CREATED:
            raise ApiError(409, "already_completed", f"Video is already {video.status.value}")

        try:
            head = s3.head_source(video_id)
        except Exception:
            logger.exception("storage check failed")
            raise ApiError(503, "storage_unavailable", "Could not check the uploaded file")
        if head is None:
            raise ApiError(400, "upload_missing", "No uploaded file found for this video")
        size = head["ContentLength"]
        if size > settings.max_upload_bytes:
            raise ApiError(413, "file_too_large", f"File is {size} bytes; the limit is {settings.max_upload_bytes}")

        # Atomic flip: only one concurrent request can match status='CREATED'.
        result = db.execute(
            update(Video)
            .where(Video.id == video_id, Video.status == Status.CREATED)
            .values(status=Status.UPLOADED, size_bytes=size)
        )
        db.commit()
        if result.rowcount != 1:
            raise ApiError(409, "already_completed", "Another request already completed this video")

        # Only the request that won the flip reaches this line.
        try:
            enqueue_process_video(video_id)
        except Exception:
            logger.exception("enqueue failed, rolling status back to CREATED")
            db.execute(
                update(Video).where(Video.id == video_id, Video.status == Status.UPLOADED).values(status=Status.CREATED)
            )
            db.commit()
            raise ApiError(503, "queue_unavailable", "Could not queue the video; please retry")
        logger.info("upload confirmed (%s bytes), job enqueued", size)

    db.refresh(video)
    return _out(video)
