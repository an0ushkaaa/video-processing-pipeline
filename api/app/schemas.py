import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from typing import Annotated

from app.models import Status

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


class VideoCreate(BaseModel):
    title: Title


class RenditionOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    height: int
    video_bitrate: int
    status: Status
    attempts: int
    encode_seconds: float | None
    error: str | None


class VideoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    title: str
    status: Status
    source_key: str
    size_bytes: int | None
    duration_s: float | None
    width: int | None
    height: int | None
    error: str | None
    manifest_url: str | None = None
    renditions: list[RenditionOut] = []
    created_at: datetime
    updated_at: datetime


class VideoCreated(BaseModel):
    video_id: uuid.UUID
    status: Status
    upload_url: str
    upload_method: str = "PUT"
    upload_headers: dict[str, str]
    expires_in_seconds: int


class VideoList(BaseModel):
    items: list[VideoOut]
    limit: int
    offset: int
    total: int


class Health(BaseModel):
    status: str = Field(examples=["ok"])
