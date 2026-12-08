"""Find a hiring person's public LinkedIn profile for a strong job row.

Uses the same public web search the agent already uses (google_dorks
``_search_ddgs``): ``site:linkedin.com/in "<Company>" (recruiter OR talent OR
engineering manager OR CTO OR founder)``. A profile is accepted only when the
search result's title or snippet names the company, so a namesake at another
firm is not saved. Nothing is guessed: no result, no URL.
"""

from __future__ import annotations

import re
from typing import Optional

from agent.models.opportunity import OpportunityRecord

_IN_URL = re.compile(r"https?://(?:[a-z]{2,3}\.)?(?:www\.)?linkedin\.com/in/[A-Za-z0-9\-_%]+/?", re.I)
_ROLE_ORDER = (
    ("engineering manager", 5), ("head of engineering", 5), ("cto", 5), ("vp engineering", 5),
    ("talent", 4), ("recruit", 4), ("hiring", 4), ("people", 3), ("founder", 3), ("ceo", 2),
)
_GENERIC_COMPANY = {"", "unknown", "n/a", "confidential", "stealth", "stealth startup", "freelance"}


def _company_key(company: str) -> str:
    c = re.sub(r"\b(inc|llc|ltd|gmbh|limited|corp|co|plc|ag|bv|sa)\b\.?", " ", (company or "").lower())
    return re.sub(r"\s+", " ", c).strip(" ,.-")


def find_hiring_person(company: str, *, search=None) -> Optional[tuple[str, str]]:
    """(profile_url, 'Name – Headline') or None."""
    key = _company_key(company)
    if key in _GENERIC_COMPANY or len(key) < 3:
        return None
    if search is None:
        from agent.discovery.jobs.google_dorks import _search_ddgs as search  # noqa: N813
    q = (
        f'site:linkedin.com/in "{company}" '
        '("engineering manager" OR "talent acquisition" OR recruiter OR CTO OR "head of engineering" OR founder)'
    )
    best: Optional[tuple[int, str, str]] = None
    for row in search(q, num=8) or []:
        url = str(row.get("href") or row.get("link") or row.get("url") or "")
        m = _IN_URL.search(url)
        if not m:
            continue
        title = str(row.get("title") or "")
        body = str(row.get("body") or row.get("snippet") or "")
        blob = f"{title} {body}".lower()
        if key not in blob:
            continue  # must name the company
        score = max((w for k, w in _ROLE_ORDER if re.search(rf"\b{re.escape(k)}", blob)), default=1)
        if best is None or score > best[0]:
            best = (score, m.group(0).rstrip("/"), title.split("|")[0].strip()[:120])
    if best is None:
        return None
    return best[1], best[2]


def add_linkedin_person(rec: OpportunityRecord, *, search=None) -> bool:
    """Set ``rec.linkedin_url`` (and contact name if empty) from a verified search hit."""
    if rec.linkedin_url:
        return False
    hit = find_hiring_person(rec.company or "", search=search)
    if not hit:
        return False
    url, headline = hit
    rec.linkedin_url = url
    if not rec.contact_name and headline:
        rec.contact_name = headline.split(" - ")[0].split(" – ")[0].strip()[:80]
        if " - " in headline or " – " in headline:
            rec.contact_position = re.split(r" [-–] ", headline, maxsplit=1)[1][:120]
    return True
