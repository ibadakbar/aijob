"""Country / workplace / HTML cleanup helpers."""

from __future__ import annotations

import html
import re
from typing import Optional

from .model import Workplace

from .markets import SUPPORTED_COUNTRIES, find_other_country, find_target_country

# Target markets for this engine — derived from markets.py (single source of truth).
TARGET_COUNTRIES: dict[str, list[str]] = {m.iso: list(m.markers) for m in SUPPORTED_COUNTRIES}

ROLE_KEYWORDS = [
    "software engineer",
    "software developer",
    "full stack",
    "fullstack",
    "full-stack",
    "frontend",
    "front-end",
    "front end",
    "react",
    "next.js",
    "nextjs",
    "typescript",
    "node.js",
    "nodejs",
    "javascript engineer",
    "web engineer",
    "web developer",
]

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def strip_html(text: str) -> str:
    if not text:
        return ""
    # Greenhouse often double-escapes entities
    unescaped = html.unescape(html.unescape(text))
    plain = _TAG_RE.sub(" ", unescaped)
    return _WS_RE.sub(" ", plain).strip()


def detect_country(location: str, description: str = "") -> Optional[str]:
    """ISO-2 for the listing's country.

    1. A supported country named in the location wins.
    2. Else a known non-target country in the location (France, Pakistan, ...)
       is returned so the path gate can drop it as out-of-market.
    3. Else fall back to a supported country mentioned early in the description.
    Remote / region-only / unknown locations return ``None``.
    """
    loc = location or ""
    hit = find_target_country(loc)
    if hit:
        return hit
    other = find_other_country(loc)
    if other:
        return other
    return find_target_country(f"{loc} {(description or '')[:500]}")


def detect_workplace(location: str, description: str = "", explicit: Optional[str] = None) -> Workplace:
    if explicit:
        e = explicit.lower().replace(" ", "")
        if e in ("remote", "remotely"):
            return "remote"
        if e in ("hybrid",):
            return "hybrid"
        if e in ("onsite", "on-site"):
            return "onsite"
    blob = f"{location} {description[:800]}".lower()
    if re.search(r"\bhybrid\b", blob):
        return "hybrid"
    if re.search(r"\bremote\b", blob) and not re.search(r"not\s+remote", blob):
        return "remote"
    if re.search(r"on[\s-]?site|in[\s-]?office", blob):
        return "onsite"
    return "unknown"


def title_matches_roles(title: str) -> bool:
    t = (title or "").lower()
    return any(k in t for k in ROLE_KEYWORDS)


def country_in_targets(country: Optional[str], targets: Optional[set[str]] = None) -> bool:
    if country is None:
        return True  # keep remote/unknown for later ranking; filter optionally
    allowed = targets or set(TARGET_COUNTRIES)
    return country in allowed
