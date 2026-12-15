"""Hacker News monthly "Ask HN: Freelancer? Seeking freelancer?" thread.

Real client demand: every top-level comment starting with "SEEKING FREELANCER" is a
company or person looking to hire. "SEEKING WORK" comments are developers (skipped).
Uses the public Algolia HN API. Email only if literally written in the comment.
"""

from __future__ import annotations

import re
import time
from datetime import date, datetime, timezone
from html import unescape
from typing import Any
from urllib.parse import urlencode

from job_scraper.engine.http import fetch_json
from job_scraper.engine.normalize import detect_country, detect_workplace

from ..contacts import build_contacts_from_listing
from ..dedupe import make_lead_id
from ..intent import classify_intent
from ..model import Evidence, Lead, SearchCriteria
from ..sanitize import safe_excerpt, sanitize_text
from .base import FetchResult, LeadSourceAdapter, SourceMeta

ALGOLIA_SEARCH = "https://hn.algolia.com/api/v1/search_by_date"
ALGOLIA_ITEM = "https://hn.algolia.com/api/v1/items/{id}"

_SEEKING_FREELANCER = re.compile(r"(?i)^\s*(?:\W{0,3})seeking\s+freelancer\b")
_STACK_RE = re.compile(
    r"(?i)\b(react(?:\.?js)?|next\.?js|typescript|javascript|node\.?js|full[-\s]?stack|"
    r"front[-\s]?end|saas|mern|web\s*app|web\s*dev\w*|mobile\s*app|react\s*native|supabase)\b"
)


def _html_to_text(html: str) -> str:
    text = re.sub(r"(?i)<\s*(?:br|p)\s*/?>", "\n", html or "")
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = unescape(text)
    return re.sub(r"[ \t]+", " ", text).strip()


# A monthly thread older than this is finished — its posts are stale.
THREAD_MAX_AGE_DAYS = 45
# "Who is hiring?" comments offering freelance/contract work (header line only).
_CONTRACT_HEADER = re.compile(r"(?i)\b(freelance|freelancer|contract(?:or)?|part[-\s]?time|fractional)\b")


def _recent_threads(title_re: str, n: int) -> list[str]:
    """IDs of recent whoishiring threads whose title matches, newest first."""
    since = int(time.time()) - THREAD_MAX_AGE_DAYS * 86400
    qs = urlencode(
        {
            "tags": "story,author_whoishiring",
            "numericFilters": f"created_at_i>{since}",
            "hitsPerPage": "10",
        }
    )
    data = fetch_json(f"{ALGOLIA_SEARCH}?{qs}")
    ids: list[str] = []
    for hit in data.get("hits") or []:
        if re.search(title_re, str(hit.get("title") or "")):
            ids.append(str(hit.get("objectID")))
        if len(ids) >= n:
            break
    return ids


def _latest_thread_ids(n: int = 2) -> list[tuple[str, str]]:
    """(thread_id, mode) pairs. HN stopped the monthly "Freelancer? Seeking freelancer?"
    thread after Oct 2025; when no recent one exists, read contract/freelance posts from
    the current "Who is hiring?" thread instead."""
    ids = _recent_threads(r"(?i)freelancer\?\s*seeking freelancer", n)
    if ids:
        return [(i, "freelancer") for i in ids]
    return [(i, "hiring") for i in _recent_threads(r"(?i)^ask hn: who is hiring\?", 1)]


