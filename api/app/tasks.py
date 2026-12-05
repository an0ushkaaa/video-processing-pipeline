import logging
import shutil
import tempfile
import time
import uuid
from pathlib import Path

from botocore.exceptions import BotoCoreError, ClientError
from celery import Task, chord, group
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError

from app.core import media, s3
from app.core.celery_app import celery_app
from app.core.config import get_settings
from app.core.ladder import build_master_playlist, select_ladder
from app.core.logging import video_context
from app.db.session import SessionLocal
from app.models import Rendition, Status, Video

logger = logging.getLogger("streamforge.worker")

_s = get_settings()

# Errors that are probably temporary (network, storage, database): retry with backoff.
# MediaError (bad file, ffmpeg failure) is NOT here: retrying a corrupt file cannot help.
TRANSIENT = (BotoCoreError, ClientError, OSError, OperationalError)

RETRY = dict(
    autoretry_for=TRANSIENT,
    retry_backoff=_s.task_retry_backoff_seconds,  # 5s, 10s, 20s ...
    retry_backoff_max=300,
    retry_jitter=True,
    max_retries=_s.task_max_retries,
)

_OPEN = (Status.UPLOADED, Status.PROCESSING)


def _fail(video_id: uuid.UUID, message: str) -> None:
    """Mark a video FAILED. Only moves videos that are still in flight, so a late or
    duplicate failure can never turn a READY video back into FAILED."""
    logger.error("processing failed: %s", message)
    with SessionLocal() as db:
        res = db.execute(
            update(Video)
            .where(Video.id == video_id, Video.status.in_(_OPEN))
            .values(status=Status.FAILED, error=message[:4000])
        )
        if res.rowcount:
            db.execute(
                update(Rendition)
                .where(Rendition.video_id == video_id, Rendition.status.in_([Status.CREATED, Status.PROCESSING]))
                .values(status=Status.FAILED, error="Video failed before this rendition finished")
            )
        db.commit()


class ProcessVideoTask(Task):
    def on_failure(self, exc, task_id, args, kwargs, einfo):
        """Called once, after retries are used up (or on a non-retryable error)."""
        video_id = args[0]
        with video_context(video_id):
            logger.error("process_video gave up: %r", exc)
            _fail(uuid.UUID(video_id), f"Processing failed ({type(exc).__name__})")


class RenditionTask(Task):
    def on_failure(self, exc, task_id, args, kwargs, einfo):
        """Marks this rendition FAILED with the error. The chord error callback then fails the video."""
        video_id, height = args[0], int(args[1])
        with video_context(video_id):
            logger.error("rendition %sp gave up: %r", height, exc)
            with SessionLocal() as db:
                db.execute(
                    update(Rendition)
                    .where(
                        Rendition.video_id == uuid.UUID(video_id),
                        Rendition.height == height,
                        Rendition.status != Status.READY,
                    )
                    .values(status=Status.FAILED, error=f"Failed after retries ({type(exc).__name__})")
                )
                db.commit()


@celery_app.task(name="process_video", bind=True, base=ProcessVideoTask, **RETRY)
def process_video(self, video_id: str) -> str:
    """Probe, pick the ladder, create rendition rows, then fan out one task per rendition."""
    vid = uuid.UUID(video_id)
    settings = get_settings()
    with video_context(video_id):
        logger.info("received video_id=%s (attempt %d)", video_id, self.request.retries + 1)

        with SessionLocal() as db:
            video = db.get(Video, vid)
            if video is None:
                logger.error("video row not found, dropping job")
                return video_id
            if video.status not in _OPEN:
                logger.info("status is %s, skipping", video.status.value)
                return video_id
            video.status = Status.PROCESSING
            video.error = None
            db.commit()

        work = Path(tempfile.mkdtemp(prefix=f"sf-{video_id}-"))
        try:
            src = work / "source.mp4"
            s3.download_source(vid, src)
            info = media.probe(src, settings.ffprobe_timeout_seconds)
            logger.info("probed %sx%s %.1fs", info.width, info.height, info.duration_s)

            ladder = select_ladder(info.height, info.width)
            logger.info("ladder: %s", [r.height for r in ladder])

            with SessionLocal() as db:
                db.execute(
                    update(Video).where(Video.id == vid).values(
                        width=info.width, height=info.height, duration_s=info.duration_s
                    )
                )
                for spec in ladder:
                    rend = db.scalar(select(Rendition).where(Rendition.video_id == vid, Rendition.height == spec.height))
                    if rend is None:
                        db.add(Rendition(video_id=vid, height=spec.height, video_bitrate=spec.video_bitrate))
                    elif rend.status != Status.READY:
                        rend.video_bitrate = spec.video_bitrate
                        rend.status = Status.CREATED
                        rend.error = None
                db.commit()

            # The callback gets the list of transcode results as its FIRST argument,
            # then the extra args given to .s(). We do not wait here: the chord is async.
            header = group(transcode_rendition.s(video_id, spec.height) for spec in ladder)
            callback = finalize_video.s(video_id).on_error(fail_video.s(video_id))
            chord(header)(callback)
            logger.info("dispatched %d rendition tasks", len(ladder))
        except media.MediaError as e:
            _fail(vid, str(e))  # a bad file is permanent: no retry
        finally:
            shutil.rmtree(work, ignore_errors=True)
    return video_id


