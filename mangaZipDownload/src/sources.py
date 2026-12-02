"""Manga source adapters for resolving detail pages and filehost links."""

from __future__ import annotations

from abc import ABC, abstractmethod
from urllib.parse import quote, urlparse

HOST_DOMAINS: dict[str, tuple[str, ...]] = {
    "dailyuploads": ("dailyuploads.net",),
    "frdl": ("frdl.io",),
    "katfile": ("katfile.co", "katfile.com"),
    "rapidgator": ("rapidgator.net",),
    "turbobit": ("turbobit.net",),
    "uploady": ("uploady.io",),
}


def filter_host_links(hrefs: list[str], host: str) -> list[str]:
    """Filter and deduplicate links belonging to the requested filehost."""
    domains = HOST_DOMAINS.get(host, (host,))
    seen: set[str] = set()
    result: list[str] = []
    for href in hrefs:
        if not href:
            continue
        netloc = urlparse(href).netloc.lower()
        if any(netloc == d or netloc.endswith(f".{d}") for d in domains):
            if href not in seen:
                seen.add(href)
                result.append(href)
    return result


class BaseSource(ABC):
    """Base interface for a manga source site."""

    name: str
    base_url: str

    @abstractmethod
    def build_detail_url(self, name_or_url: str) -> str:
        """Return a detail page URL from a manga name/slug or an existing URL."""

    @abstractmethod
    async def extract_links(self, page, host: str) -> tuple[str, list[str]]:
        """Extract (manga_title, list_of_filehost_urls) from the detail page."""

    async def extract_labeled_links(self, page, host: str) -> tuple[str, list[str], dict[str, str]]:
        """Extract (manga_title, list_of_filehost_urls, url_to_label) from the detail page."""
        title, links = await self.extract_links(page, host)
        return title, links, {}


class MangaZipSource(BaseSource):
    """Adapter for https://manga-zip.info/ (and its active ww*.manga-zip.app mirrors)."""

    name = "manga_zip"
    base_url = "https://manga-zip.info"

    def build_detail_url(self, name_or_url: str) -> str:
        cleaned = name_or_url.strip()
        if cleaned.startswith(("http://", "https://")):
            return cleaned
        slug = quote(cleaned.strip("/"), safe="")
        return f"{self.base_url}/dl/{slug}/"

    async def extract_links(self, page, host: str = "dailyuploads") -> tuple[str, list[str]]:
        title, links, _ = await self.extract_labeled_links(page, host)
        return title, links

    async def extract_labeled_links(
        self, page, host: str = "dailyuploads"
    ) -> tuple[str, list[str], dict[str, str]]:
        raw_title = (await page.title()).strip()
        title = raw_title.split("|")[0].strip() or "manga"
        items: list[dict[str, str]] = await page.eval_on_selector_all(
            "a[href]",
            """els => els.map(e => {
                const row = e.closest("tr, li, p") || e.parentElement?.parentElement;
                const rowText = (row ? row.innerText : "").replace(/\\s+/g, " ").trim();
                const match = rowText.match(/^(.+?\\.(?:rar|zip|7z))/i);
                return {
                    href: e.href || "",
                    label: match ? match[1].trim() : rowText
                };
            })""",
        )
        hrefs = [it["href"] for it in items]
        links = filter_host_links(hrefs, host)
        link_set = set(links)
        labels: dict[str, str] = {}
        for it in items:
            href = it["href"]
            if href in link_set and href not in labels and it["label"]:
                labels[href] = it["label"]
        return title, links, labels


SOURCES: dict[str, BaseSource] = {
    "manga_zip": MangaZipSource(),
}
