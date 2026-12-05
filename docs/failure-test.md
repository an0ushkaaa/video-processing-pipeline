# Failure test: kill a worker in the middle of an encode

Goal: prove that if a worker dies while encoding, the video still reaches READY, and
`finalize_video` runs exactly once.

All commands are PowerShell, run from the project folder. Docker Desktop must be running.

## Why this needs special settings

Celery acknowledges a job only after it finishes (`acks_late`). When a worker container is
killed, Redis keeps that job as "un-acked" and hands it to another worker only after the
**visibility timeout**. The real default is 3600 s (1 hour), too long to wait in a test.

The visibility timeout must be larger than the longest healthy encode, otherwise a slow but
healthy encode would be handed to a second worker as well. For this test we use a short clip
(each encode takes about 20 s), so we can safely lower it to 120 s and `FFMPEG_TIMEOUT_SECONDS`
to 100 s (the app logs a warning if the visibility timeout is not larger than the ffmpeg timeout).

## Steps

1. Start the stack with 3 workers and the short timeouts (these only apply to this shell):

   ```powershell
   $env:VISIBILITY_TIMEOUT_SECONDS = "120"
   $env:FFMPEG_TIMEOUT_SECONDS = "100"
   docker compose up -d --build --scale worker=3
   docker compose ps
   ```

   You should see `worker-1`, `worker-2` and `worker-3`, all `healthy`.

2. Make a 60-second 720p test clip (uses ffmpeg inside the worker image; the file ends up in `$env:TEMP\sf`):

   ```powershell
   $d = "$env:TEMP\sf"; New-Item -ItemType Directory -Force $d | Out-Null
   docker run --rm -v "${d}:/o" --entrypoint sh streamforge-worker -c "ffmpeg -loglevel error -y -f lavfi -i testsrc2=size=1280x720:rate=30 -f lavfi -i sine=frequency=440 -t 60 -pix_fmt yuv420p -shortest /o/kill60.mp4"
   ```

3. Upload it, either on http://localhost:8080 (pick `kill60.mp4`) or with curl:

   ```powershell
   Set-Content "$env:TEMP\body.json" '{"title":"kill-test"}' -NoNewline
   $b = curl.exe -s -X POST http://localhost:8000/videos -H "Content-Type: application/json" --data-binary "@$env:TEMP\body.json" | ConvertFrom-Json
   $vid = $b.video_id
   curl.exe -s -o NUL -X PUT -H "Content-Type: video/mp4" --data-binary "@$d\kill60.mp4" $b.upload_url
   curl.exe -s -X POST "http://localhost:8000/videos/$vid/complete"
   ```

4. Within about 5-15 seconds, find the worker that is encoding 720p (the slowest rendition):

   ```powershell
   foreach ($n in 1..3) { "worker-$n"; docker logs streamforge-worker-$n 2>&1 | Select-String "started on worker" | Select-Object -Last 3 }
   ```

   Look for the line `rendition 720p started on worker worker@...` and note which container (1, 2 or 3) printed it.

5. Kill that container before its `rendition 720p done` line appears (replace `1` with your number):

   ```powershell
   docker kill streamforge-worker-1
   ```

   `docker kill` stops the container instantly, like a crash or power loss. It is not restarted
   automatically (in my run it stayed `exited`); that is fine, the other two workers carry on.

## What you should see

Poll the status (it stays `PROCESSING` for a few minutes):

```powershell
curl.exe -s "http://localhost:8000/videos/$vid"
```

1. Immediately after the kill: the other renditions (480p, 360p, 240p) finish on the surviving
   workers within about 20-30 s. The 720p one does not. The video stays `PROCESSING`.
2. Nothing happens for a while. This is the visibility timeout. In my run the 720p job was
   picked up again about 3.5 minutes after the kill (120 s timeout, plus Redis only checks for
   expired jobs periodically). Be patient and do not restart anything.
3. Then a surviving worker logs `rendition 720p started on worker ...` a second time, and
   `rendition 720p done ...` about 15-20 s later.
4. `finalize on worker ...` and `video READY with 4 renditions` appear **once**. The video
   status becomes `READY` and `manifest_url` is filled in.

Check the evidence:

```powershell
# All log lines for this video, in time order (look at the 720p lines and count finalize/READY)
foreach ($n in 1..3) { docker logs streamforge-worker-$n 2>&1 | Select-String $vid }

# attempts: 720 should be 2, the others 1
docker compose exec -T postgres psql -U streamforge -d streamforge -c "select height, status, attempts, encode_seconds from renditions where video_id='$vid' order by height desc"
```

Pass means: `video READY` appears exactly once, `finalize on worker` appears exactly once, the
720 row has `attempts = 2`, and all four rows are `READY`. Open http://localhost:8080 to play
it if you like (the page takes a new upload; open the `manifest_url` in any HLS player to play an existing one).

## Cleanup

```powershell
Remove-Item Env:VISIBILITY_TIMEOUT_SECONDS, Env:FFMPEG_TIMEOUT_SECONDS
docker compose down
```

## Related checks

- **Corrupt file:** upload a text file renamed to `.mp4`. It should become `FAILED` within a few
  seconds with `Not a valid video file (...)`, never stay `PROCESSING`.
- **Stuck-job guard:** a video that stays `PROCESSING` longer than `PROCESSING_TIMEOUT_SECONDS`
  (default 7200) is marked `FAILED` the next time anyone reads it (`GET /videos/{id}` or `GET /videos`).
  Quick demo: set a row to `PROCESSING` with an old `updated_at`, then GET it:

  ```powershell
  docker compose exec -T postgres psql -U streamforge -d streamforge -c "update videos set status='PROCESSING', updated_at = now() - interval '3 hours' where id='<VIDEO_ID>'"
  curl.exe -s http://localhost:8000/videos/<VIDEO_ID>
  ```

## Limits to know about

- `task_reject_on_worker_lost` only helps when the encode *process inside* a running worker
  dies (for example an out-of-memory kill). It makes the job come back at once. Killing the
  whole container, as in this test, is handled by the visibility timeout instead.
- Slightly damaged media data (a few garbled frames) does not make ffmpeg fail, so such a file
  can still end `READY`. Only files ffprobe or ffmpeg refuse to read end `FAILED`.
