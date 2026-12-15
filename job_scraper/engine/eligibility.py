"""Read a job description for who may actually apply (zero LLM, rules only).

Ideas ported from career-ops (MIT, github.com/career-ops-hq/career-ops):
``country_eligibility_filter`` and ``visaRefusalPhrases()`` in scan.mjs, and the
geo-mismatch check in modes/oferta.md.

Three questions:

1. ``country_restriction`` — does the JD lock the role to people already in a
   country/region ("must be based in the UK", "right to work in Canada",
   "remote within the US")? A lock on a country the candidate is authorised in
   is not a lock for them. A widening phrase ("worldwide", "we sponsor visas")
   cancels the lock.
2. ``visa_refusal`` — does the JD explicitly refuse sponsorship?
3. ``attendance_requirement`` — a "remote" posting whose body demands office
   days ("3 days a week in our London office") is really hybrid.

Silence is never a refusal: no matching phrase means "no signal".
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Optional

from .markets import country_code, find_other_country, find_target_country

# ----------------------------------------------------------------- vocabulary

# Places a restriction can name besides single countries.
_REGION_WORDS = (
    r"the\s+u\.?s\.?a?\.?|u\.?s\.?a?\.?|united\s+states|america|north\s+america|"
    r"the\s+uk|u\.?k\.?|united\s+kingdom|great\s+britain|britain|england|"
    r"the\s+eu|e\.?u\.?|european\s+union|europe|eea|emea|latam|latin\s+america|"
    r"apac|asia|the\s+gcc|gcc|middle\s+east|the\s+netherlands|"
    r"[a-z][a-z.\-]+(?:\s+[a-z][a-z.\-]+){0,2}"  # a named place, up to 3 words
)

_PLACE = rf"(?P<place>(?:{_REGION_WORDS})(?![a-z]))"

# "must be based in X", "candidates must reside in X", "you need to be located in X"
_EXCLUSIONARY = [
    rf"\b(?:must|need\s+to|needs\s+to|required\s+to|have\s+to|should)\s+(?:currently\s+)?(?:be\s+)?"
    rf"(?:based|located|living|residing|reside|live|resident)\s+(?:in|within)\s+{_PLACE}",
    rf"\b(?:only|exclusively)\s+(?:open\s+to|accepting|considering|hiring)\s+(?:candidates|applicants|people|residents)?\s*"
    rf"(?:based|located|living|residing)?\s*(?:in|from|within)\s+{_PLACE}",
    rf"\b(?:candidates|applicants)\s+(?:must\s+be\s+)?(?:based|located|residing)\s+(?:in|within)\s+{_PLACE}\s+only\b",
    rf"\b(?:right|eligib(?:le|ility)|authori[sz](?:ed|ation)|legally\s+(?:authori[sz]ed|entitled|able))\s+to\s+work\s+(?:for\s+any\s+employer\s+)?(?:in|within)\s+{_PLACE}",
    rf"\bwork\s+authori[sz]ation\s+(?:in|for)\s+{_PLACE}",
    rf"\bremote\s*(?:\(|-|–|—|,)?\s*(?:within|in|from|across)\s+{_PLACE}\s*(?:only|\))",
    rf"\bremote\s+(?:within|across)\s+{_PLACE}",
    # "can be held ... remotely in the United States", "remotely on the East Coast of the US"
    rf"\bremotely\s+(?:on\s+the\s+\w+\s+coast\s+of|in|within)\s+{_PLACE}",
    rf"\bremote\b[^.\n]{{0,30}}?\bwithin\s+{_PLACE}",
    rf"\bremote\s*[(\-–—,:]\s*{_PLACE}\s*[-–—]?\s*only\b",
    rf"\b{_PLACE}[\s-]+only\s*[)\-–—,]?\s*remote\b",
    rf"\b{_PLACE}[\s-]+(?:based\s+)?(?:candidates|applicants|residents|citizens)\s+only\b",
    rf"\bopen\s+(?:only\s+)?to\s+(?:candidates|applicants|residents)\s+(?:based\s+|located\s+)?(?:in|of)\s+{_PLACE}",
    rf"\b(?:citizens?|permanent\s+residents?|green\s+card\s+holders?)\s+(?:of|in)\s+{_PLACE}\s+only\b",
    rf"\b(?:us|u\.s\.)\s+(?:citizenship|citizens?)\s+(?:is\s+)?required\b",
    rf"\bsecurity\s+clearance\b",
]
_EXCLUSIONARY_RE = [re.compile(p, re.I) for p in _EXCLUSIONARY]

# Phrases that widen eligibility past a single country.
_INCLUSIVE = [
    r"\bwork\s+from\s+anywhere\b",
    r"\b(?:remote|hire|hiring|open|work)\s+(?:from\s+)?anywhere\s+in\s+the\s+world\b",
    # (bare "anywhere in the world" is too loose: product blurbs say teams collaborate
    #  "from anywhere in the world" — it switched off real country locks)
    r"\bfully\s+remote\s*,?\s*(?:worldwide|global)\b",
    r"\bremote\s*[-–—(]?\s*(?:worldwide|global|international)\b",
    r"\b(?:worldwide|globally)\s+remote\b",
    r"\bfrom\s+any\s+(?:country|location|time\s*zone)\b",
    r"\bhire\s+(?:globally|internationally|worldwide)\b",
    r"\bwe\s+(?:hire|employ)\s+(?:people\s+)?(?:in|from)\s+(?:over\s+)?\d+\s+countries\b",
    r"\b(?:visa\s+sponsorship|work\s+permit)\s+(?:is\s+)?(?:available|provided|offered|support)\b",
    r"\bwe\s+(?:will|can|do|are\s+able\s+to)\s+sponsor\b",
    r"\bsponsorship\s+(?:is\s+)?available\b",
    r"\brelocation\s+(?:package|support|assistance|bonus)\b",
    r"\b(?:eor|employer\s+of\s+record|deel|remote\.com|oyster)\b",
    r"\bcontractors?\s+(?:anywhere|worldwide|globally)\b",
]
_INCLUSIVE_RE = re.compile("|".join(_INCLUSIVE), re.I)


def _visa_refusal_phrases() -> list[str]:
    sponsorship = ["sponsorship", "visa sponsorship", "work visa sponsorship"]
    any_sponsorship = sponsorship + ["company sponsorship", "employer sponsorship"]

    def cross(prefixes: Iterable[str], objects: Iterable[str]) -> list[str]:
        objs = list(objects)
        return [f"{p} {o}" for p in prefixes for o in objs]

    negs = ["not", "n't", "unable to", "not able to", "not currently able to", "not in a position to"]
    out: list[str] = []
    out += cross([f"{n} {v}" for n in negs for v in ("offer", "provide", "support")], sponsorship)
    out += cross([f"{n} include" for n in negs], ["visa sponsorship", "work visa sponsorship"])
    out += cross(
        [
            "authorization that does not require",
            "authorization that doesn't require",
            "authorisation that does not require",
            "authorisation that doesn't require",
            "must not require",
            "must not now or in the future require",
        ],
        any_sponsorship,
    )
    out += cross(["without requiring", "without needing", "without the need for"], any_sponsorship)
    out += [
        "without visa sponsorship",
        "not eligible for sponsorship",
        "not eligible for visa sponsorship",
        "ineligible for sponsorship",
        "ineligible for visa sponsorship",
        "sponsorship is not offered",
        "sponsorship not offered",
        "sponsorship is not provided",
        "sponsorship not provided",
        "sponsorship will not be offered",
        "sponsorship will not be provided",
        "sponsorship cannot be offered",
        "sponsorship cannot be provided",
        "sponsorship is not available",
        "sponsorship not available",
        "no visa sponsorship",
        "no sponsorship",
        "do not sponsor",
        "don't sponsor",
        "does not sponsor",
        "doesn't sponsor",
        "will not sponsor",
        "won't sponsor",
        "cannot sponsor",
        "can't sponsor",
        "unable to sponsor",
        "not able to sponsor",
        "now or in the future require sponsorship",
        "now or in the future require visa sponsorship",
        "require sponsorship now or in the future",
        "require visa sponsorship now or in the future",
        "relocation and visa sponsorship are not",
        "visa sponsorship and relocation support are not available",
    ]
    return out


_VISA_REFUSAL = sorted(set(_visa_refusal_phrases()), key=len, reverse=True)


def _fold(text: str) -> str:
    # Normalise curly apostrophes so "don’t sponsor" matches.
    return (text or "").replace("’", "'").replace("‘", "'").lower()


# "3 days a week in the office", "hybrid (2 days on-site)", "in-office Tuesday-Thursday"
_ATTENDANCE_RE = re.compile(
    r"\b(?:(?:\d|one|two|three|four|five)\s*(?:\+\s*)?(?:days?|x)\s*(?:a|per|/)?\s*(?:week|wk|month)\s*"
    r"(?:in|at|from)?\s*(?:the|our)?(?:\s+[A-Za-z]+){0,3}?\s*(?:office|hq|on[\s-]?site|studio))"
    r"|\b(?:in[\s-]office|on[\s-]?site)\s+(?:\d|one|two|three|four)\s*(?:days?)\b"
    r"|\bhybrid\s*\(\s*\d"
    r"|\bmandatory\s+(?:office|on[\s-]?site)\s+attendance\b"
    r"|\bmust\s+(?:be\s+able\s+to\s+)?(?:commute|come\s+into\s+the\s+office)\b",
    re.I,
)


# ----------------------------------------------------------------- results


@dataclass(frozen=True)
class Restriction:
    phrase: str  # verbatim snippet from the JD
    place: str  # place named by the phrase ("" when unknown)
    iso: str  # ISO-2 for the place when it is a country ("" for regions/unknown)


_REGION_RE = re.compile(
    r"\b(?:the\s+)?(?:eu|e\.u\.|european\s+union|europe|eea|emea|north\s+america|latam|"
    r"latin\s+america|apac|asia|gcc|middle\s+east|nordics|dach|benelux)\b",
    re.I,
)


def _place_iso(place: str) -> str:
    p = (place or "").strip(" .,;:()").lower()
    if not p:
        return ""
    if re.fullmatch(r"(?:the\s+)?u\.?s\.?a?\.?|america|united\s+states", p):
        return "US"
    if re.fullmatch(r"(?:the\s+)?u\.?k\.?|great\s+britain|britain|england", p):
        return "GB"
    code = country_code(p) or find_target_country(p) or find_other_country(p)
    return code or ""


_TRAILING_STOP = re.compile(r"(?:\s+(?:and|or|with|to|be|for|who|that|the|a|an|as|at))+$", re.I)


def _clean_place(place: str) -> str:
    return _TRAILING_STOP.sub("", (place or "").strip(" .,;:()")).strip()


def _snippet(text: str, start: int, end: int, pad: int = 40) -> str:
    s = max(0, start - pad)
    e = min(len(text), end + pad)
    return re.sub(r"\s+", " ", text[s:e]).strip()


def has_widening_phrase(text: str) -> bool:
    return bool(_INCLUSIVE_RE.search(text or ""))


def country_restriction(
    text: str,
    *,
    authorized_in: Iterable[str] = (),
) -> Optional[Restriction]:
    """First binding country/region lock in ``text`` the candidate can't meet.

    Returns ``None`` when there is no lock, when a widening phrase is present, or
    when every lock names a country in ``authorized_in``.
    """
    if not text or has_widening_phrase(text):
        return None
    allowed = {c for c in (country_code(a) or a.upper() for a in authorized_in) if c}
    for rx in _EXCLUSIONARY_RE:
        for m in rx.finditer(text):
            groups = m.groupdict()
            if "place" not in groups or groups.get("place") is None:
                # Place-less locks: "security clearance", "US citizenship required"
                if "citizen" in m.group(0).lower() and "US" in allowed:
                    continue
                return Restriction(phrase=_snippet(text, m.start(), m.end()), place="", iso="")
            place = _clean_place(groups["place"])
            iso = _place_iso(place)
            if iso:
                if iso in allowed:
                    continue
                return Restriction(phrase=_snippet(text, m.start(), m.end()), place=place, iso=iso)
            region = _REGION_RE.search(place)
            if region:
                return Restriction(
                    phrase=_snippet(text, m.start(), m.end()), place=region.group(0), iso=""
                )
            # "right to work in a fast-paced team" — not a place, no lock
    return None


def visa_refusal(text: str) -> str:
    """Verbatim-ish refusal phrase when the JD says it will not sponsor, else ''."""
    folded = _fold(text)
    if not folded:
        return ""
    for phrase in _VISA_REFUSAL:
        idx = folded.find(phrase)
        if idx >= 0:
            return _snippet(text, idx, idx + len(phrase))
    return ""


def attendance_requirement(text: str) -> str:
    """Snippet when a JD body demands office attendance, else ''."""
    m = _ATTENDANCE_RE.search(text or "")
    if not m:
        return ""
    before = (text or "")[max(0, m.start() - 25) : m.start()].lower()
    if re.search(r"\b(?:no|not|optional|never)\b", before):
        return ""
    return _snippet(text, m.start(), m.end())


# Regions with no target country in them. A remote listing located only there
# ("Remote - LATAM", "Latin America", "Africa") hires from that region.
_NONTARGET_REGION_RE = re.compile(
    r"(?<![a-z])(latam|latin america|south america|central america|sub-saharan africa|africa)(?![a-z])",
    re.I,
)
_ANYWHERE_RE = re.compile(r"(?<![a-z])(worldwide|anywhere|global|international)(?![a-z])", re.I)


def nontarget_region_only(location: str, country: str = "") -> str:
    """The region name when the location names only a non-target region, else ''."""
    loc = f"{location or ''} {country or ''}"
    m = _NONTARGET_REGION_RE.search(loc)
    if not m or _ANYWHERE_RE.search(loc):
        return ""
    if find_target_country(location or "") is not None:
        return ""  # "Remote, Africa or Germany" names a target too
    return m.group(1)
