"""Public posts on sites that block bots, found through free web search.

X, LinkedIn posts, Indie Hackers, Product Hunt, Facebook groups, Contra,
PeoplePerHour and Guru cannot be scraped directly (login walls / bot blocking).
Search engines index some of their public posts, so we run `site:` queries through the
free `ddgs` search and keep only results whose visible text says someone needs a
developer. Coverage is partial and results are only what the search engine shows;
no logins, no scraping behind logins, no private groups.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import date
from typing import Any
from urllib.parse import urlparse

from ..model import SearchCriteria
from ._client_signal import is_client_post
from ._lead_builder import build_post_lead
from .base import FetchResult, LeadSourceAdapter, SourceMeta

log = logging.getLogger("opportunity_agent")

SITES: dict[str, str] = {
    "x.com": "X",
    "linkedin.com/posts": "LinkedIn",
    "indiehackers.com": "Indie Hackers",
    "producthunt.com": "Product Hunt",
    "facebook.com/groups": "Facebook group",
    "contra.com": "Contra",
    "peopleperhour.com": "PeoplePerHour",
    "guru.com": "Guru",
}
PHRASES = (
    '"looking for a react developer"',
    '"need a next.js developer"',
    '"hiring a freelance developer"',
    '"looking for a freelance full stack developer"',
    '"need a developer" saas mvp',
    '"looking for an agency" react OR nextjs',
    '"need a website built"',
    '"looking for a web developer"',
    '"need a shopify developer"',
    '"looking for a mobile app developer" react native',
    '"need help building" mvp saas',
    '"hiring a developer" startup',
    '"looking for a cto" OR "technical cofounder" react',
    '"who can build" web app',
)


def build_queries(day_ordinal: int | None = None, per_run: int = 16) -> list[str]:
    """Rotate through every site x phrase combination so all get covered over a few runs."""
    day = date.today().toordinal() if day_ordinal is None else day_ordinal
    combos = [f"site:{site} {phrase}" for site in SITES for phrase in PHRASES]
    start = (day * per_run) % len(combos)
    rotated = combos[start:] + combos[:start]
    return rotated[:per_run]


def _label_for(url: str) -> str:
    low = url.lower()
    for key, label in SITES.items():
        if key in low or (key == "x.com" and "twitter.com" in low):
            return label
    return urlparse(url).hostname or "web"


def _company_from(url: str, title: str, label: str) -> str:
    p = urlparse(url)
    parts = [x for x in (p.path or "").split("/") if x]
    if label == "X" and parts:
        return f"@{parts[0]} (X)"
    if label == "LinkedIn" and len(parts) >= 2:
        slug = parts[1].split("_")[0]
        slug = re.sub(r"-(?=[a-z0-9]*\d)[a-z0-9]{6,12}$", "", slug).replace("-", " ").strip()
        return f"{slug.title()} (LinkedIn)" if slug else "LinkedIn poster"
    head = re.split(r"\s[-|–—]\s", title)[0].strip()
    return f"{head[:50]} ({label})" if head else f"{label} poster"


def result_to_lead(item: dict[str, Any]):
    url = str(item.get("href") or item.get("link") or item.get("url") or "").strip()
    title = str(item.get("title") or "").strip()
    snippet = str(item.get("body") or item.get("snippet") or "").strip()
    if not url.startswith("http"):
        return None
    text = f"{title}\n{snippet}"
    if not is_client_post(text):
        return None
    label = _label_for(url)
    return build_post_lead(
        source=f"web_posts_{label.split()[0].lower()}",
        company=_company_from(url, title, label),
        title=title or snippet[:120],
        body=snippet,
        url=url,
        evidence_summary=f"Public {label} post found via web search",
        raw={"via": "web_search", "site": label},
        risks=f"{label} post found via search - may be old or closed; contact only via a published email or public reply",
    )


class WebPostsSource(LeadSourceAdapter):
    meta = SourceMeta(
        name="web_posts",
        official_api=False,
        notes="Free web search (ddgs) for public client posts on X, LinkedIn, Indie Hackers, Product Hunt, Facebook groups, Contra, PeoplePerHour, Guru.",
    )

    def fetch(self, criteria: SearchCriteria, **kwargs: Any) -> FetchResult:
        try:
            from agent.discovery.jobs.google_dorks import _search_ddgs
        except Exception as exc:  # noqa: BLE001
            return FetchResult(errors=[f"web_posts: search backend unavailable: {exc}"])
        leads, errors, seen = [], [], set()
        queries = kwargs.get("queries") or build_queries()
        for i, q in enumerate(queries):
            if i:
                time.sleep(2.0)  # be gentle with the search engines
            try:
                rows = _search_ddgs(q, num=10)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"web_posts {q!r}: {exc}")
                continue
            for row in rows or []:
                try:
                    lead = result_to_lead(row)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"web_posts parse: {exc}")
                    continue
                if lead and lead.id not in seen:
                    seen.add(lead.id)
                    leads.append(lead)
        return FetchResult(leads=leads, errors=errors, meta={"queries": queries, "raw_count": len(leads)})
