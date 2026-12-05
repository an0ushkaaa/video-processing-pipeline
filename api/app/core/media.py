"""ffprobe / ffmpeg wrappers. Always list-arg subprocess calls, never a shell."""
import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

STDERR_LIMIT = 2000


class MediaError(Exception):
    """A problem with the user's file or with ffmpeg. The message is safe to show."""


@dataclass
class ProbeResult:
    width: int
    height: int
    duration_s: float


def _tail(text: str, path: Path | None = None) -> str:
    text = (text or "").strip()
    if path is not None:
        text = text.replace(str(path), "source file")
    text = re.sub(r" @ 0x[0-9a-f]+", "", text)  # drop memory addresses from ffmpeg log prefixes
    return text[-STDERR_LIMIT:]


def probe(path: Path, timeout: int) -> ProbeResult:
    cmd = [
        "ffprobe", "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=width,height:format=duration",
        "-of", "json",
        str(path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise MediaError(f"ffprobe timed out after {timeout}s")
    if proc.returncode != 0:
        raise MediaError(f"Not a valid video file (ffprobe: {_tail(proc.stderr, path) or 'unreadable'})")
    try:
        data = json.loads(proc.stdout or "{}")
        stream = data["streams"][0]
        width, height = int(stream["width"]), int(stream["height"])
        duration = float(data["format"]["duration"])
    except (KeyError, IndexError, ValueError, TypeError):
        raise MediaError("Not a valid video file (no video stream or duration found)")
    if width <= 0 or height <= 0 or duration <= 0:
        raise MediaError("Not a valid video file (bad dimensions or duration)")
    return ProbeResult(width=width, height=height, duration_s=duration)


def pick_height(source_height: int, max_height: int) -> int:
    """480p, or the source height if smaller. Rounded down to even (h264 needs it)."""
    h = min(source_height, max_height)
    return max(2, h - (h % 2))


def bitrate_for(height: int) -> int:
    """Simple ladder: about 1.4 Mbit/s at 480p, scaled down linearly for smaller."""
    return height * 2900


def transcode_hls(src: Path, out_dir: Path, height: int, bitrate: int, threads: int, timeout: int) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg", "-hide_banner", "-nostdin", "-y",
        "-i", str(src),
        "-map", "0:v:0", "-map", "0:a:0?",
        "-vf", f"scale=-2:{height}",
        "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
        "-b:v", str(bitrate), "-maxrate", str(int(bitrate * 1.5)), "-bufsize", str(bitrate * 2),
        "-force_key_frames", "expr:gte(t,n_forced*5)",
        "-sc_threshold", "0",
        "-c:a", "aac", "-b:a", "128k", "-ac", "2",
        "-threads", str(threads),
        "-f", "hls",
        "-hls_time", "5",
        "-hls_playlist_type", "vod",
        "-hls_segment_filename", str(out_dir / "seg_%03d.ts"),
        str(out_dir / "index.m3u8"),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        raise MediaError(f"ffmpeg timed out after {timeout}s")
    if proc.returncode != 0:
        raise MediaError(f"ffmpeg failed (exit {proc.returncode}): {_tail(proc.stderr, src)}")
    if not (out_dir / "index.m3u8").exists():
        raise MediaError("ffmpeg produced no playlist")


def master_playlist(rel_playlist: str, bandwidth: int, width: int, height: int) -> str:
    return (
        "#EXTM3U\n"
        "#EXT-X-VERSION:3\n"
        f"#EXT-X-STREAM-INF:BANDWIDTH={bandwidth},RESOLUTION={width}x{height}\n"
        f"{rel_playlist}\n"
    )
