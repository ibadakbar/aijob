"""Turn dashboard / CV text into hunt-ready Looking-for queries (any profession)."""

from __future__ import annotations

import re
from typing import Any, Iterable

# Bio / cover-letter openers that must not be sent to job APIs as-is
_ESSAY_RE = re.compile(
    r"(?i)^\s*("
    r"seeking|looking\s+for\s+opportunities|passionate\s+about|eager\s+to|"
    r"committed\s+to|dedicated\s+to|motivated\s+to|aspire\s+to|"
    r"i\s+am\s+a|i'm\s+a|results[-\s]?driven|detail[-\s]?oriented"
    r")\b"
)

_PIPE_SPLIT = re.compile(r"\s*[|/·•]\s*")
_OR_SPLIT = re.compile(r"\s+OR\s+", re.I)
_WS = re.compile(r"\s+")


def _clean_piece(raw: str) -> str:
    s = _WS.sub(" ", (raw or "").strip(" .,-;:"))
    # Drop trailing "to contribute…" clauses
    s = re.split(r"(?i)\s+to\s+contribute\b", s, maxsplit=1)[0].strip()
    s = re.split(r"(?i)\s+where\s+i\s+can\b", s, maxsplit=1)[0].strip()
    # Drop dangling joiners left by splitting "A, B, and C" ("and International Development")
    s = re.sub(r"(?i)^(?:and|or|&|the|a|an|in|of|with|for)\s+", "", s).strip()
    s = re.sub(r"(?i)\s+(?:and|or|&|the|a|an|in|of|with|for)$", "", s).strip(" .,-;:&")
    return s[:120]


def _pieces_from_looking(looking: str) -> list[str]:
    raw = (looking or "").strip()
    if not raw:
        return []
    if "|" in raw or "/" in raw:
        parts = [_clean_piece(p) for p in _PIPE_SPLIT.split(raw)]
    elif _OR_SPLIT.search(raw):
        parts = [_clean_piece(p) for p in _OR_SPLIT.split(raw)]
    else:
        # "opportunities in A, B, and C" / "in A, B, and C"
        m = re.search(
            r"(?i)(?:opportunities?\s+in|roles?\s+in|positions?\s+in|career\s+in)\s+(.+)$",
            raw,
        )
        chunk = m.group(1) if m else raw
        chunk = re.split(r"(?i)\s+to\s+", chunk, maxsplit=1)[0]
        parts = [
            _clean_piece(p)
            for p in re.split(r"\s*,\s*|\s+and\s+", chunk)
            if _clean_piece(p)
        ]
        if len(parts) <= 1 and not _ESSAY_RE.search(raw):
            return [_clean_piece(raw)] if _clean_piece(raw) else []
    out: list[str] = []
    seen: set[str] = set()
    for p in parts:
        if len(p) < 2:
            continue
        # Skip leftover essay fragments
        if _ESSAY_RE.search(p) or len(p.split()) > 8:
            continue
        key = p.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(p)
    return out


def is_essay_looking_for(looking: str) -> bool:
    raw = (looking or "").strip()
    if not raw:
        return False
    if _ESSAY_RE.search(raw):
        return True
    if len(raw) > 140 and " OR " not in raw.upper() and "|" not in raw:
        return True
    if len(raw.split()) > 18 and " OR " not in raw.upper():
        return True
    return False


def normalize_looking_for(
    looking: str = "",
    *,
    titles: Iterable[str] | None = None,
    skills: Iterable[str] | None = None,
    headline: str = "",
    limit: int = 5,
) -> str:
    """Return a short OR-query suitable for Freehire / JobSpy / Google dorks."""
    limit = max(1, min(int(limit or 5), 5))
    titles_l = [str(t).strip() for t in (titles or []) if str(t).strip()]
    skills_l = [str(s).strip() for s in (skills or []) if str(s).strip()]
    headline_s = (headline or "").strip()

    candidates: list[str] = []
    raw = (looking or "").strip()

    if raw and not is_essay_looking_for(raw):
        if " OR " in raw.upper() or "|" in raw or "," in raw:
            candidates.extend(_pieces_from_looking(raw) or [raw[:200]])
        else:
            # Short role phrase already good
            if len(raw.split()) <= 10:
                candidates.append(_clean_piece(raw))
            else:
                candidates.extend(_pieces_from_looking(raw))
    elif raw:
        candidates.extend(_pieces_from_looking(raw))

    # Real job titles make the best search queries: put them before headline fragments
    candidates.extend(titles_l)
    if headline_s:
        candidates.extend(_pieces_from_looking(headline_s) or [])
    # Skills only if still thin
    if len([c for c in candidates if c]) < 2:
        candidates.extend(skills_l[:5])

    out: list[str] = []
    seen: set[str] = set()
    for c in candidates:
        c = _clean_piece(c)
        if len(c) < 2 or _ESSAY_RE.search(c):
            continue
        if len(c.split()) > 8:
            continue
        # a lone lowercase word ("committed", "motivated") is not a role
        if " " not in c and c.islower() and len(c) > 3:
            continue
        key = c.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(c)
        if len(out) >= limit:
            break

    if not out:
        return (titles_l[0] if titles_l else skills_l[0] if skills_l else raw[:120]).strip()
    if len(out) == 1:
        return out[0]
    return " OR ".join(out)


def prepare_profile_for_hunt(profile: Any) -> dict[str, Any]:
    """Mutate profile Looking-for into a hunt query; return change summary."""
    before = str(getattr(profile, "looking_for", "") or "")
    after = normalize_looking_for(
        before,
        titles=list(getattr(profile, "target_titles", None) or []),
        skills=list(getattr(profile, "skills", None) or []),
        headline=str(getattr(profile, "headline", "") or ""),
    )
    changed = bool(after and after != before)
    if after:
        profile.looking_for = after
    # Soft default: empty markets → leave empty (packs use global region)
    # Soft default: visa off unless user checked it (do not force)
    return {
        "looking_for_before": before,
        "looking_for_after": after,
        "looking_for_normalized": changed,
        "was_essay": is_essay_looking_for(before),
    }
