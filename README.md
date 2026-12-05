## Video Processing Pipeline

Video transcoding pipeline: upload, queue, FFmpeg workers, HLS, adaptive playback.

FastAPI, Celery, Redis, PostgreSQL, S3-compatible storage (SeaweedFS locally), FFmpeg, Docker Compose, hls.js.
See [docs/architecture.md](docs/architecture.md) for diagrams.

## Quick start

Needs Docker Desktop (running) and, for the benchmark only, Python 3.11+. Commands are for PowerShell; on bash use `cp` instead of `Copy-Item`.

1. Clone and enter the folder:

   ```powershell
   git clone https://github.com/an0ushkaaa/video-processing-pipeline.git
   cd video-processing-pipeline
   ```

2. Create `.env`. Save this as a file named `.env` in the project root (change the passwords if you like; avoid `@ : / #` in the Postgres password):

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

   Every other setting has a default in `docker-compose.yml` (ports 8000 API, 8080 web, 5432 Postgres, 6379 Redis, 8333 S3). Change `POSTGRES_HOST_PORT`, `REDIS_HOST_PORT`, `API_PORT` or `WEB_PORT` in `.env` if a port is taken.

3. Start everything (first build is slow because of the ffmpeg layer):

   ```powershell
   docker compose up -d --build
   docker compose ps
   ```

   Wait until `api`, `postgres`, `redis`, `seaweedfs`, `web` and `worker` show `healthy`. `s3-init` and `storage-setup` finish and show `Exited (0)`; that is correct.

4. Use it:
   - Upload page: http://localhost:8080 (pick a short mp4, watch PROCESSING then READY, it plays).
   - All videos with live per-rendition status: http://localhost:8080/videos.html
   - API docs: http://localhost:8000/docs
   - Browse stored files: http://localhost:8888 (SeaweedFS filer)

5. More workers (renditions of one video are then spread over them):

   ```powershell
   docker compose up -d --scale worker=3
   docker compose logs worker
   ```

6. Stop:

   ```powershell
   docker compose down        # keeps your data
   docker compose down -v     # also deletes the database and stored files
   ```

## Tests

```powershell
# ladder + playlist tests, no Docker needed
cd api; python -m unittest tests.test_ladder; cd ..

# all tests (task, retry, failure handler, stuck-job guard) run in the worker image
docker compose run --rm --no-deps worker python -m unittest discover -s tests -t .
```

## Benchmark

With the stack running:

```powershell
python scripts/benchmark.py --label "1 worker" --json-out benchmark-results.jsonl
docker compose up -d --scale worker=3
python scripts/benchmark.py --label "3 workers" --json-out benchmark-results.jsonl
```

It makes 4 sample 720p clips of 30 s (using ffmpeg from the worker image, cached in `.benchmark-samples/`), uploads them, and times everything from the `/complete` calls until all are READY. Options: `--videos`, `--seconds`, `--timeout`. Use the same `FFMPEG_THREADS` for both runs, and don't run it while other video work is going on.

Results from one development laptop (4 cores / 8 threads, Docker given 8 CPUs), 4 videos of 30 s at 720p, one run each:

| Setup | Total time to all READY | Sum of encode_seconds |
|---|---|---|
| 1 worker, ffmpeg threads=2 | 116.8 s | 101.8 s |
| 1 worker, ffmpeg threads=1 | 140.0 s | 127.0 s |
| 3 workers, ffmpeg threads=2 | 203.6 s | 262.4 s |
| 3 workers, ffmpeg threads=1 | 102.1 s | 267.9 s |

Reading it: with threads=1, 3 workers finished about 1.4x faster than 1 worker (140 s to 102 s), not 3x. With threads=2, 3 workers were slower than 1 (6 ffmpeg threads fighting over the CPUs). In the 3-worker runs each encode took about twice as long as alone, so the machine, not the number of workers, is the limit. Treat these as rough single-run numbers; they are not averaged.

## Failure test

See [docs/failure-test.md](docs/failure-test.md) for killing a worker mid-encode.

## Demo-only parts

The `storage-setup` job makes `master.m3u8` and the rendition folders publicly readable and allows CORS from `http://localhost:8080`. `source.mp4` stays private. Do not use this as-is in production.