def comment_to_lead(
    comment: dict[str, Any], *, thread_id: str, today: str, mode: str = "freelancer"
) -> Lead | None:
    """Turn one top-level thread comment into a lead; None when it is not a client.

    mode "freelancer": "SEEKING FREELANCER | ..." comments in the Freelancer thread.
    mode "hiring": "Who is hiring?" comments whose header offers freelance/contract work.
    """
    raw_html = comment.get("text") or ""
    text = _html_to_text(raw_html)
    if not text:
        return None
    if mode == "hiring":
        if not _CONTRACT_HEADER.search(text.split("\n", 1)[0]):
            return None
    elif not _SEEKING_FREELANCER.search(text):
        return None
    text = sanitize_text(text, max_len=6000)
    first_line = text.split("\n", 1)[0]
    header_parts = [p.strip() for p in first_line.split("|") if p.strip()]
    company = ""
    if len(header_parts) >= 2:
        company = re.sub(r"(?i)^seeking\s+freelancer\W*", "", header_parts[0]).strip()
        if not company:
            company = header_parts[1]
    if not company:
        company = f"{comment.get('author') or 'HN poster'} (HN)"
    company = company[:60]
    # A post with no stack word and no web/software cue is rarely a fit
    if not _STACK_RE.search(text) and not re.search(r"(?i)developer|engineer|software|web", text):
        return None
    cid = str(comment.get("id") or "")
    url = f"https://news.ycombinator.com/item?id={cid}" if cid else ""
    if not url:
        return None
    published = None
    created = comment.get("created_at")
    if isinstance(created, str) and len(created) >= 10:
        published = created[:10]
    elif isinstance(comment.get("created_at_i"), (int, float)):
        published = datetime.fromtimestamp(comment["created_at_i"], tz=timezone.utc).date().isoformat()
    title = first_line[:200]
    intent, intent_expl = classify_intent(
        title=title, description=text, lead_type_hint="freelance", source_kind="public_post"
    )
    contacts = build_contacts_from_listing(
        description=text, listing_url=url, company=company, check_mx=False
    )
    low = text.lower()
    return Lead(
        id=make_lead_id(source="hackernews_freelancer", company=company, title=title, url=url),
        name=f"{company} — {title}"[:180],
        lead_type="contract" if "contract" in low and "freelanc" not in low else "freelance",
        company=company,
        title=title,
        url=url,
        source="hackernews_freelancer",
        intent=intent,
        intent_explanation=intent_expl,
        evidence=[
            Evidence(
                summary="HN 'Seeking freelancer' monthly thread: explicit hiring post",
                excerpt=safe_excerpt(text, max_len=280),
                source_url=url,
                published_date=published,
                checked_date=today,
            )
        ],
        technical_requirements=sorted({m.group(0).lower() for m in _STACK_RE.finditer(text)}),
        profile_match_reasons=["hn_seeking_freelancer"],
        recommended_service="Freelance React/Next.js/full-stack delivery (reply via HN or published email).",
        contacts=contacts,
        location="",
        workplace=detect_workplace("", text, explicit="remote" if "remote" in low else None),
        country=detect_country("", text),
        published_date=published,
        checked_date=today,
        expired=False,
        risks=["HN comment — verify the role is still open; contact only via published email or reply"],
        next_action="Review the comment; contact only via published email or public reply (no auto-send).",
        raw={"thread": thread_id, "author": comment.get("author")},
    )


class HackerNewsFreelancerSource(LeadSourceAdapter):
    meta = SourceMeta(
        name="hackernews_freelancer",
        official_api=True,
        notes=(
            "Monthly 'Ask HN: Freelancer? Seeking freelancer?' thread via Algolia. "
            "Only SEEKING FREELANCER comments; email only if published in the comment."
        ),
    )

    def fetch(self, criteria: SearchCriteria, **kwargs: Any) -> FetchResult:
        if "hackernews_freelancer" in {s.lower() for s in criteria.excluded_sources}:
            return FetchResult(meta={"skipped": "excluded_sources"})
        leads: list[Lead] = []
        errors: list[str] = []
        today = date.today().isoformat()
        try:
            given = kwargs.get("thread_ids")
            threads = [(str(t), "freelancer") for t in given] if given else _latest_thread_ids(3)
        except Exception as exc:  # noqa: BLE001
            return FetchResult(errors=[f"hackernews_freelancer: {exc}"])
        if not threads:
            return FetchResult(meta={"skipped": "no_current_hn_thread", "raw_count": 0})
        thread_ids = [t for t, _ in threads]
        seen: set[str] = set()
        for tid, mode in threads:
            try:
                item = fetch_json(ALGOLIA_ITEM.format(id=tid), timeout=45.0)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"hackernews_freelancer item {tid}: {exc}")
                continue
            for child in item.get("children") or []:
                if not isinstance(child, dict):
                    continue
                try:
                    lead = comment_to_lead(child, thread_id=tid, today=today, mode=mode)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"hn freelancer parse: {exc}")
                    continue
                if lead and lead.id not in seen:
                    seen.add(lead.id)
                    leads.append(lead)
        return FetchResult(
            leads=leads,
            errors=errors,
            meta={
                "threads": list(thread_ids),
                "attribution": "Source: Hacker News via Algolia HN Search API.",
                "raw_count": len(leads),
            },
        )
