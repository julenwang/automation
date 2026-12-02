"""Unit tests for state persistence, cooldowns, and source link parsing."""

import tempfile
import unittest
from pathlib import Path

from src.download import clean_manga_folder_name, match_volumes
from src.hosts import parse_cooldown_text, sanitize_filename
from src.sources import MangaZipSource, filter_host_links
from src.state import DownloadState


class TestDownloadState(unittest.TestCase):
    def test_completed_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            state = DownloadState(state_path)
            url = "https://dailyuploads.net/abc123/vol01.rar"
            self.assertFalse(state.is_done(url))

            state.mark_done(url, "/tmp/vol01.rar")
            reloaded = DownloadState(state_path)
            self.assertTrue(reloaded.is_done(url))

    def test_cooldown_210s(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = DownloadState(Path(tmp) / "state.json")
            self.assertEqual(state.remaining_cooldown("dailyuploads", 210, now=1000.0), 0.0)

            state.record_download_time("dailyuploads", ts=1000.0)
            self.assertAlmostEqual(
                state.remaining_cooldown("dailyuploads", 210, now=1060.0), 150.0
            )
            self.assertEqual(
                state.remaining_cooldown("dailyuploads", 210, now=1210.0), 0.0
            )


class TestMangaZipSource(unittest.TestCase):
    def test_build_detail_url(self) -> None:
        src = MangaZipSource()
        self.assertEqual(
            src.build_detail_url("スノードームタウン"),
            "https://manga-zip.info/dl/%E3%82%B9%E3%83%8E%E3%83%BC%E3%83%89%E3%83%BC%E3%83%A0%E3%82%BF%E3%82%A6%E3%83%B3/",
        )
        direct = "https://ww37.manga-zip.app/dl/test/"
        self.assertEqual(src.build_detail_url(direct), direct)

    def test_filter_host_links_deduplicates_and_filters(self) -> None:
        hrefs = [
            "https://katfile.co/111/v1.rar.html",
            "https://dailyuploads.net/aaa/v1.rar",
            "https://frdl.io/bbb/v1.rar.html",
            "https://dailyuploads.net/aaa/v1.rar",
            "https://dailyuploads.net/ccc/v2.rar",
            "https://notdailyuploads.net/ddd/v3.rar",
        ]
        self.assertEqual(
            filter_host_links(hrefs, "dailyuploads"),
            [
                "https://dailyuploads.net/aaa/v1.rar",
                "https://dailyuploads.net/ccc/v2.rar",
            ],
        )

    def test_sanitize_filename(self) -> None:
        self.assertEqual(sanitize_filename('a/b:c*?"<>|d.rar'), "a_b_c_d.rar")

    def test_parse_cooldown_text(self) -> None:
        self.assertEqual(
            parse_cooldown_text("You have to wait 37 seconds till next download"),
            37,
        )
        self.assertEqual(
            parse_cooldown_text("You have to wait 3 minutes, 12 seconds till next download"),
            192,
        )
        self.assertIsNone(parse_cooldown_text("Create Download Link"))

    def test_match_volumes(self) -> None:
        links = [
            "https://dailyuploads.net/aaa/Chirachira_v01.rar",
            "https://dailyuploads.net/bbb/Chirachira_v08.rar",
            "https://dailyuploads.net/ccc/Chirachira_v09.rar",
        ]
        self.assertEqual(
            match_volumes(links, ["08"]),
            ["https://dailyuploads.net/bbb/Chirachira_v08.rar"],
        )
        self.assertEqual(
            match_volumes(links, ["8"]),
            ["https://dailyuploads.net/bbb/Chirachira_v08.rar"],
        )

    def test_clean_manga_folder_name(self) -> None:
        self.assertEqual(
            clean_manga_folder_name("チラチラ", "チラチラ raw 第01-08巻 [Chirachira vol 01-08] zip rar"),
            "チラチラ",
        )
        self.assertEqual(
            clean_manga_folder_name(
                "https://ww37.manga-zip.app/dl/%E3%83%81%E3%83%A9%E3%83%81%E3%83%A9/",
                "チラチラ raw 第01-08巻 [Chirachira vol 01-08] zip rar",
            ),
            "チラチラ",
        )


if __name__ == "__main__":
    unittest.main()
