import boto3
from botocore.client import Config

from app.core.config import get_settings


def _client(endpoint_url: str):
    s = get_settings()
    return boto3.client(
        "s3",
        endpoint_url=endpoint_url or None,
        aws_access_key_id=s.s3_access_key,
        aws_secret_access_key=s.s3_secret_key,
        region_name=s.s3_region,
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
    )


def internal_client():
    """For API -> storage calls from inside Docker."""
    return _client(get_settings().s3_endpoint_url)


def public_client():
    """Only used to sign URLs that clients will open. The host is part of the signature."""
    return _client(get_settings().s3_public_endpoint_url)


def source_key(video_id) -> str:
    return f"videos/{video_id}/source.mp4"


def presign_upload(video_id) -> str:
    s = get_settings()
    return public_client().generate_presigned_url(
        "put_object",
        Params={
            "Bucket": s.s3_bucket,
            "Key": source_key(video_id),
            "ContentType": s.upload_content_type,
        },
        ExpiresIn=s.presign_expires_seconds,
        HttpMethod="PUT",
    )
