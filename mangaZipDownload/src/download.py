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


_ARCHIVE_EXT_RE = re.compile(
    r"^(?P<stem>.+?)(?P<ext>\.(?:rar|zip|7z))(?P<extra>\.html?)?$",
    re.IGNORECASE,
)
_EXPLICIT_VOL_RE = re.compile(
    r"^(?P<prefix>.*?)(?:^|(?P<sep>[_\-\.\s]))(?P<vol>v(?:ol)?[_\.\s]*0*(?P<num>\d+)(?P<range>[-~]0*\d+)?)(?P<suffix>.*)$",
    re.IGNORECASE,
)
_TRAILING_NUM_VOL_RE = re.compile(
    r"^(?P<prefix>.*?[_\-\.\s])0*(?P<num>\d+)(?P<range>[-~]0*\d+)?(?P<suffix>(?:[_\-\.\s]+(?!\d{2,}(?:$|[^0-9]))[a-zA-Z0-9_\-\.\s\(\)\[\]]*|\s*\([^)]*\)|\s*\[[^\]]*\]|[a-zA-Z])*)$",
    re.IGNORECASE,
)
_NON_VOL_SUFFIX_RE = re.compile(
    r"^(?P<base>.+?)(?P<suffix>(?:\s*\([^)]*\)|\s*\[[^\]]*\]|[_\-\.\s]+(?:fix|new|raw|repack|sp|v\d+))+)$",
    re.IGNORECASE,
)


def _normalize_key_part(text: str) -> str:
    return re.sub(r"[_\-\.\s]+", "_", text.strip().lower()).strip("_")


def _link_filename(link: str, labels: dict[str, str] | None = None) -> str:
    """Return the archive filename from the URL path, falling back to row label if URL lacks one."""
    url_name = unquote(Path(urlparse(link).path).name)
    if _ARCHIVE_EXT_RE.match(url_name):
        return url_name
    if labels and link in labels and labels[link]:
        return labels[link]
    return url_name


def _extract_volume_signature(link: str, labels: dict[str, str] | None = None) -> tuple[str, str, str]:
    """Return (canonical_volume_key, weird_suffix, extra_ext) for a filehost link."""
    filename = _link_filename(link, labels)
    ext_match = _ARCHIVE_EXT_RE.match(filename)
    if ext_match:
        stem = ext_match.group("stem")
        extra_ext = ext_match.group("extra") or ""
    else:
        stem = Path(filename).stem
        extra_ext = ""

    vol_match = _EXPLICIT_VOL_RE.match(stem)
    if vol_match:
        prefix = _normalize_key_part(vol_match.group("prefix"))
        num = vol_match.group("num")
        vol_range = re.sub(r"[-~]0*(\d+)", r"-\1", vol_match.group("range") or "")
        key = f"{prefix}_v{num}{vol_range}".strip("_")
        return key, vol_match.group("suffix"), extra_ext

    num_match = _TRAILING_NUM_VOL_RE.match(stem)
    if num_match:
        prefix = _normalize_key_part(num_match.group("prefix"))
        num = num_match.group("num")
        vol_range = re.sub(r"[-~]0*(\d+)", r"-\1", num_match.group("range") or "")
        key = f"{prefix}_{num}{vol_range}".strip("_")
        return key, num_match.group("suffix"), extra_ext

    non_vol_match = _NON_VOL_SUFFIX_RE.match(stem)
    if non_vol_match:
        return _normalize_key_part(non_vol_match.group("base")), non_vol_match.group("suffix"), extra_ext

    return _normalize_key_part(stem), "", extra_ext


def prefer_clean_volume_links(links: list[str], labels: dict[str, str] | None = None) -> list[str]:
    """Deduplicate links with the same volume name, preferring versions without weird suffixes."""
    best_by_key: dict[str, tuple[tuple[int, int, int, int], str]] = {}
    for idx, link in enumerate(links):
        key, suffix, extra_ext = _extract_volume_signature(link, labels)
        rank = (1 if extra_ext else 0, 1 if suffix else 0, len(suffix), idx)
        current = best_by_key.get(key)
        if current is None or rank < current[0]:
            best_by_key[key] = (rank, link)

    # Preserve original appearance order of the chosen links.
    chosen_with_idx = sorted((rank[3], link) for rank, link in best_by_key.values())
    return [link for _, link in chosen_with_idx]


def match_volumes(
    links: list[str],
    volumes: list[str] | None,
    labels: dict[str, str] | None = None,
) -> list[str]:
    """Filter filehost links by volume numbers/tokens (e.g. '08' matches 'v08')."""
    if not volumes:
        return links
    patterns = []
    for v in volumes:
        token = v.strip().lstrip("vV")
        if token.isdigit():
            padded = token.zfill(2)
            patterns.append(re.compile(rf"(?:^|[_\-.vV\s])0*{int(token)}[a-zA-Z]?(?:$|[_\-.])", re.IGNORECASE))
            if padded != token:
                patterns.append(re.compile(rf"(?:^|[_\-.vV\s]){re.escape(padded)}[a-zA-Z]?(?:$|[_\-.])", re.IGNORECASE))
        else:
            patterns.append(re.compile(re.escape(v.strip()), re.IGNORECASE))

    matched: list[str] = []
    for link in links:
        filename = _link_filename(link, labels)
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
            title, links, labels = await source.extract_labeled_links(detail_page, host.name)
            links = match_volumes(links, args.vol, labels=labels)
            links = prefer_clean_volume_links(links, labels=labels)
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
        default=True,
        help="Run Camoufox headless (default: --headless)",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    asyncio.run(run_downloads(args))


if __name__ == "__main__":
    main()
