"""Async CLI downloader for hitomi.la galleries."""

from __future__ import annotations

import argparse
import asyncio
import io
import subprocess
import sys
import zipfile
from pathlib import Path

import httpx

from src.state import DownloadState
from src.url_resolver import (
    GgConfig,
    build_image_url,
    parse_gallery_id,
    parse_galleryinfo_js,
    parse_gg_js,
)

LTN_BASE = "https://ltn.gold-usergeneratedcontent.net"
DEFAULT_HEADERS = {
    "Referer": "https://hitomi.la/",
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
}


def safe_dir_name(title: str) -> str:
    """Sanitize a gallery title for use as a directory name."""
    cleaned = "".join("_" if c in '\\/:*?"<>|' else c for c in title).strip()
    return cleaned[:120] or "hitomi_gallery"


def notify_completion(title: str, message: str) -> None:
    """Send a macOS Notification Center alert when running on Darwin."""
    if sys.platform != "darwin":
        return
    try:
        subprocess.run(
            [
                "osascript",
                "-e",
                "on run argv",
                "-e",
                "display notification (item 1 of argv) with title (item 2 of argv)",
                "-e",
                "end run",
                message,
                title,
            ],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
    except Exception:
        pass


async def _fetch_text_with_retry(client: httpx.AsyncClient, url: str, retries: int = 3) -> str:
    last_exc: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            resp = await client.get(url, timeout=30.0)
            resp.raise_for_status()
            return resp.text
        except Exception as exc:
            last_exc = exc
            if attempt < retries:
                await asyncio.sleep(1.5 * attempt)
    assert last_exc is not None
    raise last_exc


async def _fetch_bytes_with_retry(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    url: str,
    retries: int = 5,
) -> bytes:
    async with sem:
        for attempt in range(1, retries + 1):
            try:
                resp = await client.get(url, timeout=60.0)
                resp.raise_for_status()
                return resp.content
            except httpx.HTTPStatusError as exc:
                if attempt == retries:
                    raise
                if exc.response.status_code in (429, 502, 503, 504):
                    await asyncio.sleep(min(20.0, 3.0 * attempt))
                else:
                    await asyncio.sleep(1.5 * attempt)
            except Exception:
                if attempt == retries:
                    raise
                await asyncio.sleep(2.0 * attempt)
    raise RuntimeError(f"Unreachable retry failure for {url}")


async def _download_page(
    client: httpx.AsyncClient,
    sem: asyncio.Semaphore,
    url: str,
    dest: Path,
    retries: int = 3,
) -> None:
    if dest.exists() and dest.stat().st_size > 0:
        return
    data = await _fetch_bytes_with_retry(client, sem, url, retries=retries)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)


async def download_gallery(
    client: httpx.AsyncClient,
    gallery_id: str,
    gg: GgConfig,
    output_root: Path,
    preferred_format: str = "auto",
    concurrency: int = 4,
    as_zip: bool = True,
) -> Path:
    """Fetch gallery metadata and download all pages concurrently (in-memory zip by default)."""
    info_url = f"{LTN_BASE}/galleries/{gallery_id}.js"
    info_js = await _fetch_text_with_retry(client, info_url)
    info = parse_galleryinfo_js(info_js)

    title = str(info.get("japanese_title") or info.get("title") or gallery_id)
    safe_name = safe_dir_name(title)
    files = list(info.get("files") or [])
    if not files:
        raise RuntimeError(f"No files found in gallery {gallery_id}")

    pad = max(3, len(str(len(files))))
    sem = asyncio.Semaphore(max(1, concurrency))

    if as_zip:
        dest_zip = output_root / f"{safe_name}.cbz"
        total = len(files)
        print(f"[hitomi] Downloading {total} page(s) in memory for [{gallery_id}] {title} -> {dest_zip}", flush=True)

        completed_pages = 0

        async def _grab(idx: int, file_info: dict) -> tuple[str, bytes]:
            nonlocal completed_pages
            img_url, ext = build_image_url(file_info, gg, preferred_format=preferred_format)
            data = await _fetch_bytes_with_retry(client, sem, img_url)
            completed_pages += 1
            if completed_pages == 1 or completed_pages == total or completed_pages % 5 == 0:
                print(f"[hitomi] [{gallery_id}] Progress: {completed_pages}/{total} page(s)", flush=True)
            return f"{idx:0{pad}d}.{ext}", data

        pages = await asyncio.gather(*(_grab(idx, fi) for idx, fi in enumerate(files, start=1)))
        print(f"[hitomi] [{gallery_id}] Packing {total} page(s) into zip in memory...", flush=True)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
            for filename, data in pages:
                zf.writestr(filename, data)
        output_root.mkdir(parents=True, exist_ok=True)
        print(f"[hitomi] [{gallery_id}] Writing {dest_zip}...", flush=True)
        dest_zip.write_bytes(buf.getvalue())
        return dest_zip

    gallery_dir = output_root / safe_name
    tasks = []
    for idx, file_info in enumerate(files, start=1):
        img_url, ext = build_image_url(file_info, gg, preferred_format=preferred_format)
        dest = gallery_dir / f"{idx:0{pad}d}.{ext}"
        tasks.append(_download_page(client, sem, img_url, dest))

    print(f"[hitomi] Downloading {len(files)} page(s) for [{gallery_id}] {title} -> {gallery_dir}")
    await asyncio.gather(*tasks)
    return gallery_dir


