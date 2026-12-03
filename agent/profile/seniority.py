"""Job experience / seniority levels — profile preference + listing detection."""

from __future__ import annotations

import re
from typing import Any

LEVEL_ENTRY = "entry"
LEVEL_MID = "mid"
LEVEL_SENIOR = "senior"
LEVEL_MANAGERIAL = "managerial"
LEVEL_ALL = "all"

VALID_LEVELS = (LEVEL_ENTRY, LEVEL_MID, LEVEL_SENIOR, LEVEL_MANAGERIAL)
LEVEL_LABELS = {
    LEVEL_ENTRY: "Entry level",
    LEVEL_MID: "Mid level",
    LEVEL_SENIOR: "Senior level",
    LEVEL_MANAGERIAL: "Managerial",
}

# Freehire API seniority facet values (OR within facet)
_FREEHIRE_MAP: dict[str, str] = {
    LEVEL_ENTRY: "junior",
    LEVEL_MID: "middle",
    LEVEL_SENIOR: "senior,staff,lead",
    LEVEL_MANAGERIAL: "lead,principal",
}

# Title-first signals (strongest)
_ENTRY_TITLE = re.compile(
    r"(?i)\b("
    r"intern|internship|trainee|graduate|grad(?:uate)?\s+scheme|"
    r"entry[\s\-]?level|junior|jr\.?|associate\s+(?:i|1)\b|"
    r"apprentice|fresher|campus\s+hire|new\s+grad"
    r")\b"
)
_MID_TITLE = re.compile(
    r"(?i)\b("
    r"mid[\s\-]?level|intermediate|mid[\s\-]?career|"
    r"associate(?!\s+(?:director|vp|vice))|"
    r"level\s*[23]\b|ii\b|iii\b"
    r")\b"
)
_SENIOR_TITLE = re.compile(
    r"(?i)\b("
    r"senior|sr\.?|staff|principal|lead(?!\s+generation)|"
    r"expert|specialist\s+iii|level\s*[45]\b"
    r")\b"
)
_MANAGER_TITLE = re.compile(
    r"(?i)\b("
    r"manager|management|director|head\s+of|vp\b|vice[\s\-]?president|"
    r"chief\b|c[tofo]o\b|founder|partner|supervisor|team\s+lead|"
    r"engineering\s+manager|product\s+manager|project\s+manager|"
    r"program\s+manager|hiring\s+manager"
    r")\b"
)

# Description-only year bands (weaker)
_YEARS_ENTRY = re.compile(
    r"(?i)\b(0[\s\-–to]+2|1[\s\-–to]+2|0[\s\-–to]+1)\s*\+?\s*years?\b|"
    r"\b(no|little|minimal)\s+(prior\s+)?experience\b|"
    r"\bfresh\s+graduate\b|\bearly\s+career\b"
)
_YEARS_MID = re.compile(
    r"(?i)\b(2[\s\-–to]+5|3[\s\-–to]+5|3[\s\-–to]+6|2[\s\-–to]+4)\s*\+?\s*years?\b"
)
_YEARS_SENIOR = re.compile(
    r"(?i)\b(5[\s\-–to]+|6[\s\-–to]+|7[\s\-–to]+|8[\s\-–to]+|10\+?)\s*years?\b|"
    r"\b5\+\s*years?\b"
)


def normalize_levels(raw: Any) -> list[str]:
    """Return cleaned level ids. Empty or containing 'all' → [] (no filter)."""
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = [p.strip().casefold() for p in raw.replace(";", ",").split(",") if p.strip()]
    else:
        parts = [str(p).strip().casefold() for p in (raw or []) if str(p).strip()]
    aliases = {
        "entry": LEVEL_ENTRY,
        "entry level": LEVEL_ENTRY,
        "entry-level": LEVEL_ENTRY,
        "junior": LEVEL_ENTRY,
        "graduate": LEVEL_ENTRY,
        "mid": LEVEL_MID,
        "mid level": LEVEL_MID,
        "mid-level": LEVEL_MID,
        "middle": LEVEL_MID,
        "intermediate": LEVEL_MID,
        "senior": LEVEL_SENIOR,
        "senior level": LEVEL_SENIOR,
        "senior-level": LEVEL_SENIOR,
        "managerial": LEVEL_MANAGERIAL,
        "manager": LEVEL_MANAGERIAL,
        "management": LEVEL_MANAGERIAL,
        "lead": LEVEL_SENIOR,
        "all": LEVEL_ALL,
        "any": LEVEL_ALL,
    }
    out: list[str] = []
    for p in parts:
        key = aliases.get(p, p)
        if key == LEVEL_ALL:
            return []
        if key in VALID_LEVELS and key not in out:
            out.append(key)
    # Selecting every level == no filter
    if set(out) >= set(VALID_LEVELS):
        return []
    return out


