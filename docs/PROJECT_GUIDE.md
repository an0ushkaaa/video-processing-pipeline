# StreamForge: the complete project guide

Everything someone needs to know to understand, rebuild, run, defend and extend this project.
It describes what is actually built. Things that are not built or not verified are marked as such.

---

## 1. What it is, in one paragraph

StreamForge is a video transcoding pipeline. A user uploads an MP4 straight to object storage using a
presigned URL. The API records it in PostgreSQL and puts a job on a Redis queue. Celery workers running
FFmpeg convert the video into several qualities (240p up to 1080p) as HLS (small 5-second `.ts` pieces plus
`.m3u8` playlists), upload the pieces back to object storage, and write a master playlist. A web page then
plays it with hls.js, which switches quality automatically (adaptive bitrate streaming) or by hand.

The one-line pitch: **upload -> queue -> FFmpeg workers -> HLS -> adaptive playback.**

## 2. Terms you must know

| Term | Meaning |
|---|---|
| Container / image | An image is a read-only template. A container is a running isolated process started from it. |
| Volume | Storage outside the container so data survives restarts (`pgdata`, `redisdata`, `seaweeddata`). |
| Docker network | Private network so services reach each other by name (`postgres:5432`). |
| Object storage / S3 | Store files by key in a bucket (`videos/{id}/source.mp4`) over HTTP. SeaweedFS speaks the S3 API. |
| Presigned URL | A temporary URL, signed with the secret key, that lets the holder do one specific S3 action (here: PUT one object) without having credentials. |
| Message queue / broker | A list of jobs (Redis). Producers add, workers take. |
| Celery | Python library that runs background tasks from a queue on worker processes. |
| Chord | Celery pattern: run a group of tasks in parallel, then run a callback with all their results. |
| Transcoding | Re-encoding video into other sizes/bitrates/codecs. |
| FFmpeg / ffprobe | FFmpeg encodes. ffprobe inspects a file (width, height, duration, is it even a video). |
| H.264 / AAC | The video and audio codecs used (widely playable). |
| HLS | HTTP Live Streaming. A playlist (`.m3u8`) lists small segments (`.ts`). Plain HTTP, no special server. |
| Master playlist / manifest | `master.m3u8`: lists the quality levels (bandwidth + resolution) and where each level's playlist is. |
| Rendition | One quality level of one video (e.g. 480p). |
| ABR (adaptive bitrate) | Player measures bandwidth and picks the best rendition that fits, switching mid-playback. |
| Keyframe (IDR) | A frame that can be decoded alone. Segments must start on keyframes. |
| Idempotent | Running it twice gives the same result as once. |
| CORS | Browser rule: a page may call another origin only if that origin allows it. |
| Alembic | Database migration tool (versioned schema changes). |

## 3. Tech stack and why each piece

| Piece | Version | Why |
|---|---|---|
| Python | 3.13 (slim image) | Language of API and worker. |
| FastAPI | 0.165.1 | Typed HTTP API, automatic `/docs`, validation via Pydantic. |
| Uvicorn | 0.55.0 | Server that runs FastAPI. |
| pydantic-settings | 2.16.4 | Reads all config from environment variables into a typed class. |
| SQLAlchemy | 2.1.10 | ORM and atomic `UPDATE ... WHERE`. |
| Alembic | 1.20.1 | Migrations, applied on API start. |
| psycopg[binary] | 3.3.9 | PostgreSQL driver. |
| boto3 | 1.44.19 | S3 client: presign, head, upload, download. |
| Celery[redis] | 5.7.0 | Task queue, chords, retries. |
| redis (client) | 8.2.0 | Celery's Redis transport. |
| PostgreSQL | 17.12-alpine | Source of truth for video/rendition state. |
| Redis | 8.6.9-alpine | Celery broker AND result backend (the chord needs the result backend). |
| SeaweedFS | 4.56 | S3-compatible storage. Replaces MinIO: the MinIO repo was archived (Apr 2026) and no images are published. |
| FFmpeg | 7.1.5 (Debian apt, unpinned) | Installed in the worker image. |
| nginx | 1.29-alpine | Serves the static pages in `web/`. |
| hls.js | 1.7.4 (CDN, with SRI hash) | Plays HLS in browsers that lack native support. |
| Docker Compose | v5 | Runs all services. |

