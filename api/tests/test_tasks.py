"""Task tests. They need the app's dependencies and env vars, so run them in the worker image:

    docker compose run --rm --no-deps worker python -m unittest discover -s tests -t .

A throwaway in-memory SQLite database replaces Postgres; S3 and ffmpeg are faked.
"""
import unittest
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from sqlalchemy import create_engine, func, select, update
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import tasks
from app.core import media, stuck
from app.core.celery_app import celery_app
from app.core.config import get_settings
from app.db.base import Base
from app.models import Rendition, Status, Video


class DbTestCase(unittest.TestCase):
    def setUp(self):
        engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
        Base.metadata.create_all(engine)
        self.Session = sessionmaker(bind=engine, expire_on_commit=False)
        self.uploaded: set[str] = set()
        self.encodes = 0

        def download(video_id, dest):
            Path(dest).write_bytes(b"source")

        def transcode(src, out_dir, height, bitrate, threads, timeout):
            self.encodes += 1
            out_dir.mkdir(parents=True)
            (out_dir / "index.m3u8").write_text("#EXTM3U")
            (out_dir / "seg_000.ts").write_bytes(b"ts")

        self.transcode = transcode
        patches = [
            patch.object(tasks, "SessionLocal", self.Session),
            patch.object(tasks.s3, "download_source", side_effect=download),
            patch.object(tasks.s3, "upload_file", side_effect=lambda path, key: self.uploaded.add(key)),
            patch.object(tasks.s3, "upload_text", side_effect=lambda key, text: self.uploaded.add(key)),
            patch.object(tasks.s3, "object_exists", side_effect=lambda key: key in self.uploaded),
            patch.object(tasks.media, "transcode_hls", side_effect=transcode),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def make_video(self, status=Status.PROCESSING, heights=(480,), updated_ago=None):
        vid = uuid.uuid4()
        with self.Session() as db:
            db.add(Video(id=vid, title="t", status=status, source_key="k", width=1280, height=720))
            for h in heights:
                db.add(Rendition(video_id=vid, height=h, video_bitrate=1_000_000, status=Status.CREATED))
            db.commit()
            if updated_ago is not None:
                old = datetime.now(timezone.utc) - timedelta(seconds=updated_ago)
                db.execute(update(Video).where(Video.id == vid).values(updated_at=old))
                db.commit()
        return vid

    def video(self, vid):
        with self.Session() as db:
            return db.get(Video, vid)

    def rends(self, vid):
        with self.Session() as db:
            return {r.height: r for r in db.scalars(select(Rendition).where(Rendition.video_id == vid))}

    def run_rendition(self, vid, height=480):
        return tasks.transcode_rendition.apply(args=[str(vid), height]).get()


class IdempotencyTests(DbTestCase):
    def test_second_run_is_skipped_and_gives_same_result(self):
        vid = self.make_video()
        first = self.run_rendition(vid)
        second = self.run_rendition(vid)
        self.assertEqual(first, second)
        self.assertEqual(first, {"height": 480, "ok": True, "error": None})
        self.assertEqual(self.encodes, 1)
        with self.Session() as db:
            self.assertEqual(db.scalar(select(func.count()).select_from(Rendition)), 1)
        r = self.rends(vid)[480]
        self.assertEqual((r.status, r.attempts), (Status.READY, 1))
        self.assertIn(f"videos/{vid}/480p/index.m3u8", self.uploaded)

    def test_ready_row_with_missing_playlist_is_encoded_again(self):
        vid = self.make_video()
        self.run_rendition(vid)
        self.uploaded.clear()  # playlist vanished from storage
        self.assertTrue(self.run_rendition(vid)["ok"])
        self.assertEqual(self.encodes, 2)
        self.assertEqual(self.rends(vid)[480].attempts, 2)

    def test_redelivery_of_a_half_done_rendition_is_encoded(self):
        vid = self.make_video()
        with self.Session() as db:  # what a killed worker leaves behind
            db.execute(update(Rendition).where(Rendition.video_id == vid).values(status=Status.PROCESSING, attempts=1))
            db.commit()
        self.assertTrue(self.run_rendition(vid)["ok"])
        r = self.rends(vid)[480]
        self.assertEqual((r.status, r.attempts), (Status.READY, 2))


class FailureTests(DbTestCase):
    def test_media_error_gives_failed_result_and_row(self):
        vid = self.make_video()
        with patch.object(tasks.media, "transcode_hls", side_effect=media.MediaError("ffmpeg failed (exit 1): bad")):
            result = self.run_rendition(vid)
        self.assertFalse(result["ok"])
        self.assertIn("ffmpeg failed", result["error"])
        r = self.rends(vid)[480]
        self.assertEqual((r.status, r.attempts), (Status.FAILED, 1))
        self.assertIn("ffmpeg failed", r.error)

    def test_on_failure_marks_rendition_failed_with_error(self):
        vid = self.make_video(heights=(480, 360))
        tasks.transcode_rendition.on_failure(RuntimeError("boom"), "tid", [str(vid), 480], {}, None)
        r = self.rends(vid)
        self.assertEqual(r[480].status, Status.FAILED)
        self.assertIn("RuntimeError", r[480].error)
        self.assertEqual(r[360].status, Status.CREATED)

    def test_on_failure_does_not_touch_a_ready_rendition(self):
        vid = self.make_video()
        self.run_rendition(vid)
        tasks.transcode_rendition.on_failure(RuntimeError("late"), "tid", [str(vid), 480], {}, None)
        self.assertEqual(self.rends(vid)[480].status, Status.READY)

    def test_process_video_on_failure_marks_video_failed(self):
        vid = self.make_video(status=Status.UPLOADED)
        tasks.process_video.on_failure(ConnectionError("x"), "tid", [str(vid)], {}, None)
        v = self.video(vid)
        self.assertEqual(v.status, Status.FAILED)
        self.assertIn("ConnectionError", v.error)

    def test_corrupt_file_ends_failed_not_processing(self):
        vid = self.make_video(status=Status.UPLOADED, heights=())
        with patch.object(tasks.media, "probe", side_effect=media.MediaError("Not a valid video file (moov atom not found)")):
            tasks.process_video.apply(args=[str(vid)]).get()
        v = self.video(vid)
        self.assertEqual(v.status, Status.FAILED)
        self.assertIn("Not a valid video file", v.error)

    def test_fail_video_lists_unfinished_heights(self):
        vid = self.make_video(heights=(720, 480, 360))
        with self.Session() as db:
            db.execute(update(Rendition).where(Rendition.height == 720).values(status=Status.READY))
            db.execute(update(Rendition).where(Rendition.height == 480).values(status=Status.FAILED, error="boom"))
            db.commit()
        tasks.fail_video.run("request", "exc", "tb", str(vid))
        v = self.video(vid)
        self.assertEqual(v.status, Status.FAILED)
        self.assertIn("480p, 360p", v.error)
        self.assertNotIn("720p", v.error)

    def test_failure_cannot_turn_a_ready_video_back_to_failed(self):
        vid = self.make_video(status=Status.READY)
        tasks.fail_video.run("request", "exc", "tb", str(vid))
        self.assertEqual(self.video(vid).status, Status.READY)


class FinalizeTests(DbTestCase):
    def test_finalize_marks_ready_once_and_writes_master(self):
        vid = self.make_video(heights=(720, 480))
        results = [{"height": 720, "ok": True, "error": None}, {"height": 480, "ok": True, "error": None}]
        tasks.finalize_video.apply(args=[results, str(vid)]).get()
        self.assertEqual(self.video(vid).status, Status.READY)
        self.assertIn(f"videos/{vid}/master.m3u8", self.uploaded)

    def test_finalize_with_a_failed_rendition_fails_and_writes_no_master(self):
        vid = self.make_video(heights=(720, 480))
        results = [{"height": 720, "ok": True, "error": None}, {"height": 480, "ok": False, "error": "boom"}]
        tasks.finalize_video.apply(args=[results, str(vid)]).get()
        v = self.video(vid)
        self.assertEqual(v.status, Status.FAILED)
        self.assertIn("480p", v.error)
        self.assertNotIn(f"videos/{vid}/master.m3u8", self.uploaded)

    def test_finalize_does_not_resurrect_a_failed_video(self):
        vid = self.make_video(status=Status.FAILED)
        tasks.finalize_video.apply(args=[[{"height": 480, "ok": True, "error": None}], str(vid)]).get()
        self.assertEqual(self.video(vid).status, Status.FAILED)
        self.assertNotIn(f"videos/{vid}/master.m3u8", self.uploaded)


class StuckGuardTests(DbTestCase):
    def test_old_processing_video_is_failed(self):
        vid = self.make_video(updated_ago=500)
        with self.Session() as db:
            ids = stuck.fail_stuck_videos(db, 300)
        self.assertEqual(ids, [vid])
        v = self.video(vid)
        self.assertEqual(v.status, Status.FAILED)
        self.assertIn("300s", v.error)
        self.assertEqual(self.rends(vid)[480].status, Status.FAILED)

    def test_recent_processing_video_is_left_alone(self):
        vid = self.make_video(updated_ago=10)
        with self.Session() as db:
            self.assertEqual(stuck.fail_stuck_videos(db, 300), [])
        self.assertEqual(self.video(vid).status, Status.PROCESSING)

    def test_other_statuses_are_left_alone(self):
        ids = [self.make_video(status=s, updated_ago=99999) for s in (Status.CREATED, Status.UPLOADED, Status.READY)]
        with self.Session() as db:
            self.assertEqual(stuck.fail_stuck_videos(db, 300), [])
        self.assertEqual([self.video(i).status for i in ids], [Status.CREATED, Status.UPLOADED, Status.READY])

    def test_can_check_a_single_video(self):
        a, b = self.make_video(updated_ago=500), self.make_video(updated_ago=500)
        with self.Session() as db:
            self.assertEqual(stuck.fail_stuck_videos(db, 300, a), [a])
        self.assertEqual(self.video(b).status, Status.PROCESSING)

    def test_ready_rendition_keeps_its_status(self):
        vid = self.make_video(heights=(480, 360), updated_ago=500)
        with self.Session() as db:
            db.execute(update(Rendition).where(Rendition.height == 480).values(status=Status.READY))
            db.commit()
            stuck.fail_stuck_videos(db, 300)
        r = self.rends(vid)
        self.assertEqual((r[480].status, r[360].status), (Status.READY, Status.FAILED))


class ConfigTests(unittest.TestCase):
    def test_celery_reliability_settings(self):
        conf = celery_app.conf
        self.assertTrue(conf.task_acks_late)
        self.assertTrue(conf.task_reject_on_worker_lost)
        self.assertEqual(conf.worker_prefetch_multiplier, 1)
        self.assertEqual(
            conf.broker_transport_options["visibility_timeout"], get_settings().visibility_timeout_seconds
        )

    def test_visibility_timeout_is_above_longest_encode(self):
        s = get_settings()
        self.assertGreater(s.visibility_timeout_seconds, s.ffmpeg_timeout_seconds)

    def test_retry_with_exponential_backoff_and_max_3(self):
        for task in (tasks.transcode_rendition, tasks.process_video):
            self.assertEqual(task.max_retries, 3)
            self.assertTrue(task.retry_backoff)
            self.assertTrue(issubclass(ConnectionError, task.autoretry_for))
            self.assertFalse(issubclass(media.MediaError, task.autoretry_for))


if __name__ == "__main__":
    unittest.main()
