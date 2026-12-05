"""Pure functions (no I/O, no imports from the rest of the app) so they are easy to test."""
from dataclasses import dataclass

CANDIDATE_HEIGHTS = (1080, 720, 480, 360, 240)
VIDEO_BITRATES = {
    1080: 5_000_000,
    720: 2_800_000,
    480: 1_400_000,
    360: 800_000,
    240: 400_000,
}
AUDIO_BITRATE = 128_000


@dataclass(frozen=True)
class RenditionSpec:
    height: int
    width: int
    video_bitrate: int

    @property
    def bandwidth(self) -> int:
        """Value for the master playlist BANDWIDTH attribute (video + audio)."""
        return self.video_bitrate + AUDIO_BITRATE

    @property
    def playlist_path(self) -> str:
        """Path of the rendition playlist relative to master.m3u8."""
        return f"{self.height}p/index.m3u8"


def _even(n: int) -> int:
    """H.264 with 4:2:0 needs even dimensions."""
    return max(2, n - (n % 2))


def _bitrate_for(height: int) -> int:
    if height in VIDEO_BITRATES:
        return VIDEO_BITRATES[height]
    # Not a standard rung (only used for sources below 240p): scale the 240p bitrate.
    return max(50_000, round(VIDEO_BITRATES[240] * height / 240, -3))


def _width_for(height: int, source_width: int | None, source_height: int) -> int:
    if source_width is None:
        source_width = round(source_height * 16 / 9)  # assume 16:9 when unknown
    return _even(round(source_width * height / source_height))


def select_ladder(source_height: int, source_width: int | None = None) -> list[RenditionSpec]:
    """Renditions to encode, highest first.

    - Candidates are 1080/720/480/360/240.
    - Never upscale: a candidate taller than the source is dropped.
    - If no candidate fits (source shorter than 240), use the source height itself.
    """
    if source_height < 2:
        raise ValueError("source_height must be at least 2")

    heights = [h for h in CANDIDATE_HEIGHTS if h <= source_height]
    if not heights:
        heights = [_even(source_height)]

    return [
        RenditionSpec(
            height=h,
            width=_width_for(h, source_width, source_height),
            video_bitrate=_bitrate_for(h),
        )
        for h in heights
    ]


def build_master_playlist(renditions: list[RenditionSpec]) -> str:
    """HLS master playlist. Lowest bandwidth first, which is what players expect."""
    if not renditions:
        raise ValueError("need at least one rendition")
    lines = ["#EXTM3U", "#EXT-X-VERSION:3"]
    for r in sorted(renditions, key=lambda r: r.bandwidth):
        lines.append(f"#EXT-X-STREAM-INF:BANDWIDTH={r.bandwidth},RESOLUTION={r.width}x{r.height}")
        lines.append(r.playlist_path)
    return "\n".join(lines) + "\n"
