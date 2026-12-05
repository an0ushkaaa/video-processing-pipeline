import unittest

from app.core.ladder import AUDIO_BITRATE, RenditionSpec, build_master_playlist, select_ladder


def heights(ladder):
    return [r.height for r in ladder]


class SelectLadderTests(unittest.TestCase):
    def test_1080_source_gets_full_ladder(self):
        self.assertEqual(heights(select_ladder(1080)), [1080, 720, 480, 360, 240])

    def test_720_source(self):
        self.assertEqual(heights(select_ladder(720)), [720, 480, 360, 240])

    def test_360_source_has_nothing_above_360(self):
        self.assertEqual(heights(select_ladder(360)), [360, 240])

    def test_never_upscales(self):
        for src in (240, 300, 479, 500, 719, 1000, 1079, 1440, 2160):
            self.assertTrue(all(h <= max(src, 1080) for h in heights(select_ladder(src))))
            self.assertTrue(all(h <= src for h in heights(select_ladder(src))))

    def test_between_rungs_drops_taller_ones(self):
        self.assertEqual(heights(select_ladder(500)), [480, 360, 240])

    def test_4k_is_capped_at_1080(self):
        self.assertEqual(heights(select_ladder(2160)), [1080, 720, 480, 360, 240])

    def test_source_below_smallest_candidate_uses_source_height(self):
        self.assertEqual(heights(select_ladder(180)), [180])

    def test_odd_tiny_source_height_is_made_even(self):
        self.assertEqual(heights(select_ladder(181)), [180])

    def test_bitrates_decrease_with_height(self):
        rates = [r.video_bitrate for r in select_ladder(1080)]
        self.assertEqual(rates, sorted(rates, reverse=True))
        self.assertEqual(len(set(rates)), len(rates))

    def test_width_follows_source_aspect_ratio_and_is_even(self):
        ladder = select_ladder(720, source_width=1280)
        self.assertEqual([(r.width, r.height) for r in ladder], [(1280, 720), (852, 480), (640, 360), (426, 240)])
        for r in select_ladder(720, source_width=1001):
            self.assertEqual(r.width % 2, 0)

    def test_width_assumes_16_9_when_unknown(self):
        self.assertEqual(select_ladder(720)[0].width, 1280)

    def test_invalid_height(self):
        with self.assertRaises(ValueError):
            select_ladder(0)


class MasterPlaylistTests(unittest.TestCase):
    def setUp(self):
        self.ladder = select_ladder(720, source_width=1280)
        self.text = build_master_playlist(self.ladder)
        self.lines = self.text.splitlines()

    def test_header_and_trailing_newline(self):
        self.assertEqual(self.lines[0], "#EXTM3U")
        self.assertTrue(self.text.endswith("\n"))

    def test_one_stream_entry_per_rendition(self):
        self.assertEqual(sum(l.startswith("#EXT-X-STREAM-INF") for l in self.lines), len(self.ladder))

    def test_bandwidth_and_resolution_present(self):
        self.assertIn("#EXT-X-STREAM-INF:BANDWIDTH=%d,RESOLUTION=1280x720" % (2_800_000 + AUDIO_BITRATE), self.lines)
        self.assertIn("#EXT-X-STREAM-INF:BANDWIDTH=%d,RESOLUTION=426x240" % (400_000 + AUDIO_BITRATE), self.lines)

    def test_uri_follows_each_stream_inf(self):
        for i, line in enumerate(self.lines):
            if line.startswith("#EXT-X-STREAM-INF"):
                self.assertTrue(self.lines[i + 1].endswith("p/index.m3u8"))

    def test_deterministic_relative_paths(self):
        for h in (720, 480, 360, 240):
            self.assertIn(f"{h}p/index.m3u8", self.lines)

    def test_sorted_lowest_bandwidth_first(self):
        bws = [int(l.split("BANDWIDTH=")[1].split(",")[0]) for l in self.lines if l.startswith("#EXT-X-STREAM-INF")]
        self.assertEqual(bws, sorted(bws))

    def test_single_rendition(self):
        text = build_master_playlist([RenditionSpec(height=180, width=320, video_bitrate=300_000)])
        self.assertIn("RESOLUTION=320x180", text)
        self.assertIn("180p/index.m3u8", text)

    def test_empty_is_rejected(self):
        with self.assertRaises(ValueError):
            build_master_playlist([])


if __name__ == "__main__":
    unittest.main()
