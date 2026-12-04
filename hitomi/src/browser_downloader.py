"""Headed/headless Camoufox browser downloader for hitomi.la (search Japanese -> Download button)."""

from __future__ import annotations

import argparse
import asyncio
import re
from pathlib import Path
from urllib.parse import quote

from camoufox.async_api import AsyncCamoufox

from src.downloader import notify_completion
from src.state import DownloadState

GALLERY_HREF_RE = re.compile(r"/(?:manga|doujinshi|cg|gamecg|galleries)/[^/]+-\d+\.html$", re.IGNORECASE)


def sanitize_filename(name: str) -> str:
    """Replace filesystem-unsafe characters in downloaded filenames."""
    return re.sub(r'[\\/:*?"<>|]+', "_", name).strip() or "hitomi_download.zip"


def build_japanese_search_url(title_query: str) -> str:
    """Build a hitomi.la search URL restricted to Japanese language."""
    q = title_query.strip()
    if "language:" not in q.lower():
        q = f"{q} language:japanese"
    return f"https://hitomi.la/search.html?{quote(q)}"


_BONUS_TITLE_RE = re.compile(r"(?:特典|小冊子|リーフレット|おまけ|ペーパー)", re.IGNORECASE)


def _norm_title(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def rank_japanese_gallery_candidates(
    cards: list[dict], title_query: str = ""
) -> list[tuple[int, str]]:
    """Return Japanese gallery (tier, url) pairs sorted from best title match to worst."""
    norm_query = _norm_title(title_query)
    query_wants_bonus = bool(_BONUS_TITLE_RE.search(title_query)) if title_query else False

    candidates: list[tuple[tuple[int, int, int], str]] = []
    for idx, card in enumerate(cards):
        links = card.get("links") or []
        is_japanese = any(
            "index-japanese.html" in (lnk.get("href") or "").lower()
            or (lnk.get("text") or "").strip() == "日本語"
            for lnk in links
        )
        if not is_japanese:
            continue

        gallery_href = ""
        card_title = ""
        for lnk in links:
            href = (lnk.get("href") or "").strip()
            text = (lnk.get("text") or "").strip()
            if GALLERY_HREF_RE.search(href):
                if not gallery_href:
                    gallery_href = href
                if text and not card_title:
                    card_title = text
        if not gallery_href:
            continue

        norm_card = _norm_title(card_title)
        if norm_query and norm_card == norm_query:
            tier = 0
        elif not query_wants_bonus and _BONUS_TITLE_RE.search(card_title):
            tier = 3
        elif norm_query and norm_query in norm_card:
            tier = 1
        else:
            tier = 2
        candidates.append(((tier, len(norm_card), idx), gallery_href))

    candidates.sort(key=lambda item: item[0])
    return [(item[0][0], item[1]) for item in candidates]


def pick_japanese_gallery_url(cards: list[dict], title_query: str = "") -> str | None:
    """Select the best Japanese gallery card, preferring exact title match and avoiding bonus booklets."""
    ranked = rank_japanese_gallery_candidates(cards, title_query=title_query)
    return ranked[0][1] if ranked else None


async def find_japanese_gallery_candidates(
    page, title_query: str, limit: int = 8
) -> list[tuple[int, str]]:
    """Search hitomi.la for `title_query` in Japanese and return top (tier, gallery_url) candidates."""
    search_url = build_japanese_search_url(title_query)
    print(f"[hitomi-browser] Searching: {search_url}", flush=True)
    await page.goto(search_url, wait_until="domcontentloaded", timeout=60_000)

    # Wait for client-side search results to render.
    await page.wait_for_selector(".gallery-content > div", timeout=30_000)
    await page.wait_for_timeout(1_000)

    cards = await page.eval_on_selector_all(
        ".gallery-content > div",
        """els => els.map(e => ({
            links: Array.from(e.querySelectorAll("a[href]")).map(a => ({
                href: a.href || "",
                text: (a.innerText || "").trim()
            }))
        }))""",
    )
    ranked = rank_japanese_gallery_candidates(cards, title_query=title_query)
    if not ranked:
        raise RuntimeError(f"No Japanese result found on hitomi.la for: {title_query}")
    return ranked[:limit]


async def find_japanese_gallery_url(page, title_query: str) -> str:
    """Search hitomi.la for `title_query` in Japanese and return the first matching gallery URL."""
    ranked = await find_japanese_gallery_candidates(page, title_query, limit=1)
    return ranked[0][1]


async def download_by_title(
    page,
    title_query: str,
    output_dir: Path,
    timeout_sec: int = 600,
) -> Path:
    """Search title on hitomi.la, open first Japanese result, click Download, and save zip."""
    gallery_url = await find_japanese_gallery_url(page, title_query)

    print(f"[hitomi-browser] Opening Japanese gallery: {gallery_url}", flush=True)
    await page.goto(gallery_url, wait_until="domcontentloaded", timeout=60_000)

    dl_btn = page.locator("#dl-button")
    await dl_btn.wait_for(state="visible", timeout=30_000)
    print(f"[hitomi-browser] Clicking Download (waiting up to {timeout_sec}s for browser zip)...", flush=True)

    output_dir.mkdir(parents=True, exist_ok=True)
    async with page.expect_download(timeout=timeout_sec * 1000) as dl_info:
        await dl_btn.click()
    download = await dl_info.value

    dest = output_dir / sanitize_filename(download.suggested_filename)
    print(f"[hitomi-browser] Saving to {dest}...", flush=True)
    await download.save_as(dest)

    failure = await download.failure()
    if failure:
        dest.unlink(missing_ok=True)
        raise RuntimeError(f"Download failed for {dest.name}: {failure}")
    return dest


async def run_browser_downloads(args: argparse.Namespace) -> None:
    state = DownloadState(args.state)
    output_dir = Path(args.output).expanduser()

    succeeded = 0
    failed = 0
    async with AsyncCamoufox(headless=args.headless, i_know_what_im_doing=True) as browser:
        for idx, query in enumerate(args.titles, start=1):
            key = f"title:{query.strip()}"
            if state.is_done(key):
                print(f"[{idx}/{len(args.titles)}] Skip completed: {query}")
                continue
            page = await browser.new_page()
            try:
                saved = await download_by_title(
                    page,
                    query.strip(),
                    output_dir,
                    timeout_sec=args.timeout,
                )
                state.mark_done(key, str(saved))
                succeeded += 1
                print(f"[{idx}/{len(args.titles)}] Saved: {saved}", flush=True)
            except Exception as exc:
                failed += 1
                print(f"[{idx}/{len(args.titles)}] Error ({query}): {exc}", flush=True)
            finally:
                await page.close()

    if (succeeded + failed) > 0 and args.notify:
        summary = f"成功 {succeeded} 本" + (f"，失败 {failed} 本" if failed else "")
        notify_completion("hitomi 下载完成", summary)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Browser-based hitomi.la Japanese manga downloader")
    parser.add_argument("titles", nargs="+", help="One or more manga titles to search and download")
    parser.add_argument(
        "-o",
        "--output",
        "--dir",
        default="~/Downloads",
        help="Download directory (default: ~/Downloads)",
    )
    parser.add_argument("--timeout", type=int, default=600, help="Seconds to wait for in-browser zip download")
    parser.add_argument("--state", default="./state.json", help="State file path")
    parser.add_argument(
        "--headless",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Run Camoufox headless (default: --no-headless / headed mode)",
    )
    parser.add_argument(
        "--notify",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Send a macOS notification when all downloads finish (default: --notify)",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    asyncio.run(run_browser_downloads(args))


if __name__ == "__main__":
    main()
