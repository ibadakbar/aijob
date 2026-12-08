"""Geography hard filters for opportunity discovery.

- Drop India-based / India-primary listings (user preference).
- Drop listings tied to BLOCKED_COUNTRIES (Brazil), remote included.
- Target markets include New Zealand and other profile geos.
"""

from __future__ import annotations

import re
from typing import Iterable

from agent.models.opportunity import OpportunityRecord
from job_scraper.engine.markets import (
    BLOCKED_COUNTRIES,
    NON_TARGET_COUNTRIES,
    REMOTE_REGIONS,
    SUPPORTED_MARKET_NAMES,
    country_code,
    country_name,
    find_target_country,
)

# Markets the agent should hunt into — job_scraper/engine/markets.py is the source of truth.
TARGET_MARKETS: tuple[str, ...] = SUPPORTED_MARKET_NAMES

# India + common city / region markers (word-boundary safe)
_INDIA_MARKERS = re.compile(
    r"(?i)(?<![a-z])("
    r"india|indian|"
    r"in\s*-\s*only|based in india|india only|india\-only|"
    r"bangalore|bengaluru|mumbai|hyderabad|chennai|pune|noida|"
    r"gurgaon|gurugram|new delhi|delhi ncr|kolkata|ahmedabad|"
    r"jaipur|kochi|trivandrum|thiruvananthapuram|coimbatore|"
    r"indore|chandigarh|lucknow|bhopal|nagpur|"
    r"karnataka|maharashtra|tamil nadu|telangana|andhra pradesh|"
    r"uttar pradesh|west bengal|gujarat|rajasthan|kerala"
    r")(?![a-z])"
)

# Avoid false positives: Indonesia, Indiana, Indianapolis
_INDIA_FALSE_POSITIVE = re.compile(
    r"(?i)\b(indonesia|indonesian|indiana|indianapolis|indianeers)\b"
)


def _blob(rec: OpportunityRecord) -> str:
    return " ".join(
        [
            str(rec.country or ""),
            str(rec.location or ""),
            str(rec.role_or_title or ""),
            str(rec.description or ""),
            str(rec.evidence or ""),
            str(rec.notes or ""),
            str(rec.international_eligibility or ""),
        ]
    )


def is_india_listing(rec: OpportunityRecord) -> bool:
    """True when the role is India-based / India-primary (not mere passing mention)."""
    country = (rec.country or "").strip().upper()
    if country in ("IN", "IND", "INDIA"):
        return True

    loc = (rec.location or "").strip()
    if loc and _INDIA_MARKERS.search(loc) and not _INDIA_FALSE_POSITIVE.search(loc):
        return True

    blob = _blob(rec)
    if _INDIA_FALSE_POSITIVE.search(blob):
        # Still drop if country/location explicitly India
        if loc and _INDIA_MARKERS.search(loc):
            return True
        return False

    # Strong India-primary phrases in title/location/description head
    head = f"{rec.country} {rec.location} {rec.role_or_title} {(rec.description or '')[:400]}"
    if re.search(
        r"(?i)\b(india[\s\-]?only|based in india|hiring in india|"
        r"india applicants?|india location|remote[\s\-]?india|"
        r"work from india|wfH india|india office)\b",
        head,
    ):
        return True

    # Location field empty but evidence/notes scream India city as workplace
    if loc and _INDIA_MARKERS.search(loc):
        return True

    return False


_WORLDWIDE_LOC = re.compile(
    r"(?i)\b(worldwide|anywhere|global(?:ly)?|world[\s-]?wide|international|emea|europe)\b"
)
_BLOCKED_PATTERNS: dict[str, re.Pattern[str]] = {
    iso: re.compile(
        r"(?i)(?<![a-z])(" + "|".join(re.escape(m) for m in NON_TARGET_COUNTRIES.get(iso, ())) + r")(?![a-z])"
    )
    for iso in BLOCKED_COUNTRIES
    if NON_TARGET_COUNTRIES.get(iso)
}


def blocked_country(rec: OpportunityRecord) -> str:
    """ISO of a hard-blocked country (e.g. Brazil) the listing is tied to, else "".

    Blocked when the country field or location points at a blocked country and
    the location names no supported country and no worldwide / Europe / EMEA
    reach. So "São Paulo, Brazil" or "Brazil, Argentina, Mexico" drop, while
    "New York, USA; São Paulo, Brazil" stays (the US is a supported market).
    """
    loc = str(rec.location or "")
    field_iso = country_code(str(rec.country or "")) or ""
    for iso, pat in _BLOCKED_PATTERNS.items():
        if field_iso != iso and not pat.search(loc):
            continue
        if find_target_country(loc) or _WORLDWIDE_LOC.search(loc):
            continue
        return iso
    return ""


def geo_drop_reason(rec: OpportunityRecord) -> str:
    """Return drop reason if geo-blocked, else empty string.

    Respects active profile.exclude_markets (India blocked only if listed there).
    """
    exclude: list[str] = ["India"]
    try:
        from agent.profile.loader import get_active_profile

        exclude = list(get_active_profile().exclude_markets or ["India"])
    except Exception:  # noqa: BLE001
        pass
    exclude_l = {str(x).casefold() for x in exclude}
    if "india" in exclude_l and is_india_listing(rec):
        return "blocked_geo_india"
    # Other exclude markets — light match on country/location
    blob = f"{rec.country} {rec.location}".casefold()
    loc = str(rec.location or "")
    # A listing that also names a supported country or worldwide reach stays
    # ("New York, USA; São Paulo, Brazil" is not a Brazil-only role)
    wide = bool(find_target_country(loc) or _WORLDWIDE_LOC.search(loc))
    for ex in exclude_l:
        if wide:
            break
        if ex and ex != "india" and len(ex) > 2 and ex in blob:
            return f"blocked_geo_{ex}"
    iso = blocked_country(rec)
    if iso:
        return f"blocked_geo_{country_name(iso).lower().replace(' ', '_')}"
    return ""


def markets_prompt_fragment(markets: Iterable[str] | None = None) -> str:
    """Short clause for discovery prompts."""
    names = list(markets or TARGET_MARKETS)
    # Keep prompt readable
    focus = [
        m
        for m in names
        if m
        not in (
            "Europe",
            "Worldwide remote",
            *REMOTE_REGIONS,
        )
    ]
    joined = ", ".join(focus)
    return (
        f"Target markets: {joined} (and remote-international into those). "
        "Exclude India / India-only / Bangalore / Mumbai / Hyderabad roles."
    )
