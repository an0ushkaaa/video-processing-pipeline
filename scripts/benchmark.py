#!/usr/bin/env python3
"""Upload the same N sample videos and measure how long until they are all READY.

Standard library only. Typical use (stack must be running):

    python scripts/benchmark.py --label "1 worker"
    docker compose up -d --scale worker=3
    python scripts/benchmark.py --label "3 workers"

Uploads happen first and are timed separately. The clock for "time to READY" starts when the
script calls POST /videos/{id}/complete for all videos back to back, so it measures the
processing pipeline (queue + encode), not your upload speed.
"""
import argparse
import json
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def http(method: str, url: str, body: bytes | None = None, headers: dict | None = None, timeout: int = 60):
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, (json.loads(raw) if raw[:1] in (b"{", b"[") else raw)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")


def make_samples(directory: Path, count: int, seconds: int) -> list[Path]:
    """Generate 720p test clips with ffmpeg from the worker image. Cached between runs."""
    directory.mkdir(parents=True, exist_ok=True)
    files = [directory / f"sample_{i + 1}_{seconds}s.mp4" for i in range(count)]
    for i, f in enumerate(files):
        if f.exists() and f.stat().st_size > 0:
            continue
        print(f"generating {f.name} ...", flush=True)
        cmd = [
            "docker", "compose", "run", "--rm", "--no-deps",
            "-v", f"{directory.resolve()}:/samples",
            "--entrypoint", "ffmpeg", "worker",
            "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30",
            "-f", "lavfi", "-i", f"sine=frequency={440 + 110 * i}",
            "-t", str(seconds), "-pix_fmt", "yuv420p", "-shortest",
            f"/samples/{f.name}",
        ]
        subprocess.run(cmd, cwd=ROOT, check=True)
    return files


def create_and_upload(api: str, path: Path) -> dict:
    status, created = http(
        "POST", f"{api}/videos",
        json.dumps({"title": path.name}).encode(), {"Content-Type": "application/json"},
    )
    if status != 201:
        raise RuntimeError(f"create failed for {path.name}: HTTP {status} {created}")
    t = time.monotonic()
    status, body = http(
        "PUT", created["upload_url"], path.read_bytes(),
        {"Content-Type": created["upload_headers"]["Content-Type"]}, timeout=600,
    )
    if status not in (200, 204):
        raise RuntimeError(f"upload failed for {path.name}: HTTP {status} {body}")
    return {"id": created["video_id"], "name": path.name, "upload_s": time.monotonic() - t}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--api", default="http://localhost:8000")
    p.add_argument("--videos", "-n", type=int, default=4, help="how many videos to upload (default 4)")
    p.add_argument("--seconds", type=int, default=30, help="length of generated sample clips (default 30)")
    p.add_argument("--samples-dir", type=Path, default=ROOT / ".benchmark-samples")
    p.add_argument("--label", default="run", help='free text for the results, e.g. "3 workers"')
    p.add_argument("--timeout", type=int, default=1800, help="give up after this many seconds")
    p.add_argument("--json-out", type=Path, help="append the result as one JSON line to this file")
    args = p.parse_args()
    api = args.api.rstrip("/")

    status, _ = http("GET", f"{api}/health")
    if status != 200:
        print(f"API not healthy at {api} (HTTP {status}). Is the stack running?", file=sys.stderr)
        return 2

    samples = make_samples(args.samples_dir, args.videos, args.seconds)
    print(f"uploading {len(samples)} videos ...", flush=True)
    t = time.monotonic()
    with ThreadPoolExecutor(max_workers=len(samples)) as pool:
        uploads = list(pool.map(lambda f: create_and_upload(api, f), samples))
    upload_total = time.monotonic() - t

    print("starting processing ...", flush=True)
    t0 = time.monotonic()
    for u in uploads:
        status, body = http("POST", f"{api}/videos/{u['id']}/complete")
        if status != 200:
            print(f"complete failed for {u['name']}: HTTP {status} {body}", file=sys.stderr)
            return 1

    pending = {u["id"]: u for u in uploads}
    final: dict[str, dict] = {}
    while pending and time.monotonic() - t0 < args.timeout:
        for vid in list(pending):
            status, v = http("GET", f"{api}/videos/{vid}")
            if status == 200 and v["status"] in ("READY", "FAILED"):
                v["_t"] = time.monotonic() - t0
                final[vid] = v
                del pending[vid]
        if pending:
            time.sleep(1)
    total = time.monotonic() - t0

    ready = [v for v in final.values() if v["status"] == "READY"]
    failed = [v for v in final.values() if v["status"] == "FAILED"]
    times = sorted(v["_t"] for v in ready)
    encode_sum = sum(r["encode_seconds"] or 0 for v in ready for r in v["renditions"])

    print()
    print(f"=== {args.label} ===")
    print(f"videos: {len(samples)} x {args.seconds}s 720p   ready: {len(ready)}   failed: {len(failed)}   unfinished: {len(pending)}")
    print(f"upload phase (not counted):        {upload_total:7.1f} s")
    print(f"TOTAL time to all READY:           {total:7.1f} s")
    if times:
        print(f"time to READY per video:  min {times[0]:.1f}  median {statistics.median(times):.1f}  max {times[-1]:.1f} s")
        print(f"sum of encode_seconds (all renditions, all videos): {encode_sum:.1f} s")
        print(f"throughput: {len(ready) / total * 60:.2f} videos/min  ({len(ready) * args.seconds / total:.2f}x realtime)")
    for v in failed:
        print(f"FAILED {v['title']}: {v['error']}")
    for u in pending.values():
        print(f"UNFINISHED {u['name']} (timeout {args.timeout}s)")

    if args.json_out:
        result = {
            "label": args.label, "videos": len(samples), "clip_seconds": args.seconds,
            "ready": len(ready), "failed": len(failed), "unfinished": len(pending),
            "upload_phase_s": round(upload_total, 1), "total_s": round(total, 1),
            "per_video_s": [round(x, 1) for x in times], "encode_seconds_sum": round(encode_sum, 1),
        }
        with args.json_out.open("a") as fh:
            fh.write(json.dumps(result) + "\n")
    return 0 if not failed and not pending else 1


if __name__ == "__main__":
    sys.exit(main())
