"""Filehost download adapters using Camoufox/Playwright."""

from __future__ import annotations

import asyncio
import re
import time
import unicodedata
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from pathlib import Path

from playwright.async_api import Download

COOLDOWN_RE = re.compile(
    r"You have to wait\s+(?:(\d+)\s*minutes?,?\s*)?(?:(\d+)\s*seconds?)?\s*till next download",
    re.IGNORECASE,
)


def _find_normalized_dir(target_dir: Path) -> Path | None:
    """Return an existing directory in `target_dir.parent` matching the NFC-normalized name."""
    target_nfc = unicodedata.normalize("NFC", target_dir.name)
    if target_dir.parent.is_dir():
        for entry in target_dir.parent.iterdir():
            if unicodedata.normalize("NFC", entry.name) == target_nfc and entry.is_dir():
                return entry
    return None


def ensure_output_dir(output_dir: Path) -> Path:
    """Create `output_dir` and always return the actual on-disk path (NFC/NFD-safe)."""
    existing = _find_normalized_dir(output_dir)
    if existing is not None:
        return existing
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
    except FileExistsError:
        existing = _find_normalized_dir(output_dir)
        if existing is not None:
            return existing
        raise
    return _find_normalized_dir(output_dir) or output_dir


def sanitize_filename(name: str) -> str:
    """Replace filesystem-unsafe characters in downloaded filenames."""
    return re.sub(r'[\\/:*?"<>|]+', "_", name).strip() or "download.bin"


def parse_cooldown_text(body_text: str) -> int | None:
    """Parse remaining cooldown seconds from dailyuploads wait notice."""
    m = COOLDOWN_RE.search(body_text)
    if not m:
        return None
    minutes = int(m.group(1) or 0)
    seconds = int(m.group(2) or 0)
    total = minutes * 60 + seconds
    return total if total > 0 else 5


class BaseHost(ABC):
    """Base interface for a filehost downloader."""

    name: str

    @abstractmethod
    async def download(
        self,
        page,
        url: str,
        output_dir: Path,
        delay_timeout: int = 70,
        download_timeout: int = 600,
        on_start: Callable[[], None] | None = None,
        on_page_open: Callable[[], Awaitable[None]] | None = None,
        on_countdown_start: Callable[[str], Awaitable[None]] | None = None,
    ) -> Path:
        """Download a single file from the filehost and return the saved path."""


class DailyUploadsHost(BaseHost):
    """Adapter for dailyuploads.net (Free Download -> 60s countdown -> download)."""

    name = "dailyuploads"

    async def download(
        self,
        page,
        url: str,
        output_dir: Path,
        delay_timeout: int = 70,
        download_timeout: int = 600,
        on_start: Callable[[], None] | None = None,
        on_page_open: Callable[[], Awaitable[None]] | None = None,
        on_countdown_start: Callable[[str], Awaitable[None]] | None = None,
    ) -> Path:
        while True:
            await page.goto(url, wait_until="domcontentloaded", timeout=60_000)
            if on_page_open is not None:
                await on_page_open()

            free_btn = page.locator('button[name="method_free"]')
            await free_btn.wait_for(state="visible", timeout=30_000)
            await free_btn.click()
            await page.wait_for_load_state("domcontentloaded")

            body_text = await page.inner_text("body")
            wait_sec = parse_cooldown_text(body_text)
            if wait_sec is not None:
                sleep_sec = wait_sec + 3
                print(f"[dailyuploads] Hit site cooldown wall, waiting {sleep_sec}s...", flush=True)
                await asyncio.sleep(sleep_sec)
                continue
            break

        dl_btn = page.locator("button#downloadbtn")
        await dl_btn.wait_for(state="visible", timeout=30_000)
        if on_page_open is not None:
            await on_page_open()
        countdown_started = time.monotonic()
        if on_countdown_start is not None:
            await on_countdown_start(url)
        print(f"[dailyuploads] Waiting {delay_timeout}s before clicking #downloadbtn...", flush=True)

        # Wait for the ~60s countdown to finish, then keep waiting until `delay_timeout`s total
        # so manual CAPTCHA solving isn't interrupted by premature scrolling/clicking.
        await page.wait_for_function(
            "() => { const b = document.querySelector('#downloadbtn'); return b && !b.disabled; }",
            timeout=max(delay_timeout + 20, 120) * 1000,
        )
        remaining = delay_timeout - (time.monotonic() - countdown_started)
        if remaining > 0:
            print(f"[dailyuploads] Countdown ready; waiting {remaining:.0f}s more for manual CAPTCHA...", flush=True)
            await asyncio.sleep(remaining)
        print("[dailyuploads] Wait finished, clicking #downloadbtn...", flush=True)

        resolved_dir = ensure_output_dir(output_dir)
        download = await self._trigger_and_capture(page, dl_btn, download_timeout)
        if on_start is not None:
            on_start()
        dest = resolved_dir / sanitize_filename(download.suggested_filename)
        print(f"[dailyuploads] Saving to {dest}...", flush=True)
        await download.save_as(dest)

        failure = await download.failure()
        if failure:
            dest.unlink(missing_ok=True)
            raise RuntimeError(f"Download failed for {dest.name}: {failure}")
        size = dest.stat().st_size if dest.exists() else 0
        if size < 1024:
            dest.unlink(missing_ok=True)
            raise RuntimeError(f"Downloaded file too small ({size} bytes): {dest.name}")
        return dest

    async def _trigger_and_capture(self, page, dl_btn, download_timeout: int) -> Download:
        """Click #downloadbtn and capture download directly or via final Step 3 link."""
        captured: list[Download] = []

        def _on_download(dl: Download) -> None:
            captured.append(dl)

        page.on("download", _on_download)
        try:
            await dl_btn.click()
            # Poll briefly for direct download event vs Step 3 HTML page.
            for _ in range(30):
                if captured:
                    return captured[0]
                await asyncio.sleep(0.5)

            # No immediate download event -> check Step 3 page for final download link.
            print(f"[dailyuploads] Step 3 URL: {page.url}", flush=True)
            direct_link = page.locator(
                'a[href*="/d/"], a[href$=".rar"], a[href$=".zip"], a[href$=".cbz"], a.btn-download, a:has-text("Click here to download")'
            ).first
            try:
                await direct_link.wait_for(state="visible", timeout=20_000)
            except Exception:
                try:
                    snippet = " | ".join(
                        line.strip()
                        for line in (await page.inner_text("body")).splitlines()
                        if line.strip()
                    )[:300]
                    if snippet:
                        print(f"[dailyuploads] Step 3 page text: {snippet}", flush=True)
                except Exception:
                    pass
                raise
            href = await direct_link.get_attribute("href")
            print(f"[dailyuploads] Clicking Step 3 direct link: {href}", flush=True)
            async with page.expect_download(timeout=download_timeout * 1000) as dl_info:
                await direct_link.click()
            return await dl_info.value
        finally:
            page.remove_listener("download", _on_download)


HOSTS: dict[str, BaseHost] = {
    "dailyuploads": DailyUploadsHost(),
}
