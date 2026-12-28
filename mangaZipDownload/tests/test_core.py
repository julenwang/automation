"""Unit tests for state persistence, cooldowns, and source link parsing."""

import asyncio
import tempfile
import unicodedata
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from src.download import (
    bring_page_to_front,
    build_parser,
    clean_manga_folder_name,
    load_or_create_fingerprint,
    match_volumes,
    notify_completion,
    notify_telegram,
    prefer_clean_volume_links,
)
from src.hosts import ensure_output_dir, parse_cooldown_text, sanitize_filename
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

    def test_ensure_output_dir_resolves_nfd_on_file_exists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            nfd_dir = parent / unicodedata.normalize("NFD", "まどろみバーメイド")
            nfd_dir.mkdir()
            nfc_dir = parent / unicodedata.normalize("NFC", "まどろみバーメイド")

            # Always resolves to the on-disk NFD directory even without mkdir failing.
            self.assertEqual(ensure_output_dir(nfc_dir), nfd_dir)

            orig_mkdir = Path.mkdir

            def _fake_mkdir(self, *args, **kwargs):
                if self == nfc_dir:
                    raise FileExistsError(17, "File exists", str(self))
                return orig_mkdir(self, *args, **kwargs)

            with patch.object(Path, "mkdir", _fake_mkdir):
                resolved = ensure_output_dir(nfc_dir)
            self.assertEqual(resolved, nfd_dir)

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

    def test_prefer_clean_volume_links(self) -> None:
        links = [
            "https://dailyuploads.net/111/Chirachira_v01_fix.rar",
            "https://dailyuploads.net/222/Chirachira_v01.rar",
            "https://dailyuploads.net/333/Chirachira_v02(1).rar",
            "https://dailyuploads.net/444/Chirachira_v02_[repack].rar",
            "https://dailyuploads.net/555/Chirachira_v03.rar.html",
            "https://dailyuploads.net/666/Chirachira_v03.rar",
        ]
        self.assertEqual(
            prefer_clean_volume_links(links),
            [
                "https://dailyuploads.net/222/Chirachira_v01.rar",
                "https://dailyuploads.net/333/Chirachira_v02(1).rar",
                "https://dailyuploads.net/666/Chirachira_v03.rar",
            ],
        )

    def test_prefer_clean_volume_links_numeric_and_oneshot(self) -> None:
        links = [
            "https://dailyuploads.net/111/Area_88_01_fix.rar",
            "https://dailyuploads.net/222/Area_88_02.rar",
            "https://dailyuploads.net/333/OneShot(1).rar",
            "https://dailyuploads.net/444/OneShot.rar",
            "https://dailyuploads.net/555/Manga_v01.rar",
            "https://dailyuploads.net/666/Manga_v01-02.rar",
        ]
        self.assertEqual(
            prefer_clean_volume_links(links),
            [
                "https://dailyuploads.net/111/Area_88_01_fix.rar",
                "https://dailyuploads.net/222/Area_88_02.rar",
                "https://dailyuploads.net/444/OneShot.rar",
                "https://dailyuploads.net/666/Manga_v01-02.rar",
            ],
        )

    def test_bundle_priority_and_reverse_search(self) -> None:
        # 11-13b > 11-13 > 11 > 11b
        all_four = [
            "https://dailyuploads.net/1/Manga_v11b.rar",
            "https://dailyuploads.net/2/Manga_v11.rar",
            "https://dailyuploads.net/3/Manga_v12.rar",
            "https://dailyuploads.net/4/Manga_v13.rar",
            "https://dailyuploads.net/5/Manga_v11-13.rar",
            "https://dailyuploads.net/6/Manga_v11-13b.rar",
        ]
        self.assertEqual(
            prefer_clean_volume_links(all_four),
            ["https://dailyuploads.net/6/Manga_v11-13b.rar"],
        )

        # Without 11-13b, 11-13 still beats single volumes 11, 12, 13
        without_suffixed_bundle = all_four[:-1]
        self.assertEqual(
            prefer_clean_volume_links(without_suffixed_bundle),
            ["https://dailyuploads.net/5/Manga_v11-13.rar"],
        )

        # Overlapping bundles: v01-02 is pruned when v01-03A covers 1-3
        overlapping = [
            "https://dailyuploads.net/a/Roze_v01-02.rar",
            "https://dailyuploads.net/b/Roze_v01-03A.rar",
            "https://dailyuploads.net/c/Roze_v04.rar",
            "https://dailyuploads.net/d/Roze_v05-06.rar",
        ]
        self.assertEqual(
            prefer_clean_volume_links(overlapping),
            [
                "https://dailyuploads.net/b/Roze_v01-03A.rar",
                "https://dailyuploads.net/c/Roze_v04.rar",
                "https://dailyuploads.net/d/Roze_v05-06.rar",
            ],
        )

        # Back-to-front tie breaking: later item in list wins when tier/suffix match
        ties = [
            "https://dailyuploads.net/old/Manga_v11.rar",
            "https://dailyuploads.net/new/Manga_v11.rar",
        ]
        self.assertEqual(
            prefer_clean_volume_links(ties),
            ["https://dailyuploads.net/new/Manga_v11.rar"],
        )

    def test_cross_prefix_bundle_prunes_single_volume(self) -> None:
        links = [
            "https://dailyuploads.net/9whozbnyl6gv/A_Wonderful_New_World_18.rar",
            "https://dailyuploads.net/ojayc4dlfd3s/Subarashikishinsekai_18-20.rar",
        ]
        self.assertEqual(
            prefer_clean_volume_links(links, group_by_prefix=False),
            ["https://dailyuploads.net/ojayc4dlfd3s/Subarashikishinsekai_18-20.rar"],
        )

    def test_match_volumes_includes_bundle_range(self) -> None:
        links = [
            "https://dailyuploads.net/1/Manga_v10.rar",
            "https://dailyuploads.net/2/Manga_v11-13.rar",
        ]
        self.assertEqual(
            match_volumes(links, ["12"]),
            ["https://dailyuploads.net/2/Manga_v11-13.rar"],
        )

    def test_output_path_cli_options(self) -> None:
        parser = build_parser()
        self.assertEqual(parser.parse_args([]).output, "/Volumes/DownloadsRAID0/epubs")
        self.assertEqual(parser.parse_args(["--output", "/tmp/manga"]).output, "/tmp/manga")
        self.assertEqual(parser.parse_args(["-o", "/tmp/o"]).output, "/tmp/o")
        self.assertEqual(parser.parse_args(["--dir", "/tmp/d"]).output, "/tmp/d")
        self.assertEqual(parser.parse_args([]).delay, 70)
        self.assertTrue(parser.parse_args([]).notify)
        self.assertFalse(parser.parse_args(["--no-notify"]).notify)
        self.assertFalse(parser.parse_args([]).headless)
        self.assertTrue(parser.parse_args(["--headless"]).headless)
        self.assertTrue(parser.parse_args([]).tg_notify)
        self.assertFalse(parser.parse_args(["--no-tg-notify"]).tg_notify)
        self.assertTrue(parser.parse_args([]).profile_dir.endswith(".camoufox_profile"))
        self.assertEqual(parser.parse_args(["--profile-dir", "/tmp/prof"]).profile_dir, "/tmp/prof")
        self.assertFalse(parser.parse_args([]).random_fingerprint)
        self.assertTrue(parser.parse_args(["--random-fingerprint"]).random_fingerprint)

    def test_load_or_create_fingerprint_persists_and_rotates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prof = Path(tmp)
            with patch("src.download.generate_fingerprint", side_effect=[{"id": 1}, {"id": 2}]) as mock_gen:
                fp1 = load_or_create_fingerprint(prof)
                fp2 = load_or_create_fingerprint(prof)
                fp3 = load_or_create_fingerprint(prof, randomize=True)
            self.assertEqual(fp1, {"id": 1})
            self.assertEqual(fp2, {"id": 1})
            self.assertEqual(fp3, {"id": 2})
            self.assertEqual(mock_gen.call_count, 2)

    def test_notify_telegram_invokes_script(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.sh"
            self.assertFalse(asyncio.run(notify_telegram("reason", script_path=missing)))

            script = Path(tmp) / "tg-notify.sh"
            script.write_text("#!/bin/zsh\n", encoding="utf-8")
            proc = MagicMock()
            proc.returncode = 0
            proc.communicate = AsyncMock(return_value=(b"", b""))
            with patch(
                "src.download.asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)
            ) as mock_exec:
                ok = asyncio.run(notify_telegram("vol01 60s 倒计时", script_path=script))
            self.assertTrue(ok)
            mock_exec.assert_awaited_once()
            self.assertEqual(mock_exec.call_args[0][:2], (str(script), "vol01 60s 倒计时"))

    def test_bring_page_to_front_headed_macos(self) -> None:
        page = MagicMock()
        page.bring_to_front = AsyncMock()
        proc = MagicMock()
        proc.communicate = AsyncMock(return_value=(b"", b""))
        with patch("src.download.sys.platform", "darwin"), patch(
            "src.download.asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)
        ) as mock_exec:
            asyncio.run(bring_page_to_front(page, headless=False))
            page.bring_to_front.assert_awaited_once()
            mock_exec.assert_awaited_once()
            self.assertEqual(mock_exec.call_args[0][0], "osascript")

        page.bring_to_front.reset_mock()
        with patch("src.download.sys.platform", "darwin"), patch(
            "src.download.asyncio.create_subprocess_exec", new=AsyncMock(return_value=proc)
        ) as mock_exec:
            asyncio.run(bring_page_to_front(page, headless=True))
            page.bring_to_front.assert_awaited_once()
            mock_exec.assert_not_awaited()

    def test_notify_completion_macos(self) -> None:
        with patch("src.download.sys.platform", "darwin"), patch("src.download.subprocess.run") as mock_run:
            notify_completion("Test Title", "成功 2 个")
            mock_run.assert_called_once()
            cmd = mock_run.call_args[0][0]
            self.assertEqual(cmd[0], "osascript")
            self.assertEqual(cmd[-2:], ["成功 2 个", "Test Title"])

        with patch("src.download.sys.platform", "linux"), patch("src.download.subprocess.run") as mock_run:
            notify_completion("Test Title", "成功 2 个")
            mock_run.assert_not_called()

    def test_match_and_prefer_with_row_labels(self) -> None:
        links = [
            "https://dailyuploads.net/gl3udj6fejyw/Ore_v01.rar",
            "https://dailyuploads.net/go9a1g79wetl",
            "https://dailyuploads.net/cgivtqf8qvjh",
            "https://dailyuploads.net/b1i5sjzpfk78/Ore_v05A.rar",
            "https://dailyuploads.net/epkd0swn4uoy",
        ]
        labels = {
            "https://dailyuploads.net/gl3udj6fejyw/Ore_v01.rar": "Ore v01.rar",
            "https://dailyuploads.net/go9a1g79wetl": "Ore_v01.rar",
            "https://dailyuploads.net/cgivtqf8qvjh": "Ore_v04.rar",
            "https://dailyuploads.net/b1i5sjzpfk78/Ore_v05A.rar": "Ore_v05A.rar",
            "https://dailyuploads.net/epkd0swn4uoy": "Ore_v06.rar",
        }
        matched = match_volumes(links, ["01", "04", "05", "06"], labels=labels)
        self.assertEqual(
            prefer_clean_volume_links(matched, labels=labels),
            [
                "https://dailyuploads.net/go9a1g79wetl",
                "https://dailyuploads.net/cgivtqf8qvjh",
                "https://dailyuploads.net/b1i5sjzpfk78/Ore_v05A.rar",
                "https://dailyuploads.net/epkd0swn4uoy",
            ],
        )


if __name__ == "__main__":
    unittest.main()
