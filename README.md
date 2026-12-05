# StreamForge

Upload an MP4, transcode it to multiple qualities with FFmpeg workers, and play it back with adaptive HLS.

FastAPI, Celery, Redis, PostgreSQL, S3-compatible storage (SeaweedFS), FFmpeg, Docker Compose, hls.js.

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

## Quick start

Requires Docker Desktop. Commands are for PowerShell.

1. Clone:
   ```powershell
   git clone https://github.com/an0ushkaaa/video-processing-pipeline.git
   cd video-processing-pipeline
   ```

2. Create a file named `.env` in the project root:
   ```
   POSTGRES_USER=streamforge
   POSTGRES_PASSWORD=devpassword123
   POSTGRES_DB=streamforge
   REDIS_URL=redis://redis:6379/0
   S3_ENDPOINT_URL=http://seaweedfs:8333
   S3_PUBLIC_ENDPOINT_URL=http://localhost:8333
   S3_ACCESS_KEY=devaccesskey123
   S3_SECRET_KEY=devsecretkey123456
   S3_BUCKET=streamforge
   S3_REGION=us-east-1
   WORKER_CONCURRENCY=1
   FFMPEG_THREADS=1
   ```

3. Start (first build is slow):
   ```powershell
   docker compose up -d --build
   docker compose ps
   ```
   Wait until the services show `healthy`.

4. Open:
   - http://localhost:8080 : upload and play a video
   - http://localhost:8080/videos.html : all videos with live status
   - http://localhost:8000/docs : API docs

5. Stop: `docker compose down` (add `-v` to delete data).

## More workers

`docker compose up -d --scale worker=3` runs three workers so several qualities encode at once. With `FFMPEG_THREADS=1`, this was about 1.4x faster than one worker on a 4-core laptop.

## Tests and benchmark

```powershell
docker compose run --rm --no-deps worker python -m unittest discover -s tests -t .
python scripts/benchmark.py --label "1 worker"
```

More detail: [docs/architecture.md](docs/architecture.md), [docs/PROJECT_GUIDE.md](docs/PROJECT_GUIDE.md).

Note: the public storage policy is for local demo use only.
