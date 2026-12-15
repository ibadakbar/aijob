"""Hacker News "jobs" page — YC startups' own job posts.

GET https://hacker-news.firebaseio.com/v0/jobstories.json (free, no key), then each
item. Most posts link to the company's ATS board, so instead of the one linked role we
read the **whole board** through the existing Greenhouse / Lever / Ashby / Workable
adapters (full descriptions, role filter, all open roles at that startup). Other
links (YC job pages, company career pages) are read as one listing with the page text.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from ..http import fetch_json
from ..model import NormalizedJob
from ..normalize import detect_country, detect_workplace, strip_html, title_matches_roles
from ..sponsorship import classify_sponsorship
from .base import FetchResult, SourceAdapter, SourceMeta

IDS_URL = "https://hacker-news.firebaseio.com/v0/jobstories.json"
ITEM_URL = "https://hacker-news.firebaseio.com/v0/item/{id}.json"
MAX_AGE_DAYS = 45
MAX_PAGE_READS = 12
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"

# url -> (ats, board token)
_ATS = (
    ("greenhouse", re.compile(r"(?:boards|job-boards)(?:\.eu)?\.greenhouse\.io/(?:embed/job_board\?for=)?([A-Za-z0-9_-]+)")),
    ("lever", re.compile(r"jobs\.(?:eu\.)?lever\.co/([A-Za-z0-9_.-]+)")),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)")),
    ("workable", re.compile(r"apply\.workable\.com/([A-Za-z0-9_-]+)")),
)
_HIRING = re.compile(r"(?i)^(?P<company>.+?)\s*(?:\((?P<batch>YC\s*[A-Z]?\d{2})\))?\s+is\s+hiring\b\s*(?P<role>.*)$")


def ats_board(url: str) -> tuple[str, str] | None:
    for ats, rx in _ATS:
        m = rx.search(url or "")
        if m:
            return ats, m.group(1)
    return None


def parse_title(title: str) -> tuple[str, str, str]:
    """'Bild AI (YC W25) Is Hiring Founding Product Engineers' -> (company, role, batch)."""
    m = _HIRING.match((title or "").strip())
    if not m:
        return "", (title or "").strip(), ""
    role = re.sub(r"^(?:an?|the)\s+", "", m.group("role").strip(" –-:"), flags=re.I)
    return m.group("company").strip(), role, (m.group("batch") or "").replace(" ", "")


def _page_text(url: str) -> str:
    import requests

    r = requests.get(url, headers={"User-Agent": _UA}, timeout=20)
    r.raise_for_status()
    return strip_html(r.text)[:8000]


class HackerNewsJobsSource(SourceAdapter):
    meta = SourceMeta(
        name="hn_jobs",
        official_api=True,
        notes="HN jobstories (YC startups) → their whole ATS board via the existing adapters.",
    )

    def fetch(self, *, role_filter: bool = True, max_jobs: int = 80, **_: Any) -> FetchResult:
        from . import LIVE_SOURCES

        jobs: list[NormalizedJob] = []
        errors: list[str] = []
        try:
            ids = fetch_json(IDS_URL) or []
        except Exception as exc:  # noqa: BLE001
            return FetchResult(jobs=[], errors=[f"hn_jobs: {exc}"], meta={})
        now = datetime.now(timezone.utc).timestamp()
        boards: dict[tuple[str, str], str] = {}
        others: list[dict[str, Any]] = []
        for i in ids[:60]:
            try:
                it = fetch_json(ITEM_URL.format(id=i)) or {}
            except Exception as exc:  # noqa: BLE001
                errors.append(f"hn_jobs item {i}: {exc}")
                continue
            if now - float(it.get("time") or 0) > MAX_AGE_DAYS * 86400:
                continue
            company, role, batch = parse_title(str(it.get("title") or ""))
            url = str(it.get("url") or "")
            ab = ats_board(url)
            if ab and ab[0] in LIVE_SOURCES:
                boards.setdefault(ab, company or ab[1])
            else:
                others.append({**it, "_company": company, "_role": role, "_batch": batch})

        for (ats, token), company in boards.items():
            if len(jobs) >= max_jobs:
                break
            try:
                res = LIVE_SOURCES[ats]().fetch(
                    boards=[{"token": token, "company": company}], role_filter=role_filter,
                    max_jobs=20, max_per_board=20,
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"hn_jobs {ats}/{token}: {exc}")
                continue
            for j in res.jobs:
                j.raw = {**(j.raw or {}), "via": "hn_jobs", "board": f"{ats}:{token}"}
                jobs.append(j)

        reads = 0
        for it in others:
            if len(jobs) >= max_jobs or reads >= MAX_PAGE_READS:
                break
            role, url = it["_role"], str(it.get("url") or "")
            hn = f"https://news.ycombinator.com/item?id={it.get('id')}"
            if role_filter and not title_matches_roles(role or str(it.get("title") or "")):
                continue
            reads += 1
            text = strip_html(str(it.get("text") or ""))
            if url:
                try:
                    text = (text + "\n\n" + _page_text(url)).strip()
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"hn_jobs page {url[:60]}: {exc}")
            loc_m = re.search(r"\(([^)]*(?:remote|london|nyc|new york|san francisco|sf|berlin|toronto)[^)]*)\)", role, re.I)
            loc = loc_m.group(1) if loc_m else ""
            published = datetime.fromtimestamp(float(it.get("time") or now), tz=timezone.utc).date().isoformat()
            jobs.append(
                NormalizedJob(
                    title=(role or str(it.get("title") or ""))[:200],
                    company=it["_company"] or "YC startup",
                    url=url or hn,
                    source="hn_jobs",
                    location=loc,
                    country=detect_country(loc, text),
                    workplace=detect_workplace(loc, text),
                    published_date=published,
                    description=f"{it.get('title')}\n{text}\nHN post: {hn}",
                    sponsorship=classify_sponsorship(text, source_url=url or hn),
                    status="open",
                    source_job_id=str(it.get("id")),
                    raw={"via": "hn_jobs", "batch": it["_batch"], "hn": hn},
                )
            )
        return FetchResult(jobs=jobs, errors=errors, meta={"boards": len(boards), "pages": reads})