def detect_listing_level(title: str = "", description: str = "") -> str | None:
    """Best-effort seniority of a listing. None = unknown (keep when filtering)."""
    title_l = title or ""
    desc = (description or "")[:2500]

    # Title wins
    if _MANAGER_TITLE.search(title_l):
        return LEVEL_MANAGERIAL
    if _SENIOR_TITLE.search(title_l):
        return LEVEL_SENIOR
    if _ENTRY_TITLE.search(title_l):
        return LEVEL_ENTRY
    if _MID_TITLE.search(title_l):
        return LEVEL_MID

    blob = f"{title_l}\n{desc}"
    if _MANAGER_TITLE.search(blob) and re.search(
        r"(?i)\b(years?\s+of\s+)?(management|leadership)\s+experience\b|"
        r"\bmanaging\s+(a\s+)?(team|people|engineers|reports)\b",
        desc,
    ):
        return LEVEL_MANAGERIAL
    if _YEARS_SENIOR.search(desc) or _SENIOR_TITLE.search(desc):
        return LEVEL_SENIOR
    if _YEARS_ENTRY.search(desc) or _ENTRY_TITLE.search(desc):
        return LEVEL_ENTRY
    if _YEARS_MID.search(desc) or _MID_TITLE.search(desc):
        return LEVEL_MID
    return None


def listing_matches_levels(
    *,
    title: str = "",
    description: str = "",
    preferred: list[str] | None = None,
    profile: Any | None = None,
) -> bool:
    """True if listing fits profile experience levels (or no preference set)."""
    levels = normalize_levels(
        preferred
        if preferred is not None
        else getattr(profile, "experience_levels", None) if profile is not None else None
    )
    if not levels:
        return True
    detected = detect_listing_level(title, description)
    if detected is None:
        # Unknown seniority: keep for mid+; drop for entry-only when title looks senior-ish
        # Already no senior words in title if detect returned None — keep.
        return True
    return detected in levels


def freehire_seniority_param(levels: list[str] | None) -> str:
    """Comma-separated freehire seniority facet, or empty."""
    levels = normalize_levels(levels)
    if not levels:
        return ""
    parts: list[str] = []
    for lv in levels:
        mapped = _FREEHIRE_MAP.get(lv, "")
        for bit in mapped.split(","):
            bit = bit.strip()
            if bit and bit not in parts:
                parts.append(bit)
    return ",".join(parts)


def jobspy_level_hints(levels: list[str] | None) -> str:
    """Optional query fragments to bias JobSpy / dorks (best-effort)."""
    levels = normalize_levels(levels)
    if not levels:
        return ""
    bits: list[str] = []
    if LEVEL_ENTRY in levels and LEVEL_SENIOR not in levels and LEVEL_MANAGERIAL not in levels:
        bits.append('(junior OR "entry level" OR graduate OR intern OR associate)')
        if LEVEL_MID not in levels:
            bits.append("-senior -lead -principal -director -manager -staff -vp")
    elif LEVEL_MID in levels and LEVEL_SENIOR not in levels and LEVEL_MANAGERIAL not in levels:
        bits.append('(mid OR intermediate OR "mid level")')
        bits.append("-intern -principal -director -vp -chief")
    elif LEVEL_SENIOR in levels and LEVEL_ENTRY not in levels:
        bits.append("(senior OR staff OR lead OR principal)")
        bits.append("-intern -junior -graduate -fresher")
    elif LEVEL_MANAGERIAL in levels:
        bits.append('(manager OR director OR "head of" OR supervisor)')
        bits.append("-intern -junior -graduate")
    return " ".join(bits)