@celery_app.task(name="transcode_rendition", bind=True, base=RenditionTask, **RETRY)
def transcode_rendition(self, video_id: str, height: int) -> dict:
    """Encode ONE rendition and return {height, ok, error}.

    A bad encode (MediaError) is returned as ok=False rather than raised, because a raised
    exception would stop the chord from calling finalize_video. Temporary errors are raised
    so Celery retries them with backoff.
    """
    vid = uuid.UUID(video_id)
    settings = get_settings()
    worker = self.request.hostname
    attempt_retry = self.request.retries + 1
    with video_context(video_id):
        with SessionLocal() as db:
            rend = db.scalar(select(Rendition).where(Rendition.video_id == vid, Rendition.height == height))
            if rend is None:
                logger.error("rendition %sp row missing (worker %s)", height, worker)
                return {"height": height, "ok": False, "error": "rendition row missing"}
            was_ready, playlist_key, bitrate = rend.status == Status.READY, rend.playlist_key, rend.video_bitrate

        # Idempotency: already DONE and the playlist really is in storage -> nothing to do.
        if was_ready and playlist_key and s3.object_exists(playlist_key):
            logger.info("rendition %sp already done, skipping (worker %s)", height, worker)
            return {"height": height, "ok": True, "error": None}

        with SessionLocal() as db:
            db.execute(
                update(Rendition)
                .where(Rendition.video_id == vid, Rendition.height == height)
                .values(status=Status.PROCESSING, attempts=Rendition.attempts + 1, error=None)
            )
            db.commit()

        logger.info("rendition %sp started on worker %s (retry %d)", height, worker, attempt_retry - 1)
        work = Path(tempfile.mkdtemp(prefix=f"sf-{video_id}-{height}p-"))
        message = None
        try:
            src = work / "source.mp4"
            s3.download_source(vid, src)

            out_dir = work / f"{height}p"
            started = time.monotonic()
            media.transcode_hls(src, out_dir, height, bitrate, settings.ffmpeg_threads, settings.ffmpeg_timeout_seconds)
            encode_seconds = time.monotonic() - started

            prefix = s3.rendition_prefix(vid, height)
            files = sorted(out_dir.iterdir())
            for f in files:
                s3.upload_file(f, f"{prefix}/{f.name}")

            with SessionLocal() as db:
                db.execute(
                    update(Rendition)
                    .where(Rendition.video_id == vid, Rendition.height == height)
                    .values(status=Status.READY, playlist_key=f"{prefix}/index.m3u8", encode_seconds=encode_seconds)
                )
                db.commit()
            logger.info(
                "rendition %sp done on worker %s: encoded in %.1fs, uploaded %d files",
                height, worker, encode_seconds, len(files),
            )
            return {"height": height, "ok": True, "error": None}
        except media.MediaError as e:
            message = str(e)
        finally:
            shutil.rmtree(work, ignore_errors=True)

        logger.error("rendition %sp FAILED on worker %s: %s", height, worker, message)
        with SessionLocal() as db:
            db.execute(
                update(Rendition)
                .where(Rendition.video_id == vid, Rendition.height == height)
                .values(status=Status.FAILED, error=message[:4000])
            )
            db.commit()
        return {"height": height, "ok": False, "error": message}


@celery_app.task(name="finalize_video", bind=True)
def finalize_video(self, results: list, video_id: str) -> str:
    """Chord callback. `results` is the list returned by the transcode_rendition tasks."""
    vid = uuid.UUID(video_id)
    with video_context(video_id):
        logger.info("finalize on worker %s with %d results", self.request.hostname, len(results))
        failed = sorted((r for r in results if not r.get("ok")), key=lambda r: -r["height"])
        if failed:
            heights = ", ".join(f"{r['height']}p" for r in failed)
            details = "; ".join(f"{r['height']}p: {r.get('error')}" for r in failed)
            _fail(vid, f"Failed renditions: {heights}. {details}")
            return video_id

        try:
            with SessionLocal() as db:
                video = db.get(Video, vid)
                if video is None or video.status != Status.PROCESSING:
                    logger.info("video is not PROCESSING any more, not finalizing")
                    return video_id
                done = {r["height"] for r in results}
                ladder = [s for s in select_ladder(video.height, video.width) if s.height in done]
            if len(ladder) != len(done):
                raise RuntimeError("ladder does not match finished renditions")
            # Written last: players never see the master before every rendition exists.
            s3.upload_text(s3.master_key(vid), build_master_playlist(ladder))
            with SessionLocal() as db:
                res = db.execute(
                    update(Video)
                    .where(Video.id == vid, Video.status == Status.PROCESSING)
                    .values(status=Status.READY, error=None)
                )
                db.commit()
            if res.rowcount:
                logger.info("video READY with %d renditions", len(ladder))
            else:
                logger.info("video changed state while finalizing, left as is")
        except Exception as e:
            logger.exception("finalize failed")
            _fail(vid, f"Could not finish the video ({type(e).__name__})")
    return video_id


@celery_app.task(name="fail_video")
def fail_video(*args) -> None:
    """Chord error callback: runs if a rendition task gave up (or was lost).
    The video id is always the last argument, whichever errback calling style Celery uses."""
    video_id = args[-1]
    vid = uuid.UUID(video_id)
    with video_context(video_id):
        with SessionLocal() as db:
            bad = db.execute(
                select(Rendition.height, Rendition.error)
                .where(Rendition.video_id == vid, Rendition.status != Status.READY)
                .order_by(Rendition.height.desc())
            ).all()
        if bad:
            heights = ", ".join(f"{h}p" for h, _ in bad)
            details = "; ".join(f"{h}p: {e}" for h, e in bad if e)
            message = f"Failed renditions: {heights}." + (f" {details}" if details else "")
        else:
            message = "Processing was interrupted unexpectedly"
        _fail(vid, message)
