"""Himalayas public jobs API — worldwide remote listings.

GET https://himalayas.app/jobs/api/search?q=…  (or /jobs/api?limit=20)
Empty locationRestrictions ≈ worldwide. Attribute the source when presenting.

Each query runs in three modes: ``worldwide=true`` (no location limit),
``country=<home>`` (jobs whose allowed countries include the candidate's country,
e.g. Pakistan) and the plain search.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote

from ..http import fetch_json
from ..model import NormalizedJob
from ..normalize import detect_country, detect_workplace, strip_html, title_matches_roles
from ..sponsorship import classify_sponsorship
from .base import FetchResult, SourceAdapter, SourceMeta

SEARCH = "https://himalayas.app/jobs/api/search?q={q}"
HOME_COUNTRY = "Pakistan"


def _location_label(locs: list[str], mode: str, home: str) -> str:
    """Short, honest location text. Long country lists are summarised so they do not
    trip country filters (e.g. a 150-country list that happens to include India)."""
    if not locs:
        return "Worldwide"
    if mode == "country" and home in locs:
        if len(locs) == 1:
            return home
        return f"Remote — open to {home} + {len(locs) - 1} other countries"
    if len(locs) > 8:
        return f"Remote — {len(locs)} countries"
    return ", ".join(locs)
LIST = "https://himalayas.app/jobs/api?limit=20"

_DEFAULT_QUERIES = ("React", "Next.js", "TypeScript", "Full Stack", "Frontend")


class HimalayasSource(SourceAdapter):
    meta = SourceMeta(
        name="himalayas",
        official_api=True,
        notes="Public Himalayas search API; credit himalayas.app.",
    )

    def fetch(
        self,
        *,
        role_filter: bool = True,
        max_jobs: int = 40,
        queries: list[str] | None = None,
        home_country: str | None = HOME_COUNTRY,
        **_: Any,
    ) -> FetchResult:
        jobs: list[NormalizedJob] = []
        errors: list[str] = []
        seen: set[str] = set()
        qlist = [q for q in (queries or list(_DEFAULT_QUERIES)) if str(q).strip()][:5] or [""]

        modes: list[tuple[str, str]] = [("worldwide", "&worldwide=true")]
        if home_country:
            modes.append(("country", f"&country={quote(home_country)}"))
        modes.append(("plain", ""))
        plan = [(q, m, extra) for m, extra in modes for q in qlist]

        for q, mode, extra in plan:
            if len(jobs) >= max_jobs:
                break
            url = (SEARCH.format(q=quote(str(q).strip())) + extra) if str(q).strip() else LIST
            try:
                data = fetch_json(url)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"himalayas/{q or 'list'}: {exc}")
                continue
            if not isinstance(data, dict):
                continue
            for row in data.get("jobs") or []:
                if not isinstance(row, dict):
                    continue
                gid = str(row.get("guid") or row.get("applicationLink") or "")
                if gid and gid in seen:
                    continue
                if gid:
                    seen.add(gid)
                title = (row.get("title") or "").strip()
                company = (row.get("companyName") or "").strip() or "Himalayas"
                apply = (row.get("applicationLink") or row.get("url") or "").strip()
                if not title or not apply:
                    continue
                if role_filter and not title_matches_roles(title):
                    cats = " ".join(str(c) for c in (row.get("categories") or [])).lower()
                    if not any(
                        k in cats
                        for k in ("react", "typescript", "javascript", "frontend", "full-stack", "fullstack")
                    ):
                        continue
                locs = [str(x) for x in (row.get("locationRestrictions") or []) if x]
                loc = _location_label(locs, mode, home_country or "")
                desc = strip_html(row.get("description") or "")
                if not locs:
                    desc = (desc + "\n\nWorldwide / remote (Himalayas listing).").strip()
                elif home_country and home_country in locs and len(locs) > 1:
                    desc = (
                        desc + f"\n\nRemote — hires internationally; {home_country} is on the "
                        f"employer's list of {len(locs)} allowed countries (Himalayas)."
                    ).strip()
                published = _pub_date(row.get("pubDate"))
                workplace = detect_workplace(loc, desc, explicit="remote")
                country = detect_country(loc, desc)
                sponsorship = classify_sponsorship(desc, source_url=apply)
                salary = None
                if row.get("minSalary") or row.get("maxSalary"):
                    currency = row.get("currency") or "USD"
                    salary = f"{row.get('minSalary') or ''}-{row.get('maxSalary') or ''} {currency}"
                jobs.append(
                    NormalizedJob(
                        title=title,
                        company=company,
                        url=apply,
                        source="himalayas",
                        location=loc,
                        country=country,
                        workplace=workplace,
                        published_date=published,
                        description=desc,
                        salary=salary,
                        sponsorship=sponsorship,
                        status="open",
                        source_job_id=gid or None,
                        raw={"board": "himalayas", "seniority": row.get("seniority"), "mode": mode},
                    )
                )
                if len(jobs) >= max_jobs:
                    break
            if len(jobs) >= max_jobs:
                break

        return FetchResult(
            jobs=jobs,
            errors=errors,
            meta={"attribution": "Job data from Himalayas.app — link back to listing URL."},
        )


def _pub_date(raw: Any) -> str | None:
    if isinstance(raw, (int, float)):
        try:
            # Himalayas may send epoch seconds or ms
            ts = float(raw)
            if ts > 1e12:
                ts /= 1000.0
            return datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    if isinstance(raw, str) and len(raw) >= 10:
        return raw[:10]
    return None
