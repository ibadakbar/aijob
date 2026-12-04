"""Working Nomads public exposed_jobs feed.

GET https://www.workingnomads.com/api/exposed_jobs/
"""

from __future__ import annotations

from typing import Any

from ..http import fetch_json
from ..model import NormalizedJob
from ..normalize import detect_country, detect_workplace, strip_html, title_matches_roles
from ..sponsorship import classify_sponsorship
from .base import FetchResult, SourceAdapter, SourceMeta

URL = "https://www.workingnomads.com/api/exposed_jobs/"


class WorkingNomadsSource(SourceAdapter):
    meta = SourceMeta(
        name="workingnomads",
        official_api=True,
        notes="Public Working Nomads exposed_jobs JSON feed.",
    )

    def fetch(
        self,
        *,
        role_filter: bool = True,
        max_jobs: int = 50,
        **_: Any,
    ) -> FetchResult:
        jobs: list[NormalizedJob] = []
        errors: list[str] = []
        try:
            data = fetch_json(URL)
        except Exception as exc:  # noqa: BLE001
            return FetchResult(jobs=[], errors=[f"workingnomads: {exc}"], meta={})
        if not isinstance(data, list):
            return FetchResult(jobs=[], errors=["workingnomads: unexpected payload"], meta={})

        for row in data:
            if not isinstance(row, dict):
                continue
            title = (row.get("title") or "").strip()
            company = (row.get("company_name") or row.get("company") or "").strip() or "Working Nomads"
            url = (row.get("url") or "").strip()
            if not title or not url:
                continue
            tags = [t.strip() for t in str(row.get("tags") or "").split(",") if t.strip()]
            if row.get("category_name"):
                tags.append(str(row.get("category_name")))
            tag_blob = " ".join(tags).lower()
            if role_filter and not title_matches_roles(title):
                if not any(
                    k in tag_blob
                    for k in (
                        "react",
                        "typescript",
                        "javascript",
                        "frontend",
                        "full-stack",
                        "fullstack",
                        "node",
                        "software",
                        "developer",
                        "engineer",
                    )
                ):
                    continue
            loc = (row.get("location") or "Remote").strip() or "Remote"
            desc = strip_html(row.get("description") or "")
            desc = (desc + "\n\nRemote / nomad listing (Working Nomads).").strip()
            published = None
            pub = row.get("pub_date")
            if isinstance(pub, str) and len(pub) >= 10:
                published = pub[:10]
            workplace = detect_workplace(loc, desc, explicit="remote")
            country = detect_country(loc, desc)
            sponsorship = classify_sponsorship(desc, source_url=url)
            jobs.append(
                NormalizedJob(
                    title=title,
                    company=company,
                    url=url,
                    source="workingnomads",
                    location=loc,
                    country=country,
                    workplace=workplace,
                    published_date=published,
                    description=desc,
                    sponsorship=sponsorship,
                    status="open",
                    source_job_id=url,
                    raw={"board": "workingnomads", "tags": tags},
                )
            )
            if len(jobs) >= max_jobs:
                break

        return FetchResult(jobs=jobs, errors=errors, meta={"feed": URL})
