"""Search terms built from the user's profile (any profession).

Every search that used to carry a fixed stack ("React OR Next.js") builds its
words from here instead: target titles first, then Looking-for, then skills.
"""

from __future__ import annotations

import re
from typing import Any

_SPLIT = re.compile(r"\s+OR\s+|[,;|/\n]+", re.I)
_STRIP = re.compile(r"^[\s\"'()\[\]]+|[\s\"'()\[\]]+$")
# Words that are not a role or skill on their own
_NOISE = {
    "remote", "hybrid", "onsite", "job", "jobs", "role", "roles", "work", "full time",
    "part time", "contract", "freelance", "visa", "sponsorship", "relocation", "any",
    "worldwide", "anywhere", "and", "or", "the", "with", "for",
}


def _clean(raw: Any, *, max_words: int = 5) -> str:
    s = _STRIP.sub("", str(raw or "")).strip()
    s = re.sub(r"\s+", " ", s)
    if not s or s.casefold() in _NOISE or len(s) < 2:
        return ""
    if len(s.split()) > max_words:
        return ""
    return s


def _unique(items: list[str], n: int) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for it in items:
        key = it.casefold()
        if it and key not in seen:
            seen.add(key)
            out.append(it)
        if len(out) >= n:
            break
    return out


def role_terms(profile: Any, n: int = 3) -> list[str]:
    """Job roles to search for: target titles, else the parts of Looking-for."""
    if profile is None:
        return []
    titles = [_clean(t) for t in (getattr(profile, "target_titles", None) or [])]
    titles = [t for t in titles if t]
    if not titles:
        looking = str(getattr(profile, "looking_for", "") or "")
        titles = [t for t in (_clean(p) for p in _SPLIT.split(looking)) if t]
    return _unique(titles, n)


def skill_terms(profile: Any, n: int = 4) -> list[str]:
    """Top skills / keywords (short ones only)."""
    if profile is None:
        return []
    raw = list(getattr(profile, "skills", None) or []) + list(getattr(profile, "keywords", None) or [])
    return _unique([t for t in (_clean(s, max_words=3) for s in raw) if t], n)


def or_query(terms: list[str]) -> str:
    """'"Staff Nurse" OR ICU' — multi-word terms quoted."""
    parts = [f'"{t}"' if " " in t else t for t in terms if t]
    if not parts:
        return ""
    return parts[0] if len(parts) == 1 else "(" + " OR ".join(parts) + ")"


def markets_phrase(profile: Any, n: int = 8) -> str:
    """'Germany, United Kingdom, ...' from the profile, or 'worldwide'."""
    markets = [str(m).strip() for m in (getattr(profile, "markets", None) or []) if str(m).strip()]
    return ", ".join(markets[:n]) if markets else "worldwide"
