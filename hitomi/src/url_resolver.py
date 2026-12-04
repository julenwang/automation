"""Parse hitomi.la gallery URLs, galleryinfo.js, and gg.js image CDN routing."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

GALLERY_ID_RE = re.compile(r"(?:^|/|(?:.*-))(\d+)(?:\.html)?(?:[?#].*)?$")
GALLERYINFO_PREFIX_RE = re.compile(r"^\s*var\s+galleryinfo\s*=\s*", re.IGNORECASE)
GG_B_RE = re.compile(r"""['"]?b['"]?\s*:\s*['"]([^'"]+)['"]""")
GG_DEFAULT_O_RE = re.compile(r"\bvar\s+o\s*=\s*(\d+)\s*;")
GG_ALT_O_RE = re.compile(r"\bo\s*=\s*(\d+)\s*;\s*break\s*;")
GG_CASE_RE = re.compile(r"case\s+(\d+)\s*:")


@dataclass(frozen=True)
class GgConfig:
    """Parsed routing rules from hitomi.la's gg.js."""

    b: str
    default_o: int
    alt_o: int
    cases: frozenset[int]

    def subdomain_index(self, image_hash: str) -> int:
        """Compute the CDN subdomain index (0 or 1) from an image hash."""
        g = int(self.s(image_hash))
        return self.alt_o if g in self.cases else self.default_o

    @staticmethod
    def s(image_hash: str) -> str:
        """Compute the numeric bucket key from the last 3 hex characters of hash."""
        m = re.search(r"(..)(.)$", image_hash)
        if not m:
            raise ValueError(f"Invalid image hash: {image_hash!r}")
        return str(int(m.group(2) + m.group(1), 16))


def parse_gallery_id(target: str) -> str:
    """Extract numeric gallery ID from a hitomi.la URL or raw ID string."""
    cleaned = target.strip()
    if cleaned.isdigit():
        return cleaned
    m = GALLERY_ID_RE.search(cleaned)
    if not m:
        raise ValueError(f"Cannot extract gallery ID from: {target!r}")
    return m.group(1)


def parse_galleryinfo_js(js_text: str) -> dict[str, Any]:
    """Parse `var galleryinfo = {...}` JS payload into a Python dict."""
    payload = GALLERYINFO_PREFIX_RE.sub("", js_text).strip().rstrip(";")
    return json.loads(payload)


def parse_gg_js(js_text: str) -> GgConfig:
    """Parse routing parameters (`b`, `o`, `cases`) from hitomi.la's gg.js."""
    b_match = GG_B_RE.search(js_text)
    if not b_match:
        raise ValueError("Could not find 'b' path segment in gg.js")

    default_match = GG_DEFAULT_O_RE.search(js_text)
    default_o = int(default_match.group(1)) if default_match else 0

    alt_match = GG_ALT_O_RE.search(js_text)
    alt_o = int(alt_match.group(1)) if alt_match else (1 - default_o)

    cases = frozenset(int(c) for c in GG_CASE_RE.findall(js_text))
    return GgConfig(b=b_match.group(1), default_o=default_o, alt_o=alt_o, cases=cases)


def choose_image_format(file_info: dict[str, Any], preferred: str = "auto") -> str:
    """Select image format ('avif', 'webp', or original extension) for a gallery file."""
    pref = preferred.lower()
    if pref == "avif" and file_info.get("hasavif"):
        return "avif"
    if pref == "webp" and file_info.get("haswebp"):
        return "webp"
    if pref == "auto":
        if file_info.get("haswebp"):
            return "webp"
        if file_info.get("hasavif"):
            return "avif"
    name = str(file_info.get("name", ""))
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else "jpg"
    return ext


def build_image_url(
    file_info: dict[str, Any],
    gg: GgConfig,
    preferred_format: str = "auto",
    domain: str = "gold-usergeneratedcontent.net",
) -> tuple[str, str]:
    """Build (image_url, file_extension) for a single gallery page."""
    image_hash = str(file_info["hash"])
    ext = choose_image_format(file_info, preferred_format)
    sub_prefix = "w" if ext == "webp" else "a"
    sub_num = gg.subdomain_index(image_hash) + 1
    bucket = gg.s(image_hash)
    url = f"https://{sub_prefix}{sub_num}.{domain}/{gg.b}{bucket}/{image_hash}.{ext}"
    return url, ext
