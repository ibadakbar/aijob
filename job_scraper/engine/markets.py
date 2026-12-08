"""Single source of truth for the countries the agent hunts into.

Edit ``SUPPORTED_COUNTRIES`` / ``REMOTE_REGIONS`` here and every scraper,
query pack, LinkedIn hub list and geo gate picks it up:

- ``job_scraper.engine.normalize.TARGET_COUNTRIES`` (country detection + Path B gate)
- ``job_scraper.engine.rank`` preferred countries
- ``job_scraper.engine.sources.jobspy_boards`` Indeed country hosts
- ``agent.discovery.jobs.query_packs`` freehire ``--country`` filters
- ``agent.discovery.jobs.linkedin_depth`` Path B hub cities
- ``agent.profile.packs`` / ``agent.quality.geo_gate``

Anything outside this list (an onsite / hybrid role in France, Denmark,
Pakistan, Japan, ...) is treated as out-of-market and dropped by the path gate.
Remote roles stay eligible only through the existing remote-international /
visa-sponsorship rules.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class Market:
    iso: str  # ISO-3166 alpha-2 (upper)
    name: str  # display name
    indeed: Optional[str]  # JobSpy / Indeed country name (None = no Indeed host)
    markers: tuple[str, ...]  # lowercase country names / aliases / major cities
    hubs: tuple[str, ...] = ()  # LinkedIn Path B hub locations


SUPPORTED_COUNTRIES: tuple[Market, ...] = (
    Market("DE", "Germany", "Germany",
           ("germany", "deutschland", "berlin", "munich", "münchen", "hamburg", "frankfurt", "cologne", "köln", "stuttgart", "düsseldorf"),
           ("Berlin, Germany", "Munich, Germany")),
    Market("NL", "Netherlands", "Netherlands",
           ("netherlands", "the netherlands", "holland", "amsterdam", "rotterdam", "utrecht", "eindhoven", "the hague"),
           ("Amsterdam, Netherlands",)),
    Market("GB", "United Kingdom", "UK",
           ("united kingdom", "uk", "u.k.", "great britain", "britain", "england", "scotland", "wales", "london", "manchester", "edinburgh", "belfast", "northern ireland", "bristol", "cambridge"),
           ("London, United Kingdom",)),
    Market("IE", "Ireland", "Ireland",
           ("ireland", "dublin", "cork", "galway", "limerick"),
           ("Dublin, Ireland",)),
    Market("CH", "Switzerland", "Switzerland",
           ("switzerland", "schweiz", "suisse", "zurich", "zürich", "geneva", "genève", "basel", "lausanne", "bern"),
           ("Zurich, Switzerland",)),
    Market("SE", "Sweden", "Sweden",
           ("sweden", "sverige", "stockholm", "gothenburg", "göteborg", "malmö", "malmo"),
           ("Stockholm, Sweden",)),
    Market("NO", "Norway", "Norway",
           ("norway", "norge", "oslo", "bergen", "trondheim", "stavanger"),
           ("Oslo, Norway",)),
    Market("FI", "Finland", "Finland",
           ("finland", "suomi", "helsinki", "espoo", "tampere", "oulu"),
           ("Helsinki, Finland",)),
    Market("LU", "Luxembourg", "Luxembourg",
           ("luxembourg", "luxemburg"),
           ("Luxembourg",)),
    Market("AT", "Austria", "Austria",
           ("austria", "österreich", "vienna", "wien", "graz", "linz", "salzburg", "innsbruck"),
           ("Vienna, Austria",)),
    Market("PL", "Poland", "Poland",
           ("poland", "polska", "warsaw", "warszawa", "krakow", "kraków", "wroclaw", "wrocław", "gdansk", "gdańsk", "poznan", "poznań", "lodz", "łódź"),
           ("Warsaw, Poland", "Krakow, Poland")),
    Market("EE", "Estonia", None,
           ("estonia", "eesti", "tallinn", "tartu"),
           ("Tallinn, Estonia",)),
    Market("PT", "Portugal", "Portugal",
           ("portugal", "lisbon", "lisboa", "porto", "braga", "coimbra"),
           ("Lisbon, Portugal",)),
    Market("ES", "Spain", "Spain",
           ("spain", "españa", "espana", "madrid", "barcelona", "valencia", "málaga", "malaga", "seville", "sevilla", "bilbao"),
           ("Madrid, Spain", "Barcelona, Spain")),
    Market("IT", "Italy", "Italy",
           ("italy", "italia", "milan", "milano", "rome", "roma", "turin", "torino", "bologna", "florence", "firenze"),
           ("Milan, Italy",)),
    Market("US", "United States", "USA",
           ("united states", "usa", "u.s.", "u.s.a.", "remote - us", "new york", "san francisco", "seattle", "austin", "boston", "chicago", "los angeles", "denver"),
           ("New York, United States", "San Francisco, United States")),
    Market("CA", "Canada", "Canada",
           ("canada", "toronto", "vancouver", "montreal", "montréal", "ottawa", "calgary", "waterloo"),
           ("Toronto, Canada", "Vancouver, Canada")),
    Market("AU", "Australia", "Australia",
           ("australia", "sydney", "melbourne", "brisbane", "perth", "adelaide", "canberra"),
           ("Sydney, Australia", "Melbourne, Australia")),
    Market("NZ", "New Zealand", "New Zealand",
           ("new zealand", "auckland", "wellington", "christchurch"),
           ("Auckland, New Zealand",)),
    Market("AE", "United Arab Emirates", "United Arab Emirates",
           ("uae", "u.a.e.", "united arab emirates", "dubai", "abu dhabi", "sharjah"),
           ("Dubai, United Arab Emirates",)),
    Market("SA", "Saudi Arabia", "Saudi Arabia",
           ("saudi arabia", "ksa", "riyadh", "jeddah", "dammam", "khobar"),
           ("Riyadh, Saudi Arabia",)),
    Market("QA", "Qatar", "Qatar",
           ("qatar", "doha"),
           ("Doha, Qatar",)),
    Market("BH", "Bahrain", "Bahrain",
           ("bahrain", "manama"),
           ("Manama, Bahrain",)),
    Market("KW", "Kuwait", "Kuwait",
           ("kuwait", "kuwait city"),
           ("Kuwait City, Kuwait",)),
    Market("SG", "Singapore", "Singapore",
           ("singapore",),
           ("Singapore",)),
)

# Remote-only macro regions (freehire --region codes).
REMOTE_REGIONS: dict[str, str] = {
    "Europe (Remote)": "eu,uk",
    "EMEA (Remote)": "eu,uk,mena",
}

# Known countries that are NOT targets, so an onsite/hybrid role there is
# recognised (and dropped) instead of slipping through as "country unknown".
# Matched against the location field only; ambiguous city names left out.
NON_TARGET_COUNTRIES: dict[str, tuple[str, ...]] = {
    "FR": ("france", "paris", "lyon", "marseille", "toulouse", "lille"),
    "DK": ("denmark", "copenhagen", "aarhus"),
    "BE": ("belgium", "brussels", "antwerp", "ghent"),
    "CZ": ("czechia", "czech republic", "prague", "brno"),
    "PK": ("pakistan", "karachi", "lahore", "islamabad", "rawalpindi"),
    "IN": ("india", "bangalore", "bengaluru", "mumbai", "hyderabad", "pune", "chennai", "noida", "gurgaon", "gurugram"),
    "JP": ("japan", "tokyo", "osaka"),
    "KR": ("south korea", "korea", "seoul"),
    "HK": ("hong kong",),
    "MY": ("malaysia", "kuala lumpur"),
    "CN": ("china", "shanghai", "beijing", "shenzhen"),
    "TW": ("taiwan", "taipei"),
    "PH": ("philippines", "manila"),
    "ID": ("indonesia", "jakarta"),
    "VN": ("vietnam", "ho chi minh", "hanoi"),
    "TH": ("thailand", "bangkok"),
    "BD": ("bangladesh", "dhaka"),
    "LK": ("sri lanka", "colombo"),
    "BR": ("brazil", "brasil", "são paulo", "sao paulo", "rio de janeiro", "belo horizonte", "curitiba", "porto alegre", "florianópolis", "florianopolis", "recife"),
    "MX": ("mexico", "méxico", "mexico city"),
    "AR": ("argentina", "buenos aires"),
    "CO": ("colombia", "bogota", "bogotá", "medellin", "medellín"),
    "CL": ("chile",),
    "ZA": ("south africa", "cape town", "johannesburg"),
    "NG": ("nigeria",),
    "KE": ("kenya", "nairobi"),
    "EG": ("egypt", "cairo"),
    "TR": ("turkey", "türkiye", "istanbul", "ankara"),
    "IL": ("israel", "tel aviv"),
    "RO": ("romania", "bucharest", "cluj"),
    "UA": ("ukraine", "kyiv", "kiev", "lviv"),
    "HU": ("hungary", "budapest"),
    "GR": ("greece",),
    "LV": ("latvia", "riga"),
    "LT": ("lithuania", "vilnius"),
    "RS": ("serbia", "belgrade"),
    "BG": ("bulgaria",),
    "HR": ("croatia", "zagreb"),
    "SK": ("slovakia", "bratislava"),
    "SI": ("slovenia", "ljubljana"),
    "IS": ("iceland", "reykjavik"),
    "OM": ("oman", "muscat"),
    "JO": ("jordan", "amman"),
    "PE": ("peru", "lima"),
    "EC": ("ecuador", "quito", "guayaquil"),
    "UY": ("uruguay", "montevideo"),
    "VE": ("venezuela", "caracas"),
    "CR": ("costa rica", "san josé, costa rica"),
    "PA": ("panama", "panama city"),
    "MA": ("morocco", "casablanca", "rabat"),
    "TN": ("tunisia", "tunis"),
    "DZ": ("algeria", "algiers"),
    "GH": ("ghana", "accra"),
    "ET": ("ethiopia", "addis ababa"),
    "NP": ("nepal", "kathmandu"),
    "LB": ("lebanon", "beirut"),
    "IQ": ("iraq", "baghdad", "erbil"),
    "UZ": ("uzbekistan", "tashkent"),
    "KZ": ("kazakhstan", "almaty", "astana"),
}

# Home-market exception: every workplace mode (onsite / hybrid / remote) is
# accepted here without visa language. Not part of the international target
# list above; drives the Path "PK" keep, the Indeed Pakistan sweep and the
# Pakistan-local query pack.
LOCAL_ANY_MODE_COUNTRIES: tuple[str, ...] = ("PK",)

# Hard-blocked countries: dropped even for REMOTE roles when the listing is
# located there (or only open to that region) and names no supported country.
# India has its own stricter gate in agent/quality/geo_gate.py.
BLOCKED_COUNTRIES: tuple[str, ...] = ("BR",)

NON_TARGET_NAMES: dict[str, str] = {
    "FR": "France", "DK": "Denmark", "BE": "Belgium", "CZ": "Czechia", "PK": "Pakistan",
    "IN": "India", "JP": "Japan", "KR": "South Korea", "HK": "Hong Kong", "MY": "Malaysia",
    "CN": "China", "TW": "Taiwan", "PH": "Philippines", "ID": "Indonesia", "VN": "Vietnam",
    "TH": "Thailand", "BD": "Bangladesh", "LK": "Sri Lanka", "BR": "Brazil", "MX": "Mexico",
    "AR": "Argentina", "CO": "Colombia", "CL": "Chile", "ZA": "South Africa", "NG": "Nigeria",
    "KE": "Kenya", "EG": "Egypt", "TR": "Turkey", "IL": "Israel", "RO": "Romania",
    "UA": "Ukraine", "HU": "Hungary", "GR": "Greece", "LV": "Latvia", "LT": "Lithuania",
    "RS": "Serbia", "BG": "Bulgaria", "HR": "Croatia", "SK": "Slovakia", "SI": "Slovenia",
    "IS": "Iceland", "OM": "Oman", "JO": "Jordan", "PE": "Peru", "EC": "Ecuador",
    "UY": "Uruguay", "VE": "Venezuela", "CR": "Costa Rica", "PA": "Panama", "MA": "Morocco",
    "TN": "Tunisia", "DZ": "Algeria", "GH": "Ghana", "ET": "Ethiopia", "NP": "Nepal",
    "LB": "Lebanon", "IQ": "Iraq", "UZ": "Uzbekistan", "KZ": "Kazakhstan",
}

# ---------------------------------------------------------------- derived views

TARGET_ISO: tuple[str, ...] = tuple(m.iso for m in SUPPORTED_COUNTRIES)
TARGET_NAMES: tuple[str, ...] = tuple(m.name for m in SUPPORTED_COUNTRIES)
# Profile-facing market list (countries + remote regions), in display order.
SUPPORTED_MARKET_NAMES: tuple[str, ...] = TARGET_NAMES + tuple(REMOTE_REGIONS)
INDEED_COUNTRIES: tuple[str, ...] = tuple(m.indeed for m in SUPPORTED_COUNTRIES if m.indeed)
LINKEDIN_HUBS: tuple[str, ...] = tuple(h for m in SUPPORTED_COUNTRIES for h in m.hubs)

_BY_ISO = {m.iso: m for m in SUPPORTED_COUNTRIES}


def _marker_re(marker: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![a-z]){re.escape(marker)}(?![a-z])", re.I)


_TARGET_PATTERNS: list[tuple[int, str, re.Pattern[str]]] = sorted(
    ((len(mk), m.iso, _marker_re(mk)) for m in SUPPORTED_COUNTRIES for mk in m.markers),
    key=lambda t: t[0],
    reverse=True,
)
_OTHER_PATTERNS: list[tuple[int, str, re.Pattern[str]]] = sorted(
    ((len(mk), iso, _marker_re(mk)) for iso, mks in NON_TARGET_COUNTRIES.items() for mk in mks),
    key=lambda t: t[0],
    reverse=True,
)

# name / alias / iso (lowercase) -> ISO
_ALIAS_TO_ISO: dict[str, str] = {}
for _m in SUPPORTED_COUNTRIES:
    _ALIAS_TO_ISO[_m.iso.lower()] = _m.iso
    _ALIAS_TO_ISO[_m.name.lower()] = _m.iso
    for _mk in _m.markers:
        _ALIAS_TO_ISO.setdefault(_mk, _m.iso)
for _iso, _name in NON_TARGET_NAMES.items():
    _ALIAS_TO_ISO.setdefault(_iso.lower(), _iso)
    _ALIAS_TO_ISO.setdefault(_name.lower(), _iso)
for _iso, _mks in NON_TARGET_COUNTRIES.items():
    for _mk in _mks:
        _ALIAS_TO_ISO.setdefault(_mk, _iso)
_ALIAS_TO_ISO.update({"czech republic": "CZ", "uk": "GB", "gb": "GB", "great britain": "GB"})


def find_target_country(text: str) -> Optional[str]:
    """Longest supported-country marker found in ``text`` (word-bounded)."""
    if not text:
        return None
    for _ln, iso, pat in _TARGET_PATTERNS:
        if pat.search(text):
            return iso
    return None


def find_other_country(text: str) -> Optional[str]:
    """Longest known non-target country marker found in ``text``."""
    if not text:
        return None
    for _ln, iso, pat in _OTHER_PATTERNS:
        if pat.search(text):
            return iso
    return None


def country_code(value: str) -> Optional[str]:
    """Map an ISO code, country name or alias to ISO-2 (target or known non-target)."""
    key = (value or "").strip().casefold()
    if not key:
        return None
    return _ALIAS_TO_ISO.get(key)


def country_name(code: str) -> str:
    c = (code or "").strip().upper()
    if c in _BY_ISO:
        return _BY_ISO[c].name
    return NON_TARGET_NAMES.get(c, c)


def is_target(code_or_name: str) -> bool:
    iso = country_code(code_or_name) or (code_or_name or "").strip().upper()
    return iso in _BY_ISO


def iso_csv(codes: tuple[str, ...] | list[str] | None = None) -> str:
    return ",".join(codes or TARGET_ISO)


# ---------------------------------------------------------------- home country (profile)

# Indeed / JobSpy names that differ from the display name
_INDEED_ALIASES = {"CZ": "czech republic", "KR": "south korea", "HK": "hong kong", "GB": "uk", "US": "usa",
                   "AE": "united arab emirates"}


def all_country_choices() -> list[tuple[str, str]]:
    """(display name, ISO) for every country the agent can recognise, sorted by name."""
    out = {m.iso: m.name for m in SUPPORTED_COUNTRIES}
    out.update({k: v for k, v in NON_TARGET_NAMES.items() if k not in out})
    return sorted(((name, iso) for iso, name in out.items()), key=lambda x: x[0])


def indeed_country(iso: str) -> Optional[str]:
    """JobSpy/Indeed country name for an ISO code, or None when Indeed has no site there."""
    code = (iso or "").strip().upper()
    if not code:
        return None
    if code in _BY_ISO and _BY_ISO[code].indeed:
        return _BY_ISO[code].indeed
    name = _INDEED_ALIASES.get(code) or NON_TARGET_NAMES.get(code, "").casefold()
    if not name:
        return None
    try:
        from jobspy.model import Country

        ok = {part.strip() for c in Country for part in str(c.value).split(",")}
        return name if name in ok else None
    except Exception:  # noqa: BLE001 — jobspy not installed: let the caller try anyway
        return name
