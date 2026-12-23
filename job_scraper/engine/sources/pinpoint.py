"""Pinpoint public postings feed (per-tenant JSON, no auth).

GET https://{slug}.pinpointhq.com/postings.json returns every open posting with
its description inline. Board list: the career-ops employer registry (CC BY 4.0).
"""

from __future__ import annotations

import re
from typing import Any

from ..http import fetch_json
from ..model import NormalizedJob
from ..normalize import detect_country, detect_workplace, strip_html, title_matches_roles
from ..sponsorship import classify_sponsorship
from .base import FetchResult, SourceAdapter, SourceMeta

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$", re.I)
_WORKPLACE = {"remote": "remote", "hybrid": "hybrid", "onsite": "onsite", "on_site": "onsite"}


def feed_url(slug: str) -> str:
    slug = slug.strip().lower()
    if not _SLUG_RE.match(slug):
        raise ValueError(f"pinpoint: bad slug {slug!r}")
    return f"https://{slug}.pinpointhq.com/postings.json"


def _location(row: dict[str, Any]) -> str:
    loc = row.get("location")
    if isinstance(loc, dict):
        parts = [loc.get(k) for k in ("city", "province", "country")]
        name = loc.get("name")
        bits = [str(p).strip() for p in parts if p and str(p).strip() and str(p) != "None"]
        if name and str(name).strip() and str(name) not in bits:
            bits.insert(0, str(name).strip())
        return ", ".join(dict.fromkeys(bits))
    return str(loc or "").strip()


def _salary(row: dict[str, Any]) -> str | None:
    if str(row.get("compensation_visible")).lower() not in ("true", "1"):
        return None
    lo, hi = row.get("compensation_minimum"), row.get("compensation_maximum")
    cur = row.get("compensation_currency") or ""
    per = row.get("compensation_frequency") or ""
    vals = [str(v) for v in (lo, hi) if v not in (None, "", "None")]
    if not vals:
        return None
    return f"{' - '.join(vals)} {cur} {per}".strip()


def job_from_row(row: dict[str, Any], company: str, slug: str) -> NormalizedJob | None:
    title = (row.get("title") or "").strip()
    url = (row.get("url") or "").strip()
    if not title or not url.startswith("https://"):
        return None
    loc = _location(row)
    desc = strip_html(
        "\n\n".join(
            str(row.get(k) or "")
            for k in ("description", "key_responsibilities", "skills_knowledge_expertise", "benefits")
            if row.get(k) and str(row.get(k)) != "None"
        )
    )
    explicit = _WORKPLACE.get(str(row.get("workplace_type") or "").lower())
    deadline = row.get("deadline_at")
    return NormalizedJob(
        title=title,
        company=company,
        url=url,
        source="pinpoint",
        location=loc,
        country=detect_country(loc, desc),
        workplace=detect_workplace(loc, desc, explicit=explicit),
        employment_type=row.get("employment_type_text") or row.get("employment_type"),
        description=desc,
        salary=_salary(row),
        sponsorship=classify_sponsorship(desc, source_url=url),
        application_deadline=str(deadline)[:10] if deadline and str(deadline) != "None" else None,
        status="open",
        source_job_id=str(row.get("id") or "") or None,
        raw={"board": slug},
    )


class PinpointSource(SourceAdapter):
    meta = SourceMeta(
        name="pinpoint",
        official_api=True,
        notes="Public /postings.json per tenant (no auth); boards from the career-ops registry.",
    )

    def fetch(
        self,
        *,
        boards: list[dict[str, str]] | None = None,
        role_filter: bool = True,
        max_jobs: int = 120,
        max_per_board: int = 25,
        **_: Any,
    ) -> FetchResult:
        jobs: list[NormalizedJob] = []
        errors: list[str] = []
        for board in boards or []:
            slug = (board.get("token") or "").strip()
            company = (board.get("company") or slug).strip()
            if not slug or slug.startswith("//") or company.upper() == "SKIP":
                continue
            try:
                data = fetch_json(feed_url(slug))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"pinpoint/{slug}: {exc}")
                continue
            rows = data.get("data") if isinstance(data, dict) else data
            if not isinstance(rows, list):
                errors.append(f"pinpoint/{slug}: unexpected payload")
                continue
            kept = 0
            for row in rows:
                if not isinstance(row, dict):
                    continue
                if role_filter and not title_matches_roles(str(row.get("title") or "")):
                    continue
                job = job_from_row(row, company, slug)
                if job is None:
                    continue
                jobs.append(job)
                kept += 1
                if kept >= max_per_board or len(jobs) >= max_jobs:
                    break
            if len(jobs) >= max_jobs:
                break
        return FetchResult(jobs=jobs, errors=errors, meta={"boards": len(boards or [])})
