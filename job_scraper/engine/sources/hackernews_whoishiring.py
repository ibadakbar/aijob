"""Hacker News 'Ask HN: Who is hiring?' via Algolia — remote comments only.

Uses the public HN Search API. Contacts stay in description for upstream
email deobfuscation — never invents emails.
"""

from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from typing import Any

from ..http import fetch_json
from ..model import NormalizedJob
from ..normalize import detect_country, detect_workplace, strip_html, title_matches_roles
from ..sponsorship import classify_sponsorship
from .base import FetchResult, SourceAdapter, SourceMeta

STORIES = (
    "https://hn.algolia.com/api/v1/search_by_date"
    "?tags=story,author_whoishiring&hitsPerPage=10"
)
ITEM = "https://hn.algolia.com/api/v1/items/{oid}"

_ROLE_HINT = re.compile(
    r"(?i)\b(engineer|developer|designer|manager|lead|scientist|analyst|"
    r"architect|devops|sre|writer|marketer|support|head of|director|"
    r"frontend|front-end|full[-\s]?stack|backend|software)\b"
)
_REMOTE = re.compile(r"(?i)\bremote\b")


class HackerNewsWhoIsHiringSource(SourceAdapter):
    meta = SourceMeta(
        name="hackernews_whoishiring",
        official_api=True,
        notes="HN Algolia Who is hiring? monthly thread — remote comments.",
    )

    def fetch(
        self,
        *,
        role_filter: bool = True,
        max_jobs: int = 80,
        **_: Any,
    ) -> FetchResult:
        jobs: list[NormalizedJob] = []
        errors: list[str] = []
        try:
            stories = fetch_json(STORIES)
        except Exception as exc:  # noqa: BLE001
            return FetchResult(jobs=[], errors=[f"hn_whoishiring stories: {exc}"], meta={})

        story = next(
            (
                h
                for h in (stories.get("hits") or [])
                if str(h.get("title") or "").startswith("Ask HN: Who is hiring?")
            ),
            None,
        )
        if not story:
            return FetchResult(
                jobs=[],
                errors=["hn_whoishiring: no Who is hiring? thread found"],
                meta={},
            )

        oid = story.get("objectID")
        try:
            item = fetch_json(ITEM.format(oid=oid))
        except Exception as exc:  # noqa: BLE001
            return FetchResult(jobs=[], errors=[f"hn_whoishiring item: {exc}"], meta={})

        thread_title = str(story.get("title") or "")
        for child in item.get("children") or []:
            if not isinstance(child, dict):
                continue
            raw = child.get("text") or ""
            if not raw or not _REMOTE.search(raw):
                continue
            plain = strip_html(html.unescape(raw))
            first = plain.split("\n", 1)[0].strip()[:300]
            parts = [p.strip() for p in re.split(r"\s+[|•]\s+|\s+[—–]\s+", first) if p.strip()]
            company = parts[0] if parts else (child.get("author") or "HN")
            role = next(
                (p for p in parts[1:] if _ROLE_HINT.search(p)),
                first[:140] if first else "Remote role",
            )
            if role_filter and not title_matches_roles(role) and not title_matches_roles(plain[:400]):
                continue
            cid = child.get("id")
            url = f"https://news.ycombinator.com/item?id={cid}"
            published = None
            created = child.get("created_at_i") or child.get("created_at")
            try:
                if isinstance(created, (int, float)):
                    published = datetime.fromtimestamp(int(created), tz=timezone.utc).date().isoformat()
                elif isinstance(created, str) and len(created) >= 10:
                    published = created[:10]
            except (OverflowError, OSError, ValueError):
                published = None
            desc = plain
            # HN monthly threads stay relevant ~35d; boost Path A language when remote
            desc = (desc + "\n\nRemote (Hacker News Who is hiring?).").strip()
            workplace = detect_workplace("Remote", desc, explicit="remote")
            country = detect_country(first, desc)
            sponsorship = classify_sponsorship(desc, source_url=url)
            jobs.append(
                NormalizedJob(
                    title=role[:180],
                    company=str(company)[:120],
                    url=url,
                    source="hackernews_whoishiring",
                    location=first[:120] or "Remote",
                    country=country,
                    workplace=workplace,
                    published_date=published,
                    description=desc[:8000],
                    sponsorship=sponsorship,
                    status="open",
                    source_job_id=str(cid) if cid is not None else None,
                    raw={
                        "board": "hackernews_whoishiring",
                        "thread": thread_title,
                        "author": child.get("author"),
                    },
                )
            )
            if len(jobs) >= max_jobs:
                break

        return FetchResult(
            jobs=jobs,
            errors=errors,
            meta={"thread": thread_title, "object_id": oid},
        )
