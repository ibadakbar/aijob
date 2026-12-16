"""Get on Board (getonbrd.com) — Latin-American tech job board with a public JSON API.

Docs: https://www.getonbrd.com/api (v0 search, no key needed).
Keeps only ``remote_modality == "fully_remote"`` (Get on Board's label for "remote,
any location"; ``remote_local`` means one country only) and listings written in
English, since a Spanish/Portuguese working language is not on the profile.
Listings that are remote but limited to LATAM residents are dropped.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from ..model import NormalizedJob
from ..normalize import strip_html, title_matches_roles
from ..sponsorship import classify_sponsorship
from .base import FetchResult, SourceAdapter, SourceMeta

API = "https://www.getonbrd.com/api/v0/search/jobs"
QUERIES = ["react", "next.js", "typescript", "full stack", "node", "shopify"]
PER_PAGE = 50
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"

# "Senior Full-Stack Engineer (LATAM)", "remote from Latin America only", ...
_LATAM_ONLY = re.compile(
    r"(?i)\(\s*latam\s*\)|\blatam\s+only\b|\b(?:based|located|reside|living)\s+in\s+(?:latam|latin\s+america)\b"
    r"|\b(?:latam|latin\s+america)[\s-]+based\b|\bfrom\s+(?:latam|latin\s+america)\s+only\b"
)


def _get(params: dict[str, Any]) -> dict[str, Any]:
    import requests

    r = requests.get(API, params=params, headers={"User-Agent": _UA}, timeout=30)
    r.raise_for_status()
    return r.json()


def keep(attrs: dict[str, Any]) -> tuple[bool, str]:
    """(keep?, reason) for one job's attributes."""
    if attrs.get("remote_modality") != "fully_remote":
        return False, "not_fully_remote"
    if attrs.get("lang") != "en":
        return False, "not_english"
    text = f"{attrs.get('title') or ''} {strip_html(attrs.get('description') or '')}"
    if _LATAM_ONLY.search(text):
        return False, "latam_only"
    return True, ""


def item_to_job(item: dict[str, Any]) -> NormalizedJob | None:
    attrs = item.get("attributes") or {}
    title = (attrs.get("title") or "").strip()
    url = ((item.get("links") or {}).get("public_url") or "").strip()
    if not title or not url:
        return None
    company = (
        (((attrs.get("company") or {}).get("data") or {}).get("attributes") or {}).get("name") or "Get on Board company"
    )
    parts = [
        strip_html(attrs.get(k) or "")
        for k in ("description", "functions", "desirable", "benefits", "projects")
    ]
    desc = "\n\n".join(p for p in parts if p)
    desc += "\n\nGet on Board listing: fully remote, any country (board label fully_remote), written in English."
    published = None
    ts = attrs.get("published_at")
    if isinstance(ts, (int, float)) and ts > 0:
        published = datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()
    salary = None
    lo, hi = attrs.get("min_salary"), attrs.get("max_salary")
    if lo or hi:
        salary = f"{lo or ''}-{hi or ''} USD/month".strip("-")
    return NormalizedJob(
        title=title,
        company=company,
        url=url,
        source="getonboard",
        location="Remote (worldwide)",
        country=None,
        workplace="remote",
        published_date=published,
        description=desc,
        salary=salary,
        sponsorship=classify_sponsorship(desc, source_url=url),
        status="open",
        source_job_id=str(item.get("id") or "") or None,
        raw={"board": "getonboard", "remote_modality": attrs.get("remote_modality"), "lang": attrs.get("lang")},
    )


class GetOnBoardSource(SourceAdapter):
    meta = SourceMeta(
        name="getonboard",
        official_api=True,
        notes="Get on Board public API (LATAM startups): fully-remote, English listings only.",
    )

    def fetch(self, *, role_filter: bool = True, max_jobs: int = 40, **_: Any) -> FetchResult:
        jobs: list[NormalizedJob] = []
        errors: list[str] = []
        seen: set[str] = set()
        dropped: dict[str, int] = {}
        for q in QUERIES:
            if len(jobs) >= max_jobs:
                break
            try:
                data = _get({"query": q, "per_page": PER_PAGE, "expand": '["company"]'})
            except Exception as exc:  # noqa: BLE001
                errors.append(f"getonboard {q}: {exc}")
                continue
            for item in data.get("data") or []:
                jid = str(item.get("id") or "")
                if not jid or jid in seen:
                    continue
                seen.add(jid)
                ok, why = keep(item.get("attributes") or {})
                if not ok:
                    dropped[why] = dropped.get(why, 0) + 1
                    continue
                job = item_to_job(item)
                if job is None or (role_filter and not title_matches_roles(job.title)):
                    continue
                jobs.append(job)
                if len(jobs) >= max_jobs:
                    break
        return FetchResult(jobs=jobs, errors=errors, meta={"queries": QUERIES, "seen": len(seen), "dropped": dropped})
