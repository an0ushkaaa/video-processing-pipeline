# StreamForge

A video transcoding pipeline. Upload an MP4, and background workers convert it into several qualities (240p to 1080p) and stream it back with adaptive playback, like a small YouTube.

**Stack:** FastAPI, Celery, Redis, PostgreSQL, S3-compatible storage (SeaweedFS), FFmpeg, Docker Compose, hls.js.

```mermaid
flowchart LR
    B[Browser<br/>hls.js] -- "1. create video" --> A[API<br/>FastAPI]
    A -- "video row" --> PG[(Postgres)]
    B -- "2. PUT via presigned URL" --> S3[(S3 storage)]
    B -- "3. complete" --> A
    A -- "4. enqueue" --> R[(Redis queue)]
    R --> W["Workers<br/>Celery + FFmpeg<br/>one task per quality"]
    W -- "HLS segments + master.m3u8" --> S3
    W -- "status" --> PG
    B -- "5. play master.m3u8" --> S3
```

## How it works

1. **Upload:** the API creates a video record and returns a presigned URL. The browser uploads the file straight to S3 storage, so the API never handles the video bytes.
2. **Queue:** the browser confirms the upload. The API checks the file exists and flips the status with one atomic database update, so exactly one job is queued even if the request is sent twice.
3. **Transcode:** a worker validates the file with ffprobe and picks the qualities (never upscaling). Each quality becomes its own task, so several workers can encode in parallel.
4. **Package:** FFmpeg splits each quality into 5-second HLS segments, aligned across qualities so the player can switch cleanly. The master playlist is written last.
5. **Play:** hls.js loads the master playlist and switches quality automatically based on bandwidth, or you can pick a quality by hand.

## Reliability

- Jobs are acknowledged only after they finish, so a job from a crashed worker is redelivered and retried. I tested this by killing a worker mid-encode: the video still finished once.
- Temporary errors are retried with exponential backoff. Corrupt files fail straight away with a readable error.
- Tasks are idempotent: deterministic storage keys and a skip check make re-runs safe.
- A guard marks videos stuck in processing as failed.
- FFmpeg runs without a shell, with timeouts, and temp files are always cleaned up.

## Video status

`CREATED` -> `UPLOADED` -> `PROCESSING` -> `READY` (or `FAILED`)

## Project layout

```
api/        FastAPI app, Celery tasks, FFmpeg wrappers, tests
web/        upload and player page, live video list
scripts/    benchmark script
docs/       architecture, failure test, full project guide
```

## Run it

```powershell
docker compose up -d --build
```

Then open http://localhost:8080 to upload and play a video. Needs a `.env` file; see [docs/PROJECT_GUIDE.md](docs/PROJECT_GUIDE.md).

More detail: [architecture](docs/architecture.md), [project guide](docs/PROJECT_GUIDE.md).

The public storage policy is for local demo use only.
