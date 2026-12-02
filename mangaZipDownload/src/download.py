"""CLI and Camoufox runner for multi-source manga downloading."""

from __future__ import annotations

import argparse
import asyncio
import re
from pathlib import Path
from urllib.parse import unquote, urlparse

from camoufox.async_api import AsyncCamoufox

from src.hosts import HOSTS
from src.sources import SOURCES
from src.state import DownloadState


def match_volumes(links: list[str], volumes: list[str] | None) -> list[str]:
    """Filter filehost links by volume numbers/tokens (e.g. '08' matches 'v08')."""
    if not volumes:
        return links
    patterns = []
    for v in volumes:
        token = v.strip().lstrip("vV")
        if token.isdigit():
            padded = token.zfill(2)
            patterns.append(re.compile(rf"(?:^|[_\-.vV])0*{int(token)}(?:$|[_\-.])", re.IGNORECASE))
            if padded != token:
                patterns.append(re.compile(rf"(?:^|[_\-.vV]){re.escape(padded)}(?:$|[_\-.])", re.IGNORECASE))
        else:
            patterns.append(re.compile(re.escape(v.strip()), re.IGNORECASE))

    matched: list[str] = []
    for link in links:
        filename = Path(urlparse(link).path).name
        if any(p.search(filename) for p in patterns):
            matched.append(link)
    return matched


async def wait_in_place(seconds: float, label: str) -> None:
    """Sleep in 15s increments while printing remaining cooldown."""
    remaining = int(seconds)
    while remaining > 0:
        print(f"[{label}] Cooling down: {remaining}s remaining...")
        step = min(15, remaining)
        await asyncio.sleep(step)
        remaining -= step


async def run_downloads(args: argparse.Namespace) -> None:
    source = SOURCES[args.source]
    host = HOSTS[args.host]
    state = DownloadState(args.state)
    output_root = Path(args.output).expanduser()

    raw_targets: list[str] = list(args.name or []) + list(args.url or [])
    if not raw_targets:
        raise SystemExit("Provide at least one --name or --url.")

    async with AsyncCamoufox(headless=args.headless, i_know_what_im_doing=True) as browser:
        detail_page = await browser.new_page()
        active_tasks: list[asyncio.Task] = []

        async def _download_one(idx: int, total: int, link: str, manga_dir: Path) -> None:
            vol_page = await browser.new_page()
            try:
                saved = await host.download(
                    vol_page,
                    link,
                    manga_dir,
                    delay_timeout=args.delay,
                    on_start=lambda: state.record_download_time(host.name),
                )
                state.mark_done(link, str(saved))
                print(f"[{idx}/{total}] Saved: {saved}", flush=True)
            except Exception as exc:
                print(f"[{idx}/{total}] Error: {exc}", flush=True)
            finally:
                await vol_page.close()

        for raw_target in raw_targets:
            target_url = source.build_detail_url(raw_target)
            print(f"[{source.name}] Opening detail page: {target_url}")
            await detail_page.goto(target_url, wait_until="domcontentloaded", timeout=60_000)
            title, links = await source.extract_links(detail_page, host.name)
            links = match_volumes(links, args.vol)
            folder_name = clean_manga_folder_name(raw_target, title)
            print(f"[{source.name}] Found {len(links)} {host.name} link(s) for: {folder_name}")

            manga_dir = output_root / _safe_dir_name(folder_name)
            for idx, link in enumerate(links, start=1):
                if state.is_done(link):
                    print(f"[{idx}/{len(links)}] Skip completed: {link}")
                    continue

                rem = state.remaining_cooldown(host.name, args.cd)
                if rem > 0:
                    await wait_in_place(rem, host.name)

                print(f"[{idx}/{len(links)}] Starting download via {host.name}: {link}", flush=True)
                state.record_download_time(host.name)
                active_tasks.append(
                    asyncio.create_task(_download_one(idx, len(links), link, manga_dir))
                )
                await asyncio.sleep(0)

        if active_tasks:
            await asyncio.gather(*active_tasks)


def clean_manga_folder_name(raw_target: str, page_title: str) -> str:
    """Derive a clean manga folder name without 'raw / vol / zip rar' noise."""
    cleaned_input = raw_target.strip().strip("/")
    if cleaned_input and not cleaned_input.startswith(("http://", "https://")):
        return cleaned_input
    if cleaned_input.startswith(("http://", "https://")):
        parts = [p for p in urlparse(cleaned_input).path.split("/") if p]
        if len(parts) >= 2 and parts[-2] == "dl":
            return unquote(parts[-1])
    # Fallback: strip common noisy suffixes from page title.
    stripped = re.sub(r"\s*\[.*?\]\s*", " ", page_title)
    stripped = re.sub(r"\s*\braw\b.*$", "", stripped, flags=re.IGNORECASE)
    stripped = re.sub(r"\s*\bzip\s*rar\b.*$", "", stripped, flags=re.IGNORECASE)
    return stripped.strip() or page_title


def _safe_dir_name(title: str) -> str:
    # Keep folder names clean on macOS/Linux/Windows.
    cleaned = "".join("_" if c in '\\/:*?"<>|' else c for c in title).strip()
    return cleaned[:120] or "manga"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Multi-source Camoufox manga downloader")
    parser.add_argument("--name", nargs="+", help="Manga name/slug for /dl/<name>/")
    parser.add_argument("--url", nargs="+", help="Direct manga detail page URL")
    parser.add_argument("--vol", nargs="+", help="Filter specific volume(s), e.g. --vol 08")
    parser.add_argument("--source", default="manga_zip", choices=list(SOURCES))
    parser.add_argument("--host", default="dailyuploads", choices=list(HOSTS))
    parser.add_argument("--output", default="~/Downloads", help="Download directory (default: ~/Downloads)")
    parser.add_argument("--state", default="./state.json", help="State file path")
    parser.add_argument("--cd", type=int, default=210, help="Cooldown seconds between downloads (default: 210)")
    parser.add_argument("--delay", type=int, default=70, help="Countdown wait timeout seconds (default: 70)")
    parser.add_argument(
        "--headless",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Run Camoufox headless (default: --no-headless / headed mode)",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    asyncio.run(run_downloads(args))


if __name__ == "__main__":
    main()