Rules the project followed (from `AGENTS.md`, a local-only file): one phase at a time, plan before coding,
pinned dependencies, never `shell=True`, secrets only via environment variables, deterministic S3 keys,
work directly on `main`, one commit per phase.

## 4. Phases: how it was built

| Phase | Commit | What was built |
|---|---|---|
| 0 | `b0127c1` | Repo, `.gitignore`. (`AGENTS.md` and `.env.example` are kept local only.) |
| 1 | `3ca8843` | `docker-compose.yml`: Postgres, Redis, SeaweedFS (S3), one-shot `s3-init` that creates the bucket, healthchecks. |
| 2 | `56c35d7` | FastAPI service, SQLAlchemy models, Alembic migration, `POST /videos` returning a presigned PUT URL, `GET /videos`, error format, request logging, API Dockerfile. |
| 3 | `f3d3018` | `POST /videos/{id}/complete` (atomic flip, one job only), Celery app, worker Dockerfile with FFmpeg, JSON structured logging with `video_id`. |
| 4 | `fefd6b1` | ffprobe validation, one 480p HLS rendition, public-read demo bucket policy + CORS, `manifest_url`, static upload page with hls.js. |
| 5 | `93c98e7` | Pure `select_ladder` and `build_master_playlist` with unit tests, multi-rendition encode, aligned keyframes, quality dropdown. |
| 6 | `257de20` | Refactor to a Celery chord: one `transcode_rendition` task per height, `finalize_video` callback. |
| 7 | `f43a747` | Reliability: acks_late, retries with backoff, idempotency, failure handlers, visibility timeout, stuck-job guard, tests, failure-test doc. |
| 8 | `600ccfd` | Live video list page, `scripts/benchmark.py`, architecture doc, README quick start. |

Why phases in this order: infrastructure first (nothing runs without it), then the API and data model, then
the queue, then the actual video work, then multiple qualities, then parallelism, then making it robust, then
polishing. Each phase was runnable and tested before the next started.

## 5. Architecture

### 5.1 Components

```mermaid
flowchart LR
    subgraph Browser
        P[index.html / videos.html<br/>hls.js player]
    end

    subgraph Compose["docker compose"]
        W[web<br/>nginx :8080]
        A[api<br/>FastAPI :8000<br/>Alembic on start]
        PG[(postgres<br/>videos, renditions)]
        R[(redis<br/>broker + result backend)]
        S3[(seaweedfs S3 :8333<br/>bucket streamforge)]
        WK["worker x N<br/>Celery + ffmpeg"]
        INIT[s3-init<br/>one-shot]
        SET[storage-setup<br/>one-shot, demo only]
    end

    P -- loads pages --> W
    P -- "POST /videos, /complete<br/>GET /videos polling" --> A
    P -- "PUT source.mp4 (presigned)" --> S3
    P -- "GET master.m3u8 + segments" --> S3
    A --> PG
    A -- "head_object, presign" --> S3
    A -- enqueue --> R
    R --> WK
    WK --> PG
    WK -- "download source / upload HLS" --> S3
    INIT --> S3
    SET --> S3
```

### 5.2 Request and processing sequence

```mermaid
sequenceDiagram
    participant B as Browser
    participant A as API
    participant S as SeaweedFS
    participant R as Redis
    participant W as Workers
    participant D as Postgres

    B->>A: POST /videos {title}
    A->>D: insert CREATED
    A-->>B: video_id + presigned PUT URL
    B->>S: PUT videos/{id}/source.mp4
    B->>A: POST /videos/{id}/complete
    A->>S: head_object
    A->>D: UPDATE WHERE status='CREATED'
    A->>R: enqueue process_video
    R->>W: process_video
    W->>S: download, ffprobe, ladder
    W->>D: PROCESSING + rendition rows
    W->>R: chord(transcode_rendition per height) then finalize_video
    par each height on any free worker
        W->>S: download, ffmpeg, upload {h}p/
        W->>D: rendition READY
    end
    W->>S: master.m3u8 (last)
    W->>D: video READY
    B->>A: poll GET /videos/{id}
    B->>S: hls.js plays master.m3u8
```

### 5.3 State machine

```mermaid
stateDiagram-v2
    [*] --> CREATED: POST /videos
    CREATED --> UPLOADED: POST /complete (atomic)
    UPLOADED --> PROCESSING: worker starts
    PROCESSING --> READY: all renditions ok, master written
    PROCESSING --> FAILED: bad file / failed rendition / stuck guard
    UPLOADED --> FAILED: worker gave up
```

