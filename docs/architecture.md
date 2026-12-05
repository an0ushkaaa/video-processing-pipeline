# Architecture

What is actually built (Docker Compose, everything on one machine).

## Components

```mermaid
flowchart LR
    subgraph Browser
        P[index.html / videos.html<br/>hls.js player]
    end

    subgraph Compose["docker compose"]
        W[web<br/>nginx :8080<br/>static pages]
        A[api<br/>FastAPI :8000<br/>runs Alembic on start]
        PG[(postgres<br/>videos, renditions)]
        R[(redis<br/>Celery broker +<br/>result backend)]
        S3[(seaweedfs S3 :8333<br/>bucket: streamforge)]
        WK["worker x N<br/>Celery + ffmpeg"]
        INIT[s3-init<br/>one-shot: create bucket]
        SET[storage-setup<br/>one-shot, demo only:<br/>public read + CORS]
    end

    P -- loads pages --> W
    P -- "POST /videos, /complete<br/>GET /videos (polling)" --> A
    P -- "PUT source.mp4<br/>(presigned URL)" --> S3
    P -- "GET master.m3u8, segments<br/>(public, demo only)" --> S3
    A -- rows --> PG
    A -- "head_object, presign" --> S3
    A -- "enqueue process_video" --> R
    R -- tasks --> WK
    WK -- "status, encode_seconds" --> PG
    WK -- "download source,<br/>upload HLS" --> S3
    INIT --> S3
    SET --> S3
```

## Upload and processing flow

```mermaid
sequenceDiagram
    participant B as Browser
    participant A as API
    participant S as SeaweedFS (S3)
    participant R as Redis
    participant W as Workers
    participant D as Postgres

    B->>A: POST /videos {title}
    A->>D: insert video (CREATED)
    A-->>B: video_id + presigned PUT URL (15 min, video/mp4 only)
    B->>S: PUT videos/{id}/source.mp4
    B->>A: POST /videos/{id}/complete
    A->>S: head_object (exists? size under limit?)
    A->>D: UPDATE ... WHERE status='CREATED' (CREATED to UPLOADED)
    Note over A,D: only the request that changes a row continues, others get 409
    A->>R: enqueue process_video
    R->>W: process_video
    W->>S: download source
    W->>W: ffprobe, select_ladder
    W->>D: status PROCESSING, create rendition rows
    W->>R: chord: one transcode_rendition per height, callback finalize_video
    par each rendition, on any free worker
        R->>W: transcode_rendition(video_id, height)
        W->>S: download source, ffmpeg, upload videos/{id}/{h}p/...
        W->>D: rendition READY, encode_seconds
    end
    R->>W: finalize_video(results, video_id)
    W->>S: write master.m3u8 (last)
    W->>D: video READY (or FAILED listing the failing heights)
    loop every 2s
        B->>A: GET /videos/{id}
        A-->>B: status, renditions, manifest_url when READY
    end
    B->>S: hls.js plays master.m3u8
```

## Video status

```mermaid
stateDiagram-v2
    [*] --> CREATED: POST /videos
    CREATED --> UPLOADED: POST /complete (atomic)
    UPLOADED --> PROCESSING: worker starts
    PROCESSING --> READY: all renditions ok, master written
    PROCESSING --> FAILED: bad file, failed rendition, or stuck-job guard
    UPLOADED --> FAILED: worker gave up
```

Renditions use the same status names (CREATED, PROCESSING, READY, FAILED) plus an `attempts` counter.

## Storage keys

```
videos/{id}/source.mp4          private
videos/{id}/master.m3u8         public read (demo)
videos/{id}/{height}p/index.m3u8
videos/{id}/{height}p/seg_000.ts ...      public read (demo)
```

Ladder: 1080/720/480/360/240, never upscaled; a source shorter than 240p gets its own height.

## Reliability settings

- `acks_late`, `task_reject_on_worker_lost`, prefetch 1: a job is only removed from the queue after it finishes.
- Redis `visibility_timeout` (default 3600 s): a killed worker's job is redelivered after this long. It must exceed the longest encode.
- Retries (3, exponential backoff) for temporary errors only. A bad file is never retried.
- Each rendition task skips work if its row is READY and its playlist exists in S3.
- Stuck-job guard: a video PROCESSING longer than `PROCESSING_TIMEOUT_SECONDS` is marked FAILED when someone reads it through the API. There is no scheduler.
- Exact kill-a-worker steps: [failure-test.md](failure-test.md).

## Not built (on purpose)

CloudFront and signed cookies, multipart upload, thumbnails, GPU encoding, autoscaling, per-title encoding, authentication. The public-read bucket policy is for the demo only.
