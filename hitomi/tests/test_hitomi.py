"""Unit tests for hitomi.la URL/gg.js parsing, state, and CLI options."""

import asyncio
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import AsyncMock, patch

from src.browser_downloader import build_japanese_search_url, pick_japanese_gallery_url
from src.downloader import build_parser, download_gallery, is_portrait_cover, safe_dir_name
from src.state import DownloadState
from src.url_resolver import (
    build_image_url,
    parse_gallery_id,
    parse_galleryinfo_js,
    parse_gg_js,
)

SAMPLE_GG_JS = """
'use strict';
gg = {
  'm': function(g) {
    var o = 0;
    switch (g) {
      case 10:
      case 4660:
        o = 1; break;
    }
    return o;
  },
  'b': '1733300000/',
  's': function(h) {
    var m = /(..)(.)$/.exec(h);
    return parseInt(m[2]+m[1], 16).toString(10);
  }
};
"""


class TestHitomi(unittest.TestCase):
    def test_parse_gallery_id(self) -> None:
        self.assertEqual(parse_gallery_id("3123456"), "3123456")
        self.assertEqual(parse_gallery_id("https://hitomi.la/manga/sample-3123456.html"), "3123456")
        self.assertEqual(parse_gallery_id("https://hitomi.la/reader/3123456.html#1"), "3123456")
        self.assertEqual(parse_gallery_id("https://hitomi.la/galleries/3123456.html"), "3123456")
        with self.assertRaises(ValueError):
            parse_gallery_id("https://hitomi.la/index-all.html")

    def test_parse_galleryinfo_js(self) -> None:
        payload = 'var galleryinfo = {"id": 3123456, "title": "Test", "files": [{"hash": "abc123"}]};'
        parsed = parse_galleryinfo_js(payload)
        self.assertEqual(parsed["id"], 3123456)
        self.assertEqual(parsed["files"][0]["hash"], "abc123")

    def test_gg_js_and_image_url(self) -> None:
        gg = parse_gg_js(SAMPLE_GG_JS)
        # Last 3 chars "341" -> "1" + "34" -> 0x134 = 308 (not in {10, 4660}) -> o=0 -> w1
        file_a = {"hash": "deadbeef341", "name": "001.jpg", "haswebp": 1, "hasavif": 1}
        url_a, ext_a = build_image_url(file_a, gg, preferred_format="auto")
        self.assertEqual(ext_a, "webp")
        self.assertEqual(url_a, "https://w1.gold-usergeneratedcontent.net/1733300000/308/deadbeef341.webp")

        # Last 3 chars "234" -> "4" + "23" -> 0x423? Wait: 0x1234 -> "34" + "1" -> 0x1234? No:
        # "234" -> m[1]="23", m[2]="4" -> 0x423. For 4660 (0x1234 -> "234" won't make 0x1234, 3 digits max 0xfff).
        # Test case 10 (0x00a -> last 3 chars "0a0" -> m[1]="0a", m[2]="0" -> 0x00a = 10 -> o=1 -> w2)
        file_b = {"hash": "deadbeef0a0", "name": "002.png", "haswebp": 0, "hasavif": 1}
        url_b, ext_b = build_image_url(file_b, gg, preferred_format="avif")
        self.assertEqual(ext_b, "avif")
        self.assertEqual(url_b, "https://a2.gold-usergeneratedcontent.net/1733300000/10/deadbeef0a0.avif")

        url_orig, ext_orig = build_image_url(file_b, gg, preferred_format="orig")
        self.assertEqual(ext_orig, "png")
        self.assertEqual(url_orig, "https://a2.gold-usergeneratedcontent.net/1733300000/10/deadbeef0a0.png")

    def test_state_and_cli(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = DownloadState(Path(tmp) / "state.json")
            self.assertFalse(state.is_done("3123456"))
            state.mark_done("3123456", "/tmp/3123456")
            self.assertTrue(DownloadState(Path(tmp) / "state.json").is_done("3123456"))

        parser = build_parser()
        args = parser.parse_args(["3123456", "-o", "/Volumes/DownloadsRAID0", "--format", "avif", "--no-notify"])
        self.assertEqual(args.targets, ["3123456"])
        self.assertEqual(args.output, "/Volumes/DownloadsRAID0")
        self.assertEqual(args.format, "avif")
        self.assertFalse(args.notify)
        self.assertEqual(parser.parse_args(["-f", "list.txt"]).file, "list.txt")
        self.assertEqual(safe_dir_name('a/b:c*?"<>|d'), "a_b_c______d")

    def test_japanese_search_and_card_selection(self) -> None:
        self.assertIn("language%3Ajapanese", build_japanese_search_url("求愛エトランゼ"))
        self.assertEqual(
            build_japanese_search_url("求愛エトランゼ language:japanese"),
            "https://hitomi.la/search.html?%E6%B1%82%E6%84%9B%E3%82%A8%E3%83%88%E3%83%A9%E3%83%B3%E3%82%BC%20language%3Ajapanese",
        )
        cards = [
            {
                "links": [
                    {"href": "https://hitomi.la/manga/test-chinese-111.html", "text": "Test"},
                    {"href": "https://hitomi.la/index-chinese.html", "text": "中文"},
                ]
            },
            {
                "links": [
                    {"href": "https://hitomi.la/manga/test-japanese-222.html", "text": "テスト"},
                    {"href": "https://hitomi.la/index-japanese.html", "text": "日本語"},
                ]
            },
        ]
        self.assertEqual(
            pick_japanese_gallery_url(cards),
            "https://hitomi.la/manga/test-japanese-222.html",
        )

        # Prefer exact main title over 特典小冊子
        bonus_first = [
            {
                "links": [
                    {"href": "https://hitomi.la/manga/a-2295112.html", "text": "不完全マーブル 特典小冊子"},
                    {"href": "https://hitomi.la/index-japanese.html", "text": "日本語"},
                ]
            },
            {
                "links": [
                    {"href": "https://hitomi.la/manga/b-2131662.html", "text": "不完全マーブル"},
                    {"href": "https://hitomi.la/index-japanese.html", "text": "日本語"},
                ]
            },
        ]
        self.assertEqual(
            pick_japanese_gallery_url(bonus_first, title_query="不完全マーブル"),
            "https://hitomi.la/manga/b-2131662.html",
        )

    def test_in_memory_zip_packing(self) -> None:
        parser = build_parser()
        self.assertTrue(parser.parse_args(["123"]).zip)
        self.assertFalse(parser.parse_args(["123", "--no-zip"]).zip)

        gg = parse_gg_js(SAMPLE_GG_JS)
        fake_info = 'var galleryinfo = {"id": 999, "japanese_title": "テスト作品", "files": [{"hash": "deadbeef341", "haswebp": 1}, {"hash": "deadbeef0a0", "haswebp": 1}]};'
        with tempfile.TemporaryDirectory() as tmp:
            out_root = Path(tmp)
            with (
                patch("src.downloader._fetch_text_with_retry", new=AsyncMock(return_value=fake_info)),
                patch("src.downloader._fetch_bytes_with_retry", new=AsyncMock(side_effect=[b"page1", b"page2"])),
            ):
                dest_zip = asyncio.run(
                    download_gallery(
                        client=None,  # type: ignore[arg-type]
                        gallery_id="999",
                        gg=gg,
                        output_root=out_root,
                        as_zip=True,
                    )
                )
            self.assertEqual(dest_zip, out_root / "テスト作品.cbz")
            self.assertTrue(dest_zip.exists())
            with zipfile.ZipFile(dest_zip, "r") as zf:
                self.assertEqual(zf.namelist(), ["001.webp", "002.webp"])
                self.assertEqual(zf.read("001.webp"), b"page1")
                self.assertEqual(zf.read("002.webp"), b"page2")

    def test_is_portrait_cover(self) -> None:
        self.assertFalse(is_portrait_cover({"files": [{"width": 9547, "height": 3600}]}))
        self.assertTrue(is_portrait_cover({"files": [{"width": 1762, "height": 2500}]}))


if __name__ == "__main__":
    unittest.main()
