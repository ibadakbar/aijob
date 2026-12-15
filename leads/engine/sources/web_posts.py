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


# X/Twitter: founders post "we're hiring ... DM me / email me" — the reply-first leads.
X_PHRASES = (  # loose on purpose: several quoted phrases return nothing for site:x.com
    "hiring react developer dm",
    "hiring full stack developer remote",
    '"looking for a developer" dm',
    '"looking for a react developer"',
    '"we\'re hiring" nextjs remote',
    "hiring freelance developer email",
    '"need a developer" mvp',
    "looking for contractor react nextjs",
    "hiring frontend engineer remote worldwide",
    '"technical cofounder" looking',
    "hiring node.js developer remote",
    '"we are hiring" developer remote',
)
X_PER_RUN = 4

# Job-change signals: a company that just got its first CTO / engineering lead usually
# builds the team next. Found as public LinkedIn posts via search.
SIGNAL_PHRASES = (
    '"excited to join" "as CTO"',
    '"joined as CTO"',
    '"as our new CTO"',
    '"new head of engineering"',
    '"first engineering hire"',
    '"building out the engineering team"',
    '"building our engineering team" startup',
    '"as founding engineer" hiring',
    '"new VP of engineering"',
    '"scaling the tech team" hiring',
)
SIGNAL_PER_RUN = 2


def build_queries(day_ordinal: int | None = None, per_run: int = 16) -> list[str]:
    """Rotate through every site x phrase combination so all get covered over a few runs,
    plus X_PER_RUN X/Twitter hiring searches every run."""
    day = date.today().toordinal() if day_ordinal is None else day_ordinal
    x_qs = [f"site:x.com {p}" for p in X_PHRASES]
    xs = (day * X_PER_RUN) % len(x_qs)
    x_pick = (x_qs[xs:] + x_qs[:xs])[:X_PER_RUN]
    s_qs = [f"site:linkedin.com/posts {p}" for p in SIGNAL_PHRASES]
    ss = (day * SIGNAL_PER_RUN) % len(s_qs)
    x_pick += (s_qs[ss:] + s_qs[:ss])[:SIGNAL_PER_RUN]
    combos = [f"site:{site} {phrase}" for site in SITES for phrase in PHRASES]
    start = (day * per_run) % len(combos)
    rotated = [q for q in combos[start:] + combos[:start] if q not in x_pick]
    return x_pick + rotated[: max(0, per_run - len(x_pick))]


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


_X_HIRING = re.compile(
    r"(?i)\b(?:we(?:'|’)?re|we\s+are|i(?:'|’)?m|now|currently)\s+hiring\b|"
    r"\bhiring\b[^.\n]{0,40}\b(?:developer|engineer|dev|programmer)s?\b|"
    r"\blooking\s+for\s+(?:a|an)\s+[^.\n]{0,30}(?:developer|engineer|dev)\b"
)
_X_SELF_PROMO = re.compile(
    r"(?i)\bi\s+(?:build|help|make|create|develop)\b|\bopen\s+(?:to|for)\s+work\b|"
    r"\bavailable\s+for\s+(?:work|hire|freelance)\b|\bhire\s+me\b|\bmy\s+(?:portfolio|services)\b"
)


def _x_hiring_post(text: str) -> bool:
    """A company/founder hiring post on X, not a developer advertising themselves."""
    return bool(_X_HIRING.search(text)) and not _X_SELF_PROMO.search(text)


_TEAM_SIGNAL = re.compile(
    r"(?i)\b(?:join(?:ed|ing)?|start(?:ed|ing)?|welcom\w*|announc\w*|promot\w*)\b[^.\n]{0,60}"
    r"\b(?:cto|chief\s+technology\s+officer|head\s+of\s+engineering|vp\s+(?:of\s+)?engineering|"
    r"engineering\s+(?:lead|manager)|founding\s+engineer|technical\s+co-?founder)\b|"
    r"\b(?:building|build(?:ing)?\s+out|scaling|grow(?:ing)?)\s+(?:out\s+)?(?:our|the|a)\s+"
    r"(?:engineering|tech|dev(?:elopment)?|product)\s+team\b|\bfirst\s+engineering\s+hire\b"
)


def _team_signal_post(text: str) -> bool:
    """A new technical leader / team-building announcement (not someone job-hunting)."""
    return bool(_TEAM_SIGNAL.search(text)) and not re.search(
        r"(?i)\bopen\s+to\s+work\b|\blooking\s+for\s+(?:a\s+)?(?:new\s+)?(?:role|job|position)\b", text
    )


def signal_to_lead(url: str, title: str, snippet: str):
    text = f"{title}\n{snippet}"
    if "linkedin.com/" not in url.lower() or not _team_signal_post(text):
        return None
    lead = build_post_lead(
        source="web_posts_signal",
        company=_company_from(url, title, "LinkedIn"),
        title=f"New tech leader / team building — {title or snippet[:100]}"[:200],
        body=snippet,
        url=url,
        evidence_summary="Public LinkedIn post: new CTO / engineering lead or team build-out (hiring usually follows)",
        raw={"via": "web_search", "site": "LinkedIn", "signal": "team_building"},
        risks="Signal, not a job post: congratulate + offer specific help; they may hire locally or not yet",
    )
    if lead is not None:
        lead.lead_type = "client"  # type: ignore[assignment]
        lead.next_action = "Comment/congratulate on the post, then DM the new leader with a short, specific offer."
    return lead


def result_to_lead(item: dict[str, Any]):
    url = str(item.get("href") or item.get("link") or item.get("url") or "").strip()
    title = str(item.get("title") or "").strip()
    snippet = str(item.get("body") or item.get("snippet") or "").strip()
    if not url.startswith("http"):
        return None
    text = f"{title}\n{snippet}"
    label = _label_for(url)
    if label == "LinkedIn" and not is_client_post(text):
        return signal_to_lead(url, title, snippet)
    # X: company "we're hiring" posts count too (not only "I need a freelancer")
    if not is_client_post(text) and not (label == "X" and _x_hiring_post(text)):
        return None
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