def is_portrait_cover(info: dict) -> bool:
    """Return True if the first page (cover) is portrait (height >= width), False if wide spread."""
    files = info.get("files") or []
    if not files:
        return True
    w = files[0].get("width") or 0
    h = files[0].get("height") or 0
    if w <= 0 or h <= 0:
        return True
    return h >= w


async def _pick_portrait_candidate(
    client: httpx.AsyncClient,
    ranked_candidates: list[tuple[int, str]],
) -> str:
    """Among top-tier candidates, prefer one with a portrait front cover (height >= width)."""
    best_tier = ranked_candidates[0][0]
    same_tier = [parse_gallery_id(url) for tier, url in ranked_candidates if tier == best_tier]
    if len(same_tier) <= 1:
        return same_tier[0]

    for gid in same_tier:
        try:
            info_js = await _fetch_text_with_retry(client, f"{LTN_BASE}/galleries/{gid}.js")
            info = parse_galleryinfo_js(info_js)
            if is_portrait_cover(info):
                return gid
        except Exception:
            continue
    return same_tier[0]


async def _resolve_targets_to_ids(
    targets: list[str],
    headless: bool = True,
    prefer_portrait_cover: bool = True,
) -> list[str]:
    """Resolve numeric IDs, gallery URLs, or manga titles (via Japanese search) to gallery IDs."""
    resolved: list[str] = []
    titles_to_search: list[tuple[int, str]] = []
    for idx, target in enumerate(targets):
        try:
            resolved.append(parse_gallery_id(target))
        except ValueError:
            resolved.append("")
            titles_to_search.append((idx, target))

    if titles_to_search:
        from camoufox.async_api import AsyncCamoufox
        from src.browser_downloader import find_japanese_gallery_candidates

        candidate_lists: dict[int, list[tuple[int, str]]] = {}
        async with AsyncCamoufox(headless=headless, i_know_what_im_doing=True) as browser:
            page = await browser.new_page()
            try:
                for idx, title_query in titles_to_search:
                    try:
                        candidate_lists[idx] = await find_japanese_gallery_candidates(page, title_query)
                    except Exception as exc:
                        print(f"[hitomi] Search error ({title_query}): {exc}", flush=True)
            finally:
                await page.close()

        async with httpx.AsyncClient(headers=DEFAULT_HEADERS, follow_redirects=True) as client:
            for idx, ranked in candidate_lists.items():
                if prefer_portrait_cover:
                    resolved[idx] = await _pick_portrait_candidate(client, ranked)
                else:
                    resolved[idx] = parse_gallery_id(ranked[0][1])

    return [gid for gid in resolved if gid]


async def run_downloads(args: argparse.Namespace) -> None:
    state = DownloadState(args.state)
    output_root = Path(args.output).expanduser()

    raw_targets = list(args.targets or [])
    if args.file:
        file_path = Path(args.file).expanduser()
        lines = [
            line.strip()
            for line in file_path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        raw_targets.extend(lines)

    if not raw_targets:
        raise SystemExit("Provide at least one target or --file.")

    gallery_ids = await _resolve_targets_to_ids(raw_targets, headless=args.headless)

    succeeded = 0
    failed = 0
    async with httpx.AsyncClient(headers=DEFAULT_HEADERS, follow_redirects=True) as client:
        gg_js = await _fetch_text_with_retry(client, f"{LTN_BASE}/gg.js")
        gg = parse_gg_js(gg_js)

        for gid in gallery_ids:
            if state.is_done(gid):
                print(f"[hitomi] Skip completed gallery: {gid}")
                continue
            try:
                saved_dir = await download_gallery(
                    client,
                    gid,
                    gg,
                    output_root,
                    preferred_format=args.format,
                    concurrency=args.concurrency,
                    as_zip=args.zip,
                )
                state.mark_done(gid, str(saved_dir))
                succeeded += 1
                print(f"[hitomi] Completed [{gid}]: {saved_dir}", flush=True)
            except Exception as exc:
                failed += 1
                print(f"[hitomi] Error [{gid}]: {exc}", flush=True)

    if (succeeded + failed) > 0 and args.notify:
        summary = f"成功 {succeeded} 本" + (f"，失败 {failed} 本" if failed else "")
        notify_completion("hitomi 下载完成", summary)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Async hitomi.la gallery downloader")
    parser.add_argument("targets", nargs="*", help="hitomi.la gallery URL(s), ID(s), or Japanese title(s)")
    parser.add_argument("-f", "--file", help="Path to a text file with one title/URL/ID per line")
    parser.add_argument(
        "-o",
        "--output",
        "--dir",
        default="~/Downloads",
        help="Download directory (default: ~/Downloads)",
    )
    parser.add_argument(
        "--format",
        default="auto",
        choices=["auto", "webp", "avif", "orig"],
        help="Preferred image format (default: auto -> webp/avif)",
    )
    parser.add_argument("--concurrency", type=int, default=2, help="Concurrent page downloads (default: 2)")
    parser.add_argument(
        "--zip",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Pack pages in memory into a single .cbz file before writing to disk (default: --zip)",
    )
    parser.add_argument("--state", default="./state.json", help="State file path")
    parser.add_argument(
        "--headless",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Run Camoufox headless when resolving titles (default: --headless)",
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
    asyncio.run(run_downloads(args))


if __name__ == "__main__":
    main()
