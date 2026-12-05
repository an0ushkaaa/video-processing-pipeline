import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core import s3
from app.core.config import get_settings
from app.db.session import get_db
from app.models import Status, Video
from app.schemas import VideoCreate, VideoCreated, VideoList, VideoOut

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
    video = db.get(Video, video_id)
    if video is None:
        raise HTTPException(status_code=404, detail="Video not found")
    return video


@router.get("", response_model=VideoList)
def list_videos(
    limit: int = Query(20, ge=1, le=100),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    total = db.scalar(select(func.count()).select_from(Video)) or 0
    rows = db.scalars(select(Video).order_by(Video.created_at.desc()).limit(limit).offset(offset)).all()
    return VideoList(items=rows, limit=limit, offset=offset, total=total)
