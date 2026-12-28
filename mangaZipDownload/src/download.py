"""CLI and Camoufox runner for multi-source manga downloading."""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote, urlparse

from camoufox.async_api import AsyncCamoufox
from camoufox.fingerprints import generate_fingerprint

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


def _extract_volume_signature(
    link: str, labels: dict[str, str] | None = None
) -> tuple[str, int | None, int | None, str, str]:
    """Return (series_key, vol_start, vol_end, weird_suffix, extra_ext) for a filehost link."""
    filename = _link_filename(link, labels)
    ext_match = _ARCHIVE_EXT_RE.match(filename)
    if ext_match:
        stem = ext_match.group("stem")
        extra_ext = ext_match.group("extra") or ""
    else:
        stem = Path(filename).stem
        extra_ext = ""

    for pattern in (_EXPLICIT_VOL_RE, _TRAILING_NUM_VOL_RE):
        m = pattern.match(stem)
        if m:
            prefix = _normalize_key_part(m.group("prefix"))
            vol_start = int(m.group("num"))
            range_str = m.group("range") or ""
            range_match = re.match(r"^[-~]0*(\d+)$", range_str)
            vol_end = int(range_match.group(1)) if range_match else vol_start
            if vol_end < vol_start:
                vol_end = vol_start
            return prefix, vol_start, vol_end, m.group("suffix"), extra_ext

    non_vol_match = _NON_VOL_SUFFIX_RE.match(stem)
    if non_vol_match:
        return _normalize_key_part(non_vol_match.group("base")), None, None, non_vol_match.group("suffix"), extra_ext

    return _normalize_key_part(stem), None, None, "", extra_ext


def prefer_clean_volume_links(
    links: list[str],
    labels: dict[str, str] | None = None,
    *,
    group_by_prefix: bool = True,
) -> list[str]:
    """Select best links per volume, scanning from back to front of the list.

    Priority (highest to lowest):
      1. Multi-volume bundle with suffix (e.g. 11-13b, 01-03A)
      2. Multi-volume bundle without suffix (e.g. 11-13)
      3. Single volume without suffix (e.g. 11)
      4. Single volume with suffix (e.g. 11b)
    Ties are broken in favor of links appearing later in the list (back-to-front).
    Redundant selections whose volumes are fully covered by other selected bundles are pruned.
    """
    vol_groups: dict[str, list[tuple[tuple[int, int, int, int, int], int, int, int, str]]] = {}
    non_vol_best: dict[str, tuple[tuple[int, int, int, int], int, str]] = {}

    for idx in range(len(links) - 1, -1, -1):
        link = links[idx]
        series_key, vol_start, vol_end, suffix, extra_ext = _extract_volume_signature(link, labels)
        if vol_start is not None and vol_end is not None:
            is_multi = vol_end > vol_start
            has_suffix = bool(suffix)
            if is_multi and has_suffix:
                tier = 0
            elif is_multi and not has_suffix:
                tier = 1
            elif not is_multi and not has_suffix:
                tier = 2
            else:
                tier = 3
            rank = (
                1 if extra_ext else 0,
                tier,
                len(suffix),
                -(vol_end - vol_start),
                -idx,
            )
            vol_groups.setdefault(series_key if group_by_prefix else "", []).append(
                (rank, vol_start, vol_end, idx, link)
            )
        else:
            rank_nv = (1 if extra_ext else 0, 1 if suffix else 0, len(suffix), -idx)
            current = non_vol_best.get(series_key)
            if current is None or rank_nv < current[0]:
                non_vol_best[series_key] = (rank_nv, idx, link)

    selected: list[tuple[int, str]] = []
    for candidates in vol_groups.values():
        candidates.sort(key=lambda item: item[0])
        covered: set[int] = set()
        chosen: list[tuple[tuple[int, int, int, int, int], set[int], int, str]] = []
        for rank, v_start, v_end, idx, link in candidates:
            vols = set(range(v_start, v_end + 1))
            if not vols.issubset(covered):
                chosen.append((rank, vols, idx, link))
                covered.update(vols)

        # Prune any earlier-selected item whose volumes are fully covered by the remaining items.
        pruned = list(chosen)
        for item in sorted(chosen, key=lambda x: x[0], reverse=True):
            others_union: set[int] = set()
            for other in pruned:
                if other is not item:
                    others_union.update(other[1])
            if item[1].issubset(others_union):
                pruned.remove(item)

        for _, _, idx, link in pruned:
            selected.append((idx, link))

    for _, idx, link in non_vol_best.values():
        selected.append((idx, link))

    selected.sort(key=lambda item: item[0])
    return [link for _, link in selected]


