import enum
import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime, Enum, Float, ForeignKey, Integer, String, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


class Status(str, enum.Enum):
    CREATED = "CREATED"
    UPLOADED = "UPLOADED"
    PROCESSING = "PROCESSING"
    READY = "READY"
    FAILED = "FAILED"


class Video(Base):
    __tablename__ = "videos"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    title: Mapped[str] = mapped_column(String(255))
    status: Mapped[Status] = mapped_column(
        Enum(Status, name="video_status"), default=Status.CREATED, server_default="CREATED"
    )
    source_key: Mapped[str] = mapped_column(String(512))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    duration_s: Mapped[float | None] = mapped_column(Float)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    renditions: Mapped[list["Rendition"]] = relationship(back_populates="video", cascade="all, delete-orphan")


class Rendition(Base):
    __tablename__ = "renditions"
    __table_args__ = (UniqueConstraint("video_id", "height", name="uq_renditions_video_height"),)

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    video_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("videos.id", ondelete="CASCADE"), index=True)
    height: Mapped[int] = mapped_column(Integer)
    video_bitrate: Mapped[int] = mapped_column(Integer)
    playlist_key: Mapped[str | None] = mapped_column(String(512))
    status: Mapped[Status] = mapped_column(
        Enum(Status, name="rendition_status"), default=Status.CREATED, server_default="CREATED"
    )
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    encode_seconds: Mapped[float | None] = mapped_column(Float)
    error: Mapped[str | None] = mapped_column(Text)

    video: Mapped[Video] = relationship(back_populates="renditions")
