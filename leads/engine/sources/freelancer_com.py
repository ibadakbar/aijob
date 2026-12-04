"""Freelancer.com public project listings (real buyers with a budget).

Uses the public, read-only projects API (no key, no login). One request per skill
query, polite spacing. The buyer's identity is not public, so contact stays the
project page; no email is invented.
"""

from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode

from job_scraper.engine.http import fetch_json

from ..model import SearchCriteria
from ._client_signal import criteria_roles, criteria_terms, matches_topic
from ._lead_builder import build_post_lead
from .base import FetchResult, LeadSourceAdapter, SourceMeta

API = "https://www.freelancer.com/api/projects/0.1/projects/active/"
QUERIES = ("react", "next.js", "typescript", "full stack developer", "saas web app")


def project_to_lead(p: dict[str, Any], terms: list[str] | None = None):
    title = str(p.get("title") or "").strip()
    desc = str(p.get("preview_description") or p.get("description") or "").strip()
    if not title or not matches_topic(f"{title} {desc}", terms):
        return None
    seo = str(p.get("seo_url") or "").strip().strip("/")
    pid = p.get("id")
    if not seo and not pid:
        return None
    url = f"https://www.freelancer.com/projects/{seo or pid}"
    published = None
    ts = p.get("time_submitted")
    if isinstance(ts, (int, float)):
        published = datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()
    budget = ""
    b = p.get("budget") or {}
    cur = (p.get("currency") or {}).get("code") or ""
    if isinstance(b, dict) and (b.get("minimum") or b.get("maximum")):
        budget = f"{b.get('minimum', '')}-{b.get('maximum', '')} {cur}".strip()
    return build_post_lead(
        source="freelancer_com",
        company=f"Freelancer.com client #{p.get('owner_id') or pid}",
        title=title,
        body=desc,
        url=url,
        published=published,
        evidence_summary="Freelancer.com public project with a posted budget",
        budget=budget,
        raw={"project_id": pid, "type": p.get("type"), "bid_count": (p.get("bidstats") or {}).get("bid_count")},
        terms=terms,
        risks="Marketplace project - many bidders; contact only through the project page",
    )


def clean_skill_queries(criteria: SearchCriteria) -> list[str]:
    from ._client_signal import clean_terms

    return clean_terms(getattr(criteria, "technologies", None) or [], max_terms=4)


class FreelancerComSource(LeadSourceAdapter):
    meta = SourceMeta(
        name="freelancer_com",
        official_api=True,
        notes="Freelancer.com public active-projects API (read-only, no key).",
    )

    def fetch(self, criteria: SearchCriteria, **kwargs: Any) -> FetchResult:
        if "freelancer_com" in {s.lower() for s in criteria.excluded_sources}:
            return FetchResult(meta={"skipped": "excluded_sources"})
        leads, errors, seen = [], [], set()
        terms = criteria_terms(criteria)
        # Search with the user's own roles + top skills (any profession)
        queries = kwargs.get("queries") or (
            criteria_roles(criteria, max_roles=4) + clean_skill_queries(criteria)
        )[:7] or list(QUERIES)
        for i, q in enumerate(queries):
            if i:
                time.sleep(1.5)
            url = f"{API}?{urlencode({'query': q, 'limit': 30, 'compact': 'true', 'job_details': 'false'})}"
            try:
                data = fetch_json(url, timeout=30.0, max_retries=1)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"freelancer_com {q!r}: {exc}")
                continue
            for p in ((data or {}).get("result") or {}).get("projects") or []:
                try:
                    lead = project_to_lead(p, terms) if isinstance(p, dict) else None
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"freelancer_com parse: {exc}")
                    continue
                if lead and lead.id not in seen:
                    seen.add(lead.id)
                    leads.append(lead)
        return FetchResult(leads=leads, errors=errors, meta={"raw_count": len(leads)})
