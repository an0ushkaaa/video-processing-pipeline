import logging
import shutil
import tempfile
import time
import uuid
from pathlib import Path

from celery import chord, group
from sqlalchemy import select, update

from app.core import media, s3
from app.core.celery_app import celery_app
from app.core.config import get_settings
from app.core.ladder import build_master_playlist, select_ladder
from app.core.logging import video_context
from app.db.session import SessionLocal
from app.models import Rendition, Status, Video

logger = logging.getLogger("streamforge.worker")


def _fail(video_id: uuid.UUID, message: str) -> None:
    logger.error("processing failed: %s", message)
    with SessionLocal() as db:
        db.execute(update(Video).where(Video.id == video_id).values(status=Status.FAILED, error=message[:4000]))
        db.execute(
            update(Rendition)
            .where(Rendition.video_id == video_id, Rendition.status.in_([Status.CREATED, Status.PROCESSING]))
            .values(status=Status.FAILED, error="Video failed before this rendition finished")
        )
        db.commit()


@celery_app.task(name="process_video")
def process_video(video_id: str) -> str:
    """Probe, pick the ladder, create rendition rows, then fan out one task per rendition."""
    vid = uuid.UUID(video_id)
    settings = get_settings()
    with video_context(video_id):
        logger.info("received video_id=%s", video_id)

        with SessionLocal() as db:
            video = db.get(Video, vid)
            if video is None:
                logger.error("video row not found, dropping job")
                return video_id
            if video.status not in (Status.UPLOADED, Status.PROCESSING):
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
                    else:
                        rend.video_bitrate = spec.video_bitrate
                        rend.status = Status.CREATED
                        rend.error = None
                db.commit()

            # Fan out. The callback gets the list of transcode results as its FIRST argument,
            # then the extra args given to .s(). We do not wait here: the chord is async.
            header = group(transcode_rendition.s(video_id, spec.height) for spec in ladder)
            callback = finalize_video.s(video_id).on_error(fail_video.s(video_id))
            chord(header)(callback)
            logger.info("dispatched %d rendition tasks", len(ladder))
        except media.MediaError as e:
            _fail(vid, str(e))
        except Exception as e:
            logger.exception("unexpected error")
            _fail(vid, f"Unexpected error while starting processing ({type(e).__name__})")
        finally:
            shutil.rmtree(work, ignore_errors=True)
    return video_id


@celery_app.task(name="transcode_rendition", bind=True)
def transcode_rendition(self, video_id: str, height: int) -> dict:
    """Encode ONE rendition. Never raises: the result dict tells finalize_video what happened,
    because a raised exception would stop the chord from calling its callback."""
    vid = uuid.UUID(video_id)
    settings = get_settings()
    worker = self.request.hostname
    with video_context(video_id):
        with SessionLocal() as db:
            rend = db.scalar(select(Rendition).where(Rendition.video_id == vid, Rendition.height == height))
            if rend is None:
                logger.error("rendition %sp row missing (worker %s)", height, worker)
                return {"height": height, "ok": False, "error": "rendition row missing"}
            if rend.status == Status.READY:
                logger.info("rendition %sp already READY, skipping (worker %s)", height, worker)
                return {"height": height, "ok": True, "error": None}
            bitrate = rend.video_bitrate
            rend.status = Status.PROCESSING
            rend.attempts = (rend.attempts or 0) + 1
            rend.error = None
            db.commit()

        logger.info("rendition %sp started on worker %s", height, worker)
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
        except Exception as e:
            logger.exception("unexpected error in rendition %sp", height)
            message = f"Unexpected error ({type(e).__name__})"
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
            _fail(vid, f"Failed renditions: {heights}. {details}"[:4000])
            return video_id

        try:
            with SessionLocal() as db:
                video = db.get(Video, vid)
                if video is None:
                    logger.error("video row not found")
                    return video_id
                done = {r["height"] for r in results}
                ladder = [s for s in select_ladder(video.height, video.width) if s.height in done]
            if len(ladder) != len(done):
                raise RuntimeError("ladder does not match finished renditions")
            # Written last: players never see the master before every rendition exists.
            s3.upload_text(s3.master_key(vid), build_master_playlist(ladder))
            with SessionLocal() as db:
                db.execute(update(Video).where(Video.id == vid).values(status=Status.READY, error=None))
                db.commit()
            logger.info("video READY with %d renditions", len(ladder))
        except Exception as e:
            logger.exception("finalize failed")
            _fail(vid, f"Could not finish the video ({type(e).__name__})")
    return video_id


@celery_app.task(name="fail_video")
def fail_video(*args) -> None:
    """Chord error callback: runs if the chord itself breaks (e.g. a task was lost).
    The video id is always the last argument, whichever errback calling style Celery uses."""
    video_id = args[-1]
    with video_context(video_id):
        _fail(uuid.UUID(video_id), "Processing was interrupted unexpectedly")
