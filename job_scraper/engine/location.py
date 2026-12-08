"""One canonical country label per listing (idea from career-ops
lib/location-normalize.mjs + providers/_country.mjs, MIT).

Providers write the same place many ways: "US", "United States", "USA",
"GB", "UK", an alphabetical ISO list ("AD, AE, AF, ..." = worldwide), or nothing.
``canonical_country`` turns country field + location text into one label:

- a single country       -> its display name from markets.py ("United States")
- worldwide wording      -> "Worldwide"
- several countries      -> "Multiple"
- region-only remote     -> "Europe" / "EMEA" / "North America" / ...
- nothing usable         -> ""
"""

from __future__ import annotations

import re

from .markets import (
    _ALIAS_TO_ISO,
    country_name,
    find_other_country,
    find_target_country,
)

_WORLDWIDE_RE = re.compile(
    r"\b(worldwide|world[\s-]?wide|anywhere|global(?:ly)?|international|all\s+countries|any\s+country|remote\s*-\s*global)\b",
    re.I,
)
_REGIONS: list[tuple[str, re.Pattern[str]]] = [
    ("EMEA", re.compile(r"\bemea\b", re.I)),
    ("Europe", re.compile(r"\b(europe|european\s+union|eu|eea|cet)\b", re.I)),
    ("North America", re.compile(r"\b(north\s+america|americas)\b", re.I)),
    ("LATAM", re.compile(r"\b(latam|latin\s+america|south\s+america)\b", re.I)),
    ("APAC", re.compile(r"\b(apac|asia[\s-]pacific)\b", re.I)),
    ("Middle East", re.compile(r"\b(middle\s+east|gcc|mena)\b", re.I)),
]
_ISO_TOKEN = re.compile(r"^[A-Za-z]{2}$")
_SPLIT = re.compile(r"\s*(?:[;,|/]|\bor\b|\band\b)\s*", re.I)


def _codes_in_field(country: str) -> list[str]:
    """ISO codes / names listed in a country field ("US", "de,nl", "Germany")."""
    out: list[str] = []
    for part in _SPLIT.split(country or ""):
        p = part.strip().strip(".")
        if not p:
            continue
        iso = _ALIAS_TO_ISO.get(p.casefold())
        if not iso and _ISO_TOKEN.match(p):
            iso = p.upper()
        if iso and iso not in out:
            out.append(iso)
    return out


def _countries_in_location(location: str) -> list[str]:
    out: list[str] = []
    for part in _SPLIT.split(location or ""):
        p = part.strip()
        if not p:
            continue
        iso = find_target_country(p) or find_other_country(p)
        if iso and iso not in out:
            out.append(iso)
    return out


def canonical_country(country: str, location: str = "") -> str:
    loc = location or ""
    if _WORLDWIDE_RE.search(loc) or _WORLDWIDE_RE.search(country or ""):
        return "Worldwide"
    field_codes = _codes_in_field(country)
    loc_codes = _countries_in_location(loc)
    # Long alphabetical ISO lists or many named countries = open to many places
    if len(field_codes) >= 4 or len(loc_codes) >= 4:
        return "Multiple"
    # A long list of short place names ("Anguilla, Antigua and Barbuda, Argentina,
    # Aruba, ...") even when only some of them are recognised
    parts = [p for p in re.split(r"\s*[;,|]\s*", loc) if p.strip()]
    if len(parts) >= 5 and all(len(p) <= 32 for p in parts) and not re.search(r"\d", loc):
        return "Multiple"
    # "AD" (Andorra) on its own is freehire's first code of an alphabetical
    # worldwide list, never a real posting country
    if field_codes == ["AD"] and not loc_codes:
        return "Multiple"
    # The location names one country explicitly: it wins over a field that only
    # carries the first code of a list (freehire's "AD" for worldwide jobs).
    if len(loc_codes) == 1:
        return country_name(loc_codes[0])
    if len(loc_codes) > 1:
        return "Multiple"
    if len(field_codes) == 1:
        return country_name(field_codes[0])
    if len(field_codes) > 1:
        return "Multiple"
    for label, rx in _REGIONS:
        if rx.search(loc) or rx.search(country or ""):
            return label
    return ""
