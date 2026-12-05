from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All settings come from environment variables (no defaults for secrets)."""

    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore")

    database_url: str
    redis_url: str

    # Used by the API itself, from inside Docker (e.g. http://seaweedfs:8333).
    s3_endpoint_url: str
    # Put into presigned URLs, so it must be reachable by the client (browser/curl).
    s3_public_endpoint_url: str
    s3_access_key: str
    s3_secret_key: str
    s3_bucket: str
    s3_region: str = "us-east-1"

    presign_expires_seconds: int = 900
    upload_content_type: str = "video/mp4"
    # Largest source file /complete will accept (default 2 GiB).
    max_upload_bytes: int = 2 * 1024**3

    # Transcoding
    ffprobe_timeout_seconds: int = 30
    ffmpeg_timeout_seconds: int = 1800
    ffmpeg_threads: int = 2
    max_rendition_height: int = 480

    # Reliability. Keep: visibility_timeout > longest encode (ffmpeg_timeout_seconds), and
    # processing_timeout > visibility_timeout + ffmpeg_timeout so redelivery can rescue a job
    # before the stuck-job guard gives up on it.
    visibility_timeout_seconds: int = 3600
    processing_timeout_seconds: int = 7200
    task_max_retries: int = 3
    task_retry_backoff_seconds: int = 5

    # Origin of the web page (for CORS on the API and on the bucket). Demo only.
    cors_allowed_origin: str = "http://localhost:8080"

    # Celery. Both default to REDIS_URL.
    celery_broker_url: str | None = None
    celery_result_backend: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
