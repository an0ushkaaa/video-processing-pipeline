"""DEMO ONLY: make HLS output publicly readable and allow the web page's origin (CORS).

Public read is limited to master playlists and rendition folders (e.g. 480p/...).
source.mp4 stays private. Do not use this as-is in production: use CloudFront with
signed cookies/URLs instead.
"""
import json
import sys

from botocore.exceptions import ClientError

from app.core.config import get_settings
from app.core.s3 import internal_client


def main() -> int:
    s = get_settings()
    client = internal_client()
    bucket = s.s3_bucket

    policy = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "DemoPublicReadHls",
                "Effect": "Allow",
                "Principal": "*",
                "Action": ["s3:GetObject"],
                "Resource": [
                    f"arn:aws:s3:::{bucket}/videos/*/master.m3u8",
                    f"arn:aws:s3:::{bucket}/videos/*/*p/*",
                ],
            }
        ],
    }
    cors = {
        "CORSRules": [
            {
                "AllowedOrigins": [s.cors_allowed_origin],
                # PUT is for the browser's presigned upload, GET/HEAD for hls.js playback.
                "AllowedMethods": ["GET", "HEAD", "PUT"],
                "AllowedHeaders": ["*"],
                "ExposeHeaders": ["ETag", "Content-Length", "Content-Range"],
                "MaxAgeSeconds": 600,
            }
        ]
    }
    try:
        client.put_bucket_policy(Bucket=bucket, Policy=json.dumps(policy))
        print("bucket policy set (public read of HLS output only)")
        client.put_bucket_cors(Bucket=bucket, CORSConfiguration=cors)
        print(f"bucket CORS set for {s.cors_allowed_origin}")
    except ClientError as e:
        print(f"storage setup failed: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
