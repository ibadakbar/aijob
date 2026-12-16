"""Startups hiring their first non-technical person (marketer, ops, sales, designer).

A seed company posting "first marketing hire" / "founding ops" is growing fast and
often has no in-house developer yet, so it buys product work from contractors.
Found through free web search on public ATS boards (Ashby, Lever, Greenhouse,
Workable) and Wellfound; each result becomes a *client* lead for the company.
"""

from __future__ import annotations

import re
import time
from datetime import date
from typing import Any
from urllib.parse import urlparse

from ._lead_builder import build_post_lead
from .base import FetchResult, LeadSourceAdapter, SourceMeta

_ATS = "(site:jobs.ashbyhq.com OR site:jobs.lever.co OR site:boards.greenhouse.io OR site:apply.workable.com)"
PHRASES = (
    '"first marketing hire"',
    '"founding marketer"',
    '"first operations hire"',
    '"founding operations"',
    '"first sales hire"',
    '"founding account executive"',
    '"first design hire"',
    '"founding designer"',
    '"first growth hire"',
    '"employee #1" OR "first employee"',
)
SEARCHES_PER_RUN = 3
_ROLE_WORD = re.compile(r"(?i)\b(marketing|marketer|growth|operations|ops|sales|account executive|designer|design|community|customer success)\b")
_ENGINEER = re.compile(r"(?i)\b(engineer|developer|cto|software|programmer)\b")


def build_queries(day: int | None = None) -> list[str]:
    day = date.today().toordinal() if day is None else day
    qs = [f"{_ATS} {p}" for p in PHRASES] + [f"site:wellfound.com/jobs {p}" for p in PHRASES[:4]]
    start = (day * SEARCHES_PER_RUN) % len(qs)
    return (qs[start:] + qs[:start])[:SEARCHES_PER_RUN]


def company_from_url(url: str) -> str:
    """jobs.ashbyhq.com/<company>/..., jobs.lever.co/<company>/..., boards.greenhouse.io/<company>/..."""
    p = urlparse(url)
    host = (p.hostname or "").lower()
    seg = [s for s in (p.path or "").split("/") if s]
    if not seg:
        return ""
    if any(h in host for h in ("ashbyhq.com", "lever.co", "greenhouse.io", "workable.com")):
        return seg[0].replace("-", " ").replace("_", " ").strip().title()
    if "wellfound.com" in host and "company" in seg:
        i = seg.index("company")
        return seg[i + 1].replace("-", " ").title() if i + 1 < len(seg) else ""
    return ""


def result_to_lead(row: dict[str, Any]):
    url = str(row.get("href") or row.get("link") or row.get("url") or "")
    title = str(row.get("title") or "").strip()
    body = str(row.get("body") or row.get("snippet") or "").strip()
    if not url.startswith("http"):
        return None
    company = company_from_url(url)
    # Must be a non-technical first hire — an engineering opening means they already hire devs
    if not company or not _ROLE_WORD.search(title) or _ENGINEER.search(title):
        return None
    lead = build_post_lead(
        source="first_hires",
        company=company,
        title=f"Hiring its first non-technical person — {title}"[:200],
        body=f"{company} is hiring: {title}\n{body}\nPosting: {url}",
        url=url,
        evidence_summary="Early-stage company hiring its first marketing/ops/sales person: growing, likely no in-house developer yet",
        raw={"via": "first_hires", "posting": url},
        risks="Job post for a non-engineering role: pitch contract product work to the founder; they did not ask for a developer",
    )
    if lead is not None:
        lead.lead_type = "client"  # type: ignore[assignment]
        lead.next_action = "Find the founder on the company site, look at the product, offer one concrete small build."
    return lead


class FirstHiresSource(LeadSourceAdapter):
    meta = SourceMeta(
        name="first_hires",
        official_api=False,
        notes="Free web search on public ATS boards for 'first marketing/ops/sales hire' postings (rotating, 3 per run).",
    )

    def fetch(self, criteria: Any, **kwargs: Any) -> FetchResult:
        search = kwargs.get("search")
        if search is None:
            try:
                from agent.discovery.jobs.google_dorks import _search_ddgs as search
            except Exception as exc:  # noqa: BLE001
                return FetchResult(errors=[f"first_hires: search unavailable: {exc}"])
        leads, errors, companies = [], [], set()
        queries = kwargs.get("queries") or build_queries()
        for i, q in enumerate(queries):
            if i:
                time.sleep(2.0)
            try:
                rows = search(q, num=10) or []
            except Exception as exc:  # noqa: BLE001
                errors.append(f"first_hires {q!r}: {exc}")
                continue
            for row in rows:
                lead = result_to_lead(row)
                if lead and lead.company.lower() not in companies:
                    companies.add(lead.company.lower())
                    leads.append(lead)
        return FetchResult(leads=leads, errors=errors, meta={"queries": queries})
