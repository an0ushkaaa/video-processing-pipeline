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


@lru_cache
def get_settings() -> Settings:
    return Settings()
