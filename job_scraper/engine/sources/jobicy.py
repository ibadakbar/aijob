"""Jobicy public remote jobs API.

GET https://jobicy.com/api/v2/remote-jobs?count=100&tag=…
Terms: credit Jobicy and link apply buttons to the original job URL.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from ..http import fetch_json
from ..model import NormalizedJob
from ..normalize import detect_country, detect_workplace, strip_html, title_matches_roles
from ..sponsorship import classify_sponsorship
from .base import FetchResult, SourceAdapter, SourceMeta

URL = "https://jobicy.com/api/v2/remote-jobs?count=100"
_DEFAULT_TAGS = ("", "react", "javascript", "typescript", "nodejs")


class JobicySource(SourceAdapter):
    meta = SourceMeta(
        name="jobicy",
        official_api=True,
        notes="Public Jobicy API; credit Jobicy + original job URL.",
    )

    def fetch(
        self,
        *,
        role_filter: bool = True,
        max_jobs: int = 50,
        tags: list[str] | None = None,
        **_: Any,
    ) -> FetchResult:
        jobs: list[NormalizedJob] = []
        errors: list[str] = []
        seen: set[str] = set()
        tag_list = list(tags) if tags is not None else list(_DEFAULT_TAGS)
        tag_list = tag_list[:5] or [""]
        # "Anywhere" jobs first (geo=anywhere = hires worldwide), then the normal feed
        passes = [(t, "anywhere") for t in tag_list] + [(t, "") for t in tag_list]

        for tag, geo in passes:
            endpoint = URL + (f"&tag={quote(str(tag).strip())}" if str(tag).strip() else "")
            if geo:
                endpoint += f"&geo={geo}"
            if len(jobs) >= max_jobs:
                break
            try:
                data = fetch_json(endpoint)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"jobicy/{tag or 'all'}: {exc}")
                continue
            rows = data.get("jobs") if isinstance(data, dict) else None
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict):
                    continue
                jid = str(row.get("id") or "")
                if jid and jid in seen:
                    continue
                if jid:
                    seen.add(jid)
                title = (row.get("jobTitle") or row.get("title") or "").strip()
                company = (row.get("companyName") or "").strip() or "Jobicy"
                url = (row.get("url") or row.get("jobUrl") or "").strip()
                if not title or not url:
                    continue
                if role_filter and not title_matches_roles(title):
                    industry = str(row.get("jobIndustry") or "").lower()
                    if not any(
                        k in industry
                        for k in ("software", "it", "tech", "development", "engineering")
                    ):
                        continue
                loc = (row.get("jobGeo") or "Remote").strip() or "Remote"
                desc = strip_html(row.get("jobDescription") or row.get("description") or "")
                desc = (desc + "\n\nRemote listing via Jobicy — apply at original URL.").strip()
                published = None
                pub = row.get("pubDate")
                if isinstance(pub, str) and len(pub) >= 10:
                    published = pub[:10]
                workplace = detect_workplace(loc, desc, explicit="remote")
                country = detect_country(loc, desc)
                sponsorship = classify_sponsorship(desc, source_url=url)
                salary = None
                if row.get("salaryMin") or row.get("salaryMax"):
                    currency = row.get("salaryCurrency") or "USD"
                    salary = f"{row.get('salaryMin') or ''}-{row.get('salaryMax') or ''} {currency}"
                jobs.append(
                    NormalizedJob(
                        title=title,
                        company=company,
                        url=url,
                        source="jobicy",
                        location=loc,
                        country=country,
                        workplace=workplace,
                        published_date=published,
                        description=desc,
                        salary=salary,
                        sponsorship=sponsorship,
                        status="open",
                        source_job_id=jid or None,
                        raw={"board": "jobicy", "level": row.get("jobLevel")},
                    )
                )
                if len(jobs) >= max_jobs:
                    break
            if len(jobs) >= max_jobs:
                break

        return FetchResult(
            jobs=jobs,
            errors=errors,
            meta={"attribution": "Source: Jobicy — link back to the original job URL."},
        )