def match_volumes(
    links: list[str],
    volumes: list[str] | None,
    labels: dict[str, str] | None = None,
) -> list[str]:
    """Filter filehost links by volume numbers/tokens (e.g. '08' matches 'v08' or 'v07-09')."""
    if not volumes:
        return links
    patterns: list[re.Pattern[str]] = []
    target_nums: set[int] = set()
    for v in volumes:
        token = v.strip().lstrip("vV")
        if token.isdigit():
            target_nums.add(int(token))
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
            continue
        if target_nums:
            _, v_start, v_end, _, _ = _extract_volume_signature(link, labels)
            if v_start is not None and v_end is not None:
                if any(v_start <= n <= v_end for n in target_nums):
                    matched.append(link)
    return matched


TG_NOTIFY_SCRIPT = Path(__file__).resolve().parent / "tg-notify.sh"
DEFAULT_PROFILE_DIR = Path(__file__).resolve().parent.parent / ".camoufox_profile"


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


async def notify_telegram(reason: str, script_path: Path | None = None) -> bool:
    """Send a Telegram notification via tg-notify.sh without blocking the event loop."""
    target = script_path or TG_NOTIFY_SCRIPT
    if not target.exists():
        print(f"[tg-notify] Script not found: {target}", flush=True)
        return False
    try:
        proc = await asyncio.create_subprocess_exec(
            str(target),
            reason,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await asyncio.wait_for(proc.communicate(), timeout=15)
        if proc.returncode != 0:
            err = stderr.decode("utf-8", errors="replace").strip()
            print(f"[tg-notify] Failed (exit {proc.returncode}): {err}", flush=True)
            return False
        return True
    except Exception as exc:
        print(f"[tg-notify] Error: {exc}", flush=True)
        return False


async def bring_page_to_front(page, *, headless: bool = False) -> None:
    """Bring the Playwright page tab to front, and raise Camoufox on macOS when headed."""
    try:
        await page.bring_to_front()
    except Exception:
        pass
    if headless or sys.platform != "darwin":
        return
    try:
        proc = await asyncio.create_subprocess_exec(
            "osascript",
            "-e",
            'tell application "System Events" to set frontmost of (every process whose name contains "camoufox" or name contains "firefox") to true',
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        await asyncio.wait_for(proc.communicate(), timeout=5)
    except Exception:
        pass


async def wait_in_place(seconds: float, label: str) -> None:
    """Sleep in 15s increments while printing remaining cooldown."""
    remaining = int(seconds)
    while remaining > 0:
        print(f"[{label}] Cooling down: {remaining}s remaining...")
        step = min(15, remaining)
        await asyncio.sleep(step)
        remaining -= step


def load_or_create_fingerprint(profile_dir: Path, *, randomize: bool = False) -> dict:
    """Load a persisted Camoufox fingerprint from `profile_dir`, or generate and save one."""
    fp_path = profile_dir / "fingerprint.json"
    if not randomize and fp_path.exists():
        return json.loads(fp_path.read_text(encoding="utf-8"))
    target_os = "macos" if sys.platform == "darwin" else None
    fp = generate_fingerprint(os=target_os)
    profile_dir.mkdir(parents=True, exist_ok=True)
    fp_path.write_text(json.dumps(fp), encoding="utf-8")
    return fp


async def run_downloads(args: argparse.Namespace) -> None:
    source = SOURCES[args.source]
    host = HOSTS[args.host]
    state = DownloadState(args.state)
    output_root = Path(args.output).expanduser()

    raw_targets: list[str] = list(args.name or []) + list(args.url or [])
    if not raw_targets:
        raise SystemExit("Provide at least one --name or --url.")

    profile_dir = Path(args.profile_dir).expanduser() if args.profile_dir else None
    launch_kwargs: dict[str, object] = {
        "headless": args.headless,
        "i_know_what_im_doing": True,
    }
    if profile_dir is not None:
        profile_dir.mkdir(parents=True, exist_ok=True)
        launch_kwargs["persistent_context"] = True
        launch_kwargs["user_data_dir"] = str(profile_dir)
        launch_kwargs["fingerprint"] = load_or_create_fingerprint(
            profile_dir, randomize=args.random_fingerprint
        )

    async with AsyncCamoufox(**launch_kwargs) as browser:
        detail_page = browser.pages[0] if getattr(browser, "pages", None) else await browser.new_page()
        active_tasks: list[asyncio.Task] = []
        succeeded_count = 0
        failed_count = 0

        async def _download_one(
            idx: int,
            total: int,
            link: str,
            manga_dir: Path,
            label: str,
            triggered: asyncio.Event,
        ) -> None:
            nonlocal succeeded_count, failed_count
            vol_page = await browser.new_page()
            try:
                async def _on_page_open() -> None:
                    await bring_page_to_front(vol_page, headless=args.headless)

                async def _on_countdown_start(_url: str) -> None:
                    if args.tg_notify:
                        await notify_telegram(f"[{idx}/{total}] {label} 正在等待 60s 倒计时")

                def _on_start() -> None:
                    state.record_download_time(host.name)
                    triggered.set()

                saved = await host.download(
                    vol_page,
                    link,
                    manga_dir,
                    delay_timeout=args.delay,
                    on_start=_on_start,
                    on_page_open=_on_page_open,
                    on_countdown_start=_on_countdown_start,
                )
                state.mark_done(link, str(saved))
                succeeded_count += 1
                print(f"[{idx}/{total}] Saved: {saved}", flush=True)
            except Exception as exc:
                failed_count += 1
                print(f"[{idx}/{total}] Error: {exc}", flush=True)
            finally:
                await vol_page.close()

        for raw_target in raw_targets:
            target_url = source.build_detail_url(raw_target)
            print(f"[{source.name}] Opening detail page: {target_url}")
            await detail_page.goto(target_url, wait_until="domcontentloaded", timeout=60_000)
            title, links, labels = await source.extract_labeled_links(detail_page, host.name)
            links = match_volumes(links, args.vol, labels=labels)
            links = prefer_clean_volume_links(links, labels=labels, group_by_prefix=False)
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
                label = _link_filename(link, labels) or f"vol_{idx}"
                triggered = asyncio.Event()
                task = asyncio.create_task(
                    _download_one(idx, len(links), link, manga_dir, label, triggered)
                )
                active_tasks.append(task)
                # Wait for download trigger (or failure) before starting next volume's cooldown,
                # without blocking on the background file transfer itself.
                triggered_wait = asyncio.create_task(triggered.wait())
                await asyncio.wait({task, triggered_wait}, return_when=asyncio.FIRST_COMPLETED)
                triggered_wait.cancel()

        if active_tasks:
            await asyncio.gather(*active_tasks)
            if args.notify:
                summary = f"成功 {succeeded_count} 个" + (f"，失败 {failed_count} 个" if failed_count else "")
                notify_completion("mangaZipDownload 下载完成", summary)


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
    parser.add_argument(
        "-o",
        "--output",
        "--dir",
        default="/Volumes/DownloadsRAID0/epubs",
        help="Download directory (default: /Volumes/DownloadsRAID0/epubs)",
    )
    parser.add_argument("--state", default="./state.json", help="State file path")
    parser.add_argument("--cd", type=int, default=250, help="Cooldown seconds between downloads (default: 250)")
    parser.add_argument("--delay", type=int, default=70, help="Seconds to wait from countdown start before clicking download (default: 70)")
    parser.add_argument(
        "--headless",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Run Camoufox headless (default: --no-headless)",
    )
    parser.add_argument(
        "--notify",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Send a macOS notification when all downloads finish (default: --notify)",
    )
    parser.add_argument(
        "--tg-notify",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Send Telegram notification via tg-notify.sh during 60s countdown (default: --tg-notify)",
    )
    parser.add_argument(
        "--profile-dir",
        default=str(DEFAULT_PROFILE_DIR),
        help="Persistent Camoufox profile directory (pass empty string to disable)",
    )
    parser.add_argument(
        "--random-fingerprint",
        action="store_true",
        help="Generate and save a new random Camoufox fingerprint instead of reusing the saved one",
    )
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    asyncio.run(run_downloads(args))


if __name__ == "__main__":
    main()
