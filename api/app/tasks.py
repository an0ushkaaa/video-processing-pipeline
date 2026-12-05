import logging
import shutil
import tempfile
import time
import uuid
from pathlib import Path

from sqlalchemy import select, update

from app.core import media, s3
from app.core.ladder import build_master_playlist, select_ladder
from app.core.celery_app import celery_app
from app.core.config import get_settings
from app.core.logging import video_context
from app.db.session import SessionLocal
from app.models import Rendition, Status, Video

logger = logging.getLogger("streamforge.worker")


def _fail(video_id: uuid.UUID, message: str) -> None:
    logger.error("processing failed: %s", message)
    with SessionLocal() as db:
        db.execute(update(Video).where(Video.id == video_id).values(status=Status.FAILED, error=message))
        db.execute(
            update(Rendition)
            .where(Rendition.video_id == video_id, Rendition.status == Status.PROCESSING)
            .values(status=Status.FAILED, error=message)
        )
        db.commit()


@celery_app.task(name="process_video")
def process_video(video_id: str) -> str:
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
                # Redelivered after finishing, or never confirmed: nothing to do.
                logger.info("status is %s, skipping", video.status.value)
                return video_id
            # PROCESSING is allowed here so a job redelivered after a worker crash can retry.
            video.status = Status.PROCESSING
            video.error = None
            db.commit()

        work = Path(tempfile.mkdtemp(prefix=f"sf-{video_id}-"))
        try:
            src = work / "source.mp4"
            s3.download_source(vid, src)
            logger.info("downloaded source (%s bytes)", src.stat().st_size)

            info = media.probe(src, settings.ffprobe_timeout_seconds)
            logger.info("probed %sx%s %.1fs", info.width, info.height, info.duration_s)
            with SessionLocal() as db:
                db.execute(
                    update(Video).where(Video.id == vid).values(
                        width=info.width, height=info.height, duration_s=info.duration_s
                    )
                )
                db.commit()

            ladder = select_ladder(info.height, info.width)
            logger.info("ladder: %s", [r.height for r in ladder])

            with SessionLocal() as db:
                for spec in ladder:
                    rend = db.scalar(select(Rendition).where(Rendition.video_id == vid, Rendition.height == spec.height))
                    if rend is None:
                        db.add(Rendition(video_id=vid, height=spec.height, video_bitrate=spec.video_bitrate))
                    else:
                        rend.video_bitrate = spec.video_bitrate
                        rend.status = Status.CREATED
                        rend.error = None
                db.commit()

            # One rendition at a time: a single ffmpeg already uses the CPU threads.
            for spec in ladder:
                with SessionLocal() as db:
                    rend = db.scalar(select(Rendition).where(Rendition.video_id == vid, Rendition.height == spec.height))
                    rend.status = Status.PROCESSING
                    rend.attempts = (rend.attempts or 0) + 1
                    db.commit()

                prefix = s3.rendition_prefix(vid, spec.height)
                out_dir = work / f"{spec.height}p"
                started = time.monotonic()
                media.transcode_hls(
                    src, out_dir, spec.height, spec.video_bitrate, settings.ffmpeg_threads, settings.ffmpeg_timeout_seconds
                )
                encode_seconds = time.monotonic() - started
                logger.info("transcoded %sp in %.1fs", spec.height, encode_seconds)

                files = sorted(out_dir.iterdir())
                for f in files:
                    s3.upload_file(f, f"{prefix}/{f.name}")
                logger.info("uploaded %sp (%d files)", spec.height, len(files))
                shutil.rmtree(out_dir, ignore_errors=True)  # free disk before the next rendition

                with SessionLocal() as db:
                    db.execute(
                        update(Rendition)
                        .where(Rendition.video_id == vid, Rendition.height == spec.height)
                        .values(status=Status.READY, playlist_key=f"{prefix}/index.m3u8", encode_seconds=encode_seconds)
                    )
                    db.commit()

            # The master playlist goes last: players never see it before every rendition exists.
            s3.upload_text(s3.master_key(vid), build_master_playlist(ladder))

            with SessionLocal() as db:
                db.execute(update(Video).where(Video.id == vid).values(status=Status.READY, error=None))
                db.commit()
            logger.info("video READY with %d renditions", len(ladder))
        except media.MediaError as e:
            _fail(vid, str(e))
        except Exception as e:
            logger.exception("unexpected error")
            _fail(vid, f"Unexpected error while processing ({type(e).__name__})")
        finally:
            shutil.rmtree(work, ignore_errors=True)
    return video_id
