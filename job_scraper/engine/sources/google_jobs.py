"""Google Jobs through SerpAPI (engine=google_jobs) — listings from every job board at once.

Optional: runs only when SERPAPI_KEY is set (env, Streamlit Secrets or .env) and shares
the monthly SerpAPI budget with the Google dork search (agent/discovery/jobs/google_dorks).
One search per run by default, rotating through remote-focused queries, with Google's
"work from home" filter (ltype=1).
"""

from __future__ import annotations

from datetime import date
from typing import Any

from ..model import NormalizedJob
from ..normalize import detect_country, detect_workplace, title_matches_roles
from ..sponsorship import classify_sponsorship
from .base import FetchResult, SourceAdapter, SourceMeta

QUERIES = (
    "React developer remote worldwide",
    "Full stack developer Next.js remote",
    "Frontend engineer TypeScript remote",
    "Software engineer visa sponsorship relocation React",
    "Shopify developer remote contract",
)
SEARCHES_PER_RUN = 1


def query_for_today(day: int | None = None) -> list[str]:
    d = date.today().toordinal() if day is None else day
    start = (d * SEARCHES_PER_RUN) % len(QUERIES)
    return (list(QUERIES[start:]) + list(QUERIES[:start]))[:SEARCHES_PER_RUN]


def row_to_job(row: dict[str, Any], query: str) -> NormalizedJob | None:
    title = str(row.get("title") or "").strip()
    company = str(row.get("company_name") or "").strip()
    links = [o.get("link") for o in row.get("apply_options") or [] if o.get("link")]
    url = str((links[0] if links else "") or row.get("share_link") or "")
    if not title or not url:
        return None
    ext = row.get("detected_extensions") or {}
    loc = str(row.get("location") or "")
    if ext.get("work_from_home"):
        loc = f"{loc} (Remote)".strip()
    desc = str(row.get("description") or "")
    return NormalizedJob(
        title=title,
        company=company or "Employer (Google Jobs)",
        url=url,
        source="google_jobs",
        location=loc,
        country=detect_country(loc, desc),
        workplace=detect_workplace(loc, desc, explicit="remote" if ext.get("work_from_home") else None),
        published_date=None,
        description=f"{desc}\n\nVia {row.get('via') or 'Google Jobs'} (Google Jobs search: {query}).",
        sponsorship=classify_sponsorship(desc, source_url=url),
        status="open",
        source_job_id=str(row.get("job_id") or "")[:120] or None,
        raw={"board": "google_jobs", "via": row.get("via"), "posted": ext.get("posted_at")},
    )


class GoogleJobsSource(SourceAdapter):
    meta = SourceMeta(
        name="google_jobs",
        official_api=True,
        notes="SerpAPI google_jobs (optional key; shares the monthly SerpAPI budget).",
    )

    def fetch(self, *, role_filter: bool = True, max_jobs: int = 30, **_: Any) -> FetchResult:
        from agent.discovery.jobs.google_dorks import _serpapi_count, _setting, serpapi_left

        key = _setting("SERPAPI_KEY")
        if not key:
            return FetchResult(jobs=[], errors=[], meta={"skipped": "no SERPAPI_KEY"})
        jobs: list[NormalizedJob] = []
        errors: list[str] = []
        import httpx

        for q in query_for_today():
            if serpapi_left() <= 0:
                return FetchResult(jobs=jobs, errors=errors, meta={"skipped": "SerpAPI monthly budget used"})
            params = {"engine": "google_jobs", "q": q, "ltype": 1, "hl": "en", "api_key": key}
            try:
                with httpx.Client(timeout=40.0) as client:
                    r = client.get("https://serpapi.com/search.json", params=params)
                if r.status_code in (401, 403, 429):
                    _serpapi_count(exhausted=True)
                    errors.append(f"google_jobs: SerpAPI HTTP {r.status_code}")
                    break
                r.raise_for_status()
                data = r.json()
                _serpapi_count()
            except Exception as exc:  # noqa: BLE001
                errors.append(f"google_jobs {q!r}: {exc}")
                continue
            for row in data.get("jobs_results") or []:
                job = row_to_job(row, q)
                if job is None or (role_filter and not title_matches_roles(job.title)):
                    continue
                jobs.append(job)
                if len(jobs) >= max_jobs:
                    break
        return FetchResult(jobs=jobs, errors=errors, meta={"queries": query_for_today()})