Renditions use the same status names plus an `attempts` counter.

### 5.4 Storage layout (deterministic keys)

```
videos/{id}/source.mp4              private
videos/{id}/master.m3u8             public read (demo)
videos/{id}/{height}p/index.m3u8    public read (demo)
videos/{id}/{height}p/seg_000.ts    public read (demo) ...
```

Keys are derived from the id only, so any worker can compute them, retries overwrite the same objects
instead of creating duplicates, and the master can use relative paths (`480p/index.m3u8`).

### 5.5 Repository layout

```
docker-compose.yml        all services; shared env block (x-app-env)
README.md                 quick start, tests, benchmark
VERIFY.md                 every unverified/risky item, per phase
api/
  Dockerfile              API image (non-root user, runs entrypoint.sh)
  Dockerfile.worker       worker image (adds ffmpeg, copies tests/)
  entrypoint.sh           alembic upgrade head, then uvicorn
  requirements.txt        pinned dependencies
  alembic.ini, migrations/ schema migration 0001
  app/
    main.py               app, CORS, logging middleware, error handlers, routers
    models.py             Video, Rendition, Status enum
    schemas.py            request/response shapes
    tasks.py              process_video, transcode_rendition, finalize_video, fail_video
    core/config.py        all settings from env
    core/s3.py            S3 clients, keys, presign, head, upload, download
    core/media.py         ffprobe + ffmpeg wrappers (list-arg subprocess)
    core/ladder.py        PURE: select_ladder, build_master_playlist
    core/celery_app.py    Celery config
    core/errors.py        ApiError + JSON error handlers
    core/logging.py       JSON logs, video_id context, request middleware
    core/stuck.py         stuck-job guard
    db/base.py, db/session.py
    routers/health.py, routers/videos.py
    scripts/setup_storage.py  demo-only bucket policy + CORS
  tests/test_ladder.py    20 tests (pure functions)
  tests/test_tasks.py     21 tests (idempotency, failures, guard, config)
web/index.html            upload + player + quality dropdown
web/videos.html           live list with per-rendition status
scripts/benchmark.py      benchmark (standard library only)
docs/architecture.md, docs/failure-test.md, docs/PROJECT_GUIDE.md
```

## 6. How everything works, step by step

### Step 0: startup (`docker compose up`)
1. `postgres`, `redis`, `seaweedfs` start. Each has a healthcheck (`pg_isready`, `redis-cli ping`, a request to SeaweedFS's master).
2. `s3-init` waits for SeaweedFS to be healthy, creates the bucket with `weed shell`, treats "already exists" as success, exits 0.
3. `storage-setup` (demo only) applies a bucket policy making `master.m3u8` and the `{h}p/` folders publicly readable (not `source.mp4`) and sets CORS for `http://localhost:8080`.
4. `api` waits for healthy Postgres/Redis/SeaweedFS and for `s3-init` to finish, runs `alembic upgrade head`, then starts Uvicorn.
5. `worker` starts Celery with the concurrency from `WORKER_CONCURRENCY`; its healthcheck is `celery inspect ping`.
6. `web` serves `web/` with nginx.

### Step 1: create the video (`POST /videos`)
Body `{"title": "..."}` (1-255 chars, trimmed). The API creates a row with a new UUID, status `CREATED`,
`source_key = videos/{id}/source.mp4`, and returns `video_id`, a presigned PUT URL valid 15 minutes
(`PRESIGN_EXPIRES_SECONDS=900`), and the header the upload must send (`Content-Type: video/mp4`).
The URL is signed against `S3_PUBLIC_ENDPOINT_URL` (`localhost:8333`) because the host is part of the
signature and the browser cannot resolve `seaweedfs`. The API itself talks to storage at `seaweedfs:8333`,
so `core/s3.py` has two clients.

### Step 2: upload
The browser PUTs the file directly to storage (the API never handles the bytes). The signature covers the
`Content-Type` header, so a different type gets 403. An expired URL gets 403 "Request has expired". A URL signed
for one key cannot upload to another key.

### Step 3: confirm (`POST /videos/{id}/complete`)
1. 404 if unknown. 409 if status is not `CREATED`.
2. `head_object` on the source: missing -> 400 `upload_missing`; larger than `MAX_UPLOAD_BYTES` (2 GiB default) -> 413; storage unreachable -> 503.
3. Atomic flip: `UPDATE videos SET status='UPLOADED', size_bytes=... WHERE id=? AND status='CREATED'`, then check rows affected. Only the one request whose update changed a row continues; all others get 409.
4. That winner enqueues `process_video` with task id `process_video-{id}`. If enqueueing fails, status is rolled back to `CREATED` and the API returns 503 so the client can retry.

### Step 4: `process_video` (one task per video)
1. Skip if the status is not `UPLOADED`/`PROCESSING`. Set `PROCESSING`.
2. Download the source to a temp dir; run `ffprobe` (list args, timeout 30s, JSON output) to get width, height, duration. If it is not a real video -> `MediaError` -> video `FAILED` with a readable message, no retry.
3. `select_ladder(height, width)`; save width/height/duration; create (or reset) one `renditions` row per height.
4. Dispatch a chord: `group(transcode_rendition(video_id, h) for h in ladder)` with callback `finalize_video(results, video_id)` and error callback `fail_video`. It does not wait. Temp dir deleted in `finally`.

### Step 5: `transcode_rendition(video_id, height)` (runs in parallel on any free worker)
1. Idempotency: if the row is `READY` and its playlist exists in S3, return success without work.
2. Mark `PROCESSING`, `attempts += 1`. Download the source (workers share no disk).
3. Run FFmpeg (list args, timeout 1800s): `scale=-2:H`, `libx264 -preset veryfast -pix_fmt yuv420p`, target/max bitrate, `-force_key_frames expr:gte(t,n_forced*5) -sc_threshold 0`, AAC 128k stereo, `-f hls -hls_time 5 -hls_playlist_type vod`, segments `seg_%03d.ts`.
4. Upload everything to `videos/{id}/{h}p/`, mark the row `READY` with `playlist_key` and `encode_seconds`.
5. Returns `{height, ok, error}`. A bad encode returns `ok: False`; it does not raise (see section 8). Logs name the worker that handled it.

### Step 6: `finalize_video(results, video_id)` (chord callback)
`results` is the list of dicts and is the first argument (Celery chord semantics; extra args follow).
If any `ok` is false -> video `FAILED` with "Failed renditions: 480p, 360p. ..." and no master is written.
Otherwise rebuild the ladder, upload `master.m3u8` **last**, and set `READY` only if the video is still `PROCESSING`.

### Step 7: playback
`GET /videos/{id}` returns `status`, `renditions`, and `manifest_url` (only when `READY`). The page polls
every 2 seconds. hls.js loads `master.m3u8`, shows an `Auto` + per-level dropdown, and a live line with current
quality and bandwidth estimate. Choosing a level sets `hls.currentLevel = N`, which locks that level (automatic selection off)
and switches immediately, with a possible brief stutter because the buffer is flushed. `Auto` sets it to -1, handing control back to hls.js.
(An earlier version used `nextLevel`, which does not turn auto off, so the bandwidth logic overrode manual choices.)

## 7. The pure logic

**`select_ladder(source_height, source_width=None)`**: candidates 1080/720/480/360/240; keep those `<=` source height (never upscale);
if none fit (source below 240p) use the source height rounded down to even. Width follows the source aspect ratio, rounded down to even
(H.264 4:2:0 needs even sizes); 16:9 is assumed if width is unknown. Bitrates: 5000/2800/1400/800/400 kbit/s video + 128 kbit/s audio.
Examples: 720p -> 720/480/360/240; 360p -> 360/240; 500p -> 480/360/240; 2160p -> capped at 1080.

**`build_master_playlist(renditions)`**: `#EXTM3U`, `#EXT-X-VERSION:3`, then per rendition (lowest bandwidth first)
`#EXT-X-STREAM-INF:BANDWIDTH=...,RESOLUTION=WxH` and a relative path `{h}p/index.m3u8`. No I/O, so it is trivially unit tested.

**Why aligned keyframes matter:** all renditions get a keyframe every 5 seconds from the same clock, so segment boundaries line up
across qualities. The player can then switch level at a segment boundary with no gap or repeat. Verified: all renditions had identical
segment durations (5,5,5,remainder) even when encoded on different workers.

## 8. Error handling and reliability (the section interviewers care about)

### API
- **Consistent errors:** every error is `{"error": {"code", "message", "details?"}}`: `validation_error` (422), `not_found` (404),
  `already_completed` (409), `upload_missing` (400), `file_too_large` (413), `storage_unavailable` / `queue_unavailable` (503), `internal_error` (500, no stack trace leaked).
- **Request logging:** one JSON line per request with request id, method, path, status, duration; `X-Request-ID` header.
- **Wrong file type / expiry:** enforced by the presigned signature (content-type signed; 15-minute expiry). Tested: text/plain, no type, exe type -> 403, nothing stored.
- **Double click / race:** atomic `UPDATE ... WHERE status='CREATED'` plus rows-affected check. Tested: 5 parallel `/complete` -> one 200, four 409, one job in the worker log.
- **Redis down:** enqueue fails fast (capped connect/retry settings; ~12 s with the container stopped, was 106 s before capping), status rolled back to `CREATED`, 503 returned; retry works after Redis returns.
- **Migrations** run on API start; healthcheck hits `/health` (checks the database).
- **Secrets** only from environment variables; presigned URLs expire; `source.mp4` is never public.
- **`MAX_UPLOAD_BYTES`** checked at `/complete`.

### Worker
- **`acks_late` + prefetch 1:** a job is removed from the queue only after it finishes, and a worker holds one job at a time, so long encodes are not hoarded and a crashed worker's job is redelivered.
- **`task_reject_on_worker_lost`:** if the encode child process dies (e.g. OOM) the job is requeued.
- **Visibility timeout (Redis, default 3600 s):** when a whole container is killed, Redis hands its un-acked job to another worker after this time. It **must exceed the longest encode** (`FFMPEG_TIMEOUT_SECONDS`) or a healthy encode gets delivered twice; a warning is logged if misconfigured.
- **Retries:** only transient errors (storage, database, OS/network) are retried: max 3, exponential backoff (5 s, 10 s, 20 s) with jitter. A corrupt file (`MediaError`) is never retried.
- **Idempotency:** a rendition is skipped if its row is `READY` and its playlist exists in S3. Keys are deterministic so a re-run overwrites. Tested by running the task twice (same result, one encode, no duplicate rows).
- **Failure handlers:** `on_failure` marks the rendition (or video) `FAILED` with the error. `fail_video` (chord error callback) lists the unfinished heights. `_fail` and `finalize_video` only act on in-flight videos, so a late failure cannot turn a `READY` video into `FAILED` and a late finalize cannot revive a `FAILED` one.
- **Why `transcode_rendition` returns instead of raising on bad encodes:** in a Celery chord, if a header task raises, the callback does not run. Returning `{ok: False}` guarantees `finalize_video` runs and can report which heights failed. Unexpected/transient errors do raise, so retry and `on_failure` apply.
- **Timeouts:** ffprobe 30 s, ffmpeg 1800 s, both via `subprocess.run(..., timeout=...)`. stderr (last 2000 chars, temp path and memory addresses stripped) goes into the `error` column.
- **No shell:** every subprocess call is a list of arguments, never `shell=True`.
- **Cleanup:** temp directories are always removed in `finally`; a rendition's local files are removed before the next work. Verified: zero leftover temp dirs after runs and after a kill.
- **Master written last:** a viewer can never see a master that points to missing renditions.
- **Stuck-job guard:** a video `PROCESSING` longer than `PROCESSING_TIMEOUT_SECONDS` (default 7200) is marked `FAILED` by one atomic UPDATE whenever it is read (`GET /videos`, `GET /videos/{id}`). There is no scheduler. Keep `PROCESSING_TIMEOUT_SECONDS > VISIBILITY_TIMEOUT_SECONDS + FFMPEG_TIMEOUT_SECONDS`.
- **Corrupt input tests:** a text file renamed `.mp4` and a truncated file ended `FAILED` in about 2 s with a readable message. A file with garbled bytes inside the media data still ended `READY` (FFmpeg tolerates damaged frames).
- **Kill test:** a worker was `docker kill`ed mid-encode; the video still reached `READY`, `finalize` ran once, the killed rendition had `attempts = 2`. See `docs/failure-test.md`.

## 9. Database model

`videos`: `id` uuid pk, `title`, `status` (enum `video_status`), `source_key`, `size_bytes`, `duration_s`, `width`, `height`, `error`, `created_at`, `updated_at` (index on `created_at`).

`renditions`: `id` uuid pk, `video_id` fk (cascade delete), `height`, `video_bitrate`, `playlist_key`, `status` (enum `rendition_status`), `attempts`, `encode_seconds`, `error`; unique `(video_id, height)`.

Status values for both: `CREATED, UPLOADED, PROCESSING, READY, FAILED`.

## 10. API reference

| Method + path | Purpose | Success | Errors |
|---|---|---|---|
| `GET /health` | DB check | `{"status":"ok"}` | 503 |
| `POST /videos` | create + presigned URL | 201 `video_id`, `upload_url`, `upload_headers`, `expires_in_seconds` | 422 |
| `POST /videos/{id}/complete` | confirm upload, enqueue once | 200 video | 404, 409, 400, 413, 503 |
| `GET /videos/{id}` | one video + renditions + `manifest_url` when READY | 200 | 404, 422 |
| `GET /videos?limit&offset` | newest first, with renditions | 200 `items,total,limit,offset` | 422 |

## 11. Configuration (environment variables)

| Variable | Default | Meaning |
|---|---|---|
| `POSTGRES_USER/PASSWORD/DB` | (required) | DB credentials; `DATABASE_URL` is built from them in compose |
| `REDIS_URL` | (required) | broker and result backend |
| `S3_ENDPOINT_URL` | (required) | storage address used inside Docker |
| `S3_PUBLIC_ENDPOINT_URL` | (required) | address put into presigned URLs and manifest URLs |
| `S3_ACCESS_KEY/SECRET_KEY/BUCKET/REGION` | (required) / `us-east-1` | storage access |
| `PRESIGN_EXPIRES_SECONDS` | 900 | upload URL lifetime |
| `UPLOAD_CONTENT_TYPE` | `video/mp4` | the only allowed content type |
| `MAX_UPLOAD_BYTES` | 2147483648 | largest source accepted at `/complete` |
| `WORKER_CONCURRENCY` | 1 | Celery processes per worker container |
| `FFMPEG_THREADS` | 2 | `-threads` per ffmpeg |
| `FFMPEG_TIMEOUT_SECONDS` / `FFPROBE_TIMEOUT_SECONDS` | 1800 / 30 | subprocess timeouts |
| `VISIBILITY_TIMEOUT_SECONDS` | 3600 | redelivery delay after a worker dies |
| `PROCESSING_TIMEOUT_SECONDS` | 7200 | stuck-job limit |
| `TASK_MAX_RETRIES` / `TASK_RETRY_BACKOFF_SECONDS` | 3 / 5 | retry policy |
| `CORS_ALLOWED_ORIGIN` | `http://localhost:8080` | page origin for API CORS and bucket CORS |
| `API_PORT`, `WEB_PORT`, `POSTGRES_HOST_PORT`, `REDIS_HOST_PORT` | 8000, 8080, 5432, 6379 | published on `127.0.0.1` only |

## 12. How to run, test, benchmark

```powershell
docker compose up -d --build          # first build is slow (ffmpeg layer)
docker compose ps                     # wait for healthy
docker compose up -d --scale worker=3 # more workers
docker compose down                   # keep data   (down -v deletes data)
```
Use it: http://localhost:8080 (upload), http://localhost:8080/videos.html (list), http://localhost:8000/docs (API), http://localhost:8888 (browse storage).

Tests: `docker compose run --rm --no-deps worker python -m unittest discover -s tests -t .` runs all 41 (SQLite in memory, S3 and ffmpeg faked).
The 20 ladder/playlist tests also run on the host: `cd api; python -m unittest tests.test_ladder`.

Benchmark: `python scripts/benchmark.py --label "1 worker"` (stack running). It generates 4 sample 720p 30 s clips via the worker image's ffmpeg, uploads them, then times from the `/complete` calls to all `READY`.

Measured on one laptop (4 cores / 8 threads, Docker 8 CPUs), 4 videos x 30 s x 720p, **one run each (rough)**:

| Setup | Total to all READY | Sum of encode_seconds |
|---|---|---|
| 1 worker, threads=2 | 116.8 s | 101.8 s |
| 1 worker, threads=1 | 140.0 s | 127.0 s |
| 3 workers, threads=2 | 203.6 s | 262.4 s |
| 3 workers, threads=1 | 102.1 s | 267.9 s |

Meaning: more workers helped only 1.4x (not 3x) because the CPU is shared; with 2 threads each, 3 workers were slower than one (oversubscription; this is a guess, CPU use was not measured). Real scaling needs more cores or machines.

## 13. Design decisions and trade-offs

| Decision | Why | Trade-off |
|---|---|---|
| Presigned PUT straight to storage | API never carries video bytes; scales | Cannot cap size at upload time (checked at `/complete`); no multipart for huge files |
| DB state + atomic UPDATE for "only one enqueue" | Postgres is the arbiter; simple and correct | Crash between commit and enqueue leaves `UPLOADED` with no job (not auto-recovered) |
| Chord of per-rendition tasks | Renditions encode in parallel across workers | Each task downloads the full source; needs the Redis result backend |
| Return `ok:false` instead of raising | Chord callback always runs | Two failure paths to reason about |
| Master playlist written last | No half-ready video is playable | Video not playable until all renditions finish |
| Pure `ladder.py` | Easy exhaustive tests | None |
| Public-read bucket policy | Simple local playback | Demo only; production uses CloudFront with signed URLs/cookies |
| `currentLevel` (not `nextLevel`) | Locks the chosen quality; `nextLevel` left auto on and overrode manual picks | Buffer is flushed, so a brief stutter on switch |
| Polling instead of websockets | Simple; fine for a demo | Extra requests; each `GET` also runs the stuck guard |
| SeaweedFS instead of MinIO | MinIO no longer published images | No MinIO console; browse via the filer UI |
| `unittest` instead of pytest | No new dependency | Less convenient |
| Migrations on API start | One command, nothing to forget | Several API replicas could race |

## 14. Known limitations (be honest about these in an interview)

Also see `VERIFY.md`, which lists each item with its phase.

- No authentication or user accounts; anyone can upload.
- No upload size cap at upload time; no content validation until the worker runs ffprobe.
- Public bucket policy is demo-only; no CDN, no signed playback.
- Crash window between DB commit and enqueue; no sweeper for stuck `UPLOADED` rows or abandoned `CREATED` rows.
- Stuck guard runs only when videos are read; it uses `updated_at` as progress.
- Visibility timeout default is one hour, so real crash recovery is slow unless tuned.
- Transitive dependencies and FFmpeg are not pinned.
- Only the happy path and the "not a video" paths were tested end to end. Not tested: killing the worker running `process_video`/`finalize_video`, a race across two API containers, 4K sources, a real S3/Postgres outage for the retry path.
- Browser: an upload through the page reached READY. Playback and quality switching in a browser were not verified by me; verify them yourself.
- Benchmark numbers are single runs on synthetic clips.
- Out of scope: thumbnails/sprites, multipart upload, autoscaling, per-title encoding, CloudFront, GPU encoding.

## 15. Problems hit while building (good stories)

- **MinIO unavailable:** repo archived, no images; switched to SeaweedFS and verified the exact tag.
- **Port clashes** with another project's containers; the other project was removed and standard ports restored.
- **Alembic could not import `app`:** fixed with `prepend_sys_path = .`.
- **Presigned URL host in the signature:** needed a second S3 client with the public endpoint.
- **Redis-down hang of 106 s:** the result backend retried 20 times; capped the retry policy (now about 12 s).
- **Windows line endings** would break `entrypoint.sh` in Linux; `.gitattributes` forces LF for `.sh`.
- **PowerShell quoting** broke inline JSON in curl; used files with `--data-binary`.
- **Chord semantics:** a raising header task skips the callback; solved by returning result dicts.
- **3 workers slower than 1** until `FFMPEG_THREADS` was lowered.
- **Docker Desktop stopped** mid-session and had to be restarted.

## 16. Interview questions and answers

**Architecture**
1. *Walk me through what happens from clicking upload to playback.* Section 6, steps 1-7.
2. *Why upload directly to S3 instead of through the API?* The API stays light (no big request bodies, no bandwidth cost), storage scales on its own. The presigned URL keeps credentials secret and limits the action, key, type and time.
3. *Why a queue instead of encoding in the request?* Encoding takes minutes; HTTP requests would time out. A queue decouples the API from workers, lets you scale workers independently and retry failures.
4. *Why both Postgres and Redis?* Postgres is the durable source of truth for state. Redis is a fast queue/result store; losing it must not lose video records.
5. *Why HLS and not just serving an MP4?* HLS delivers small segments over plain HTTP with multiple qualities, so players adapt to bandwidth and start fast; it also works through any static server or CDN.
6. *How would you scale it?* More worker replicas (and more cores); separate S3 and CDN; move to a managed queue/DB; per-title ladders; upload to S3 multipart. The CPU is the bottleneck, as the benchmark showed.

**Concurrency and correctness**
7. *How do you guarantee exactly one job when `/complete` is called twice at once?* An atomic `UPDATE ... WHERE status='CREATED'` and a rows-affected check; only the winner enqueues. A check-then-update in Python would race. Tested with 5 parallel calls.
8. *What if the API crashes after the commit but before enqueue?* The video stays `UPLOADED` with no job. Fix: a periodic sweeper that re-enqueues old `UPLOADED` rows, or an outbox table. Not built; documented.
9. *What is a chord and what is the pitfall?* A group of parallel tasks plus a callback receiving the list of results as the first argument. If a header task raises, the callback does not run, so tasks return a result object and an error callback covers lost tasks. It needs a result backend.
10. *What does idempotent mean here and how is it achieved?* Re-running a rendition yields the same final state: deterministic keys overwrite, and the task skips if the row is `READY` and the playlist exists.

**Reliability**
11. *What happens if a worker dies mid-encode?* With `acks_late` the job was never acknowledged. After the visibility timeout Redis redelivers it to another worker, which re-encodes (attempts 2). Tested with `docker kill`.
12. *Why must the visibility timeout exceed the longest encode?* Otherwise Redis redelivers a job that is still running fine, so two workers encode the same rendition.
13. *What do `acks_late`, `reject_on_worker_lost` and prefetch=1 do?* Ack after finish; requeue when the child process is killed; one job at a time so a long job does not block others queued behind it on the same worker.
14. *Which errors do you retry and which not?* Transient infrastructure errors with exponential backoff and jitter (3 times). Corrupt files and ffmpeg failures are permanent; retrying cannot help.
15. *A video is PROCESSING forever. What handles it?* The stuck-job guard marks it `FAILED` after the limit. Weakness: it runs only on reads; a scheduler would be better.
16. *How do you stop a late failure from breaking a finished video?* Failure/finalize updates are conditional on the current status.

**Video specifics**
17. *Why force keyframes every 5 seconds and disable scene-cut detection?* So every rendition cuts segments at identical times and the player can switch quality at a boundary without glitches. Scene-cut keyframes would misalign renditions.
18. *Why `scale=-2:H`?* Keeps the aspect ratio and forces an even width, which H.264 requires.
19. *Why never upscale?* It costs CPU and storage and adds no quality.
20. *Why is the master written last?* So a player never sees a master referencing renditions that are not uploaded yet.
21. *Why `yuv420p` and AAC?* Maximum browser/device compatibility.
22. *How does ABR work?* The player estimates throughput from segment downloads and picks the highest level whose BANDWIDTH fits, switching at segment boundaries.

**Security**
23. *How is upload restricted?* Presigned URL: one key, `video/mp4` signed, 15 minutes. Size and real validity are checked later (`/complete` size check, ffprobe).
24. *What are the security gaps?* No auth; public-read demo bucket; no size cap at upload; no virus/content scanning; ffmpeg runs on untrusted input (mitigated by a non-root container, timeouts and no shell).
25. *Why never `shell=True`?* Filenames or titles could inject shell commands. Using a list of args passes each argument verbatim.

**Testing and operations**
26. *What did you test and how?* 41 unit tests (pure ladder/playlist, idempotency, failure handlers, stuck guard, config) plus real runs: race, Redis down, kill test, corrupt files, CORS, fresh-copy quick start.
27. *What would you add with more time?* A sweeper for lost jobs, metrics/tracing, auth, multipart upload, CDN with signed cookies, per-title encoding, an outbox for enqueue.
28. *What did the benchmark teach you?* More workers do not help beyond the CPU limit; threads times workers should match cores. The sum of encode times roughly doubled with 3 workers.

## 17. Cheat sheet for a 60-second pitch

"StreamForge takes an uploaded MP4 and turns it into adaptive HLS. The browser uploads directly to S3 with a presigned URL; the API tracks state in Postgres and uses an atomic update so exactly one job is queued. Celery workers probe the file, choose a quality ladder that never upscales, and encode each rendition in parallel as a chord with aligned keyframes, then write the master playlist last. It survives worker crashes through late acks, a visibility timeout, idempotent tasks and a stuck-job guard, and I proved it by killing a worker mid-encode. Benchmarks showed the CPU, not the worker count, is the limit."
