"""Homerun public job feed (per-tenant Atom, no auth).

GET https://feed.homerun.co/{slug} returns an Atom feed of open vacancies with
descriptions inline. An unknown slug redirects to 404.homerun.co, which is
reported as a 404 so the registry sweep can retire the board.
Board list: the career-ops employer registry (CC BY 4.0).
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from ..http import UA
from ..model import NormalizedJob
from ..normalize import detect_country, detect_workplace, strip_html, title_matches_roles
from ..sponsorship import classify_sponsorship
from .base import FetchResult, SourceAdapter, SourceMeta

FEED_HOST = "feed.homerun.co"
_NS = {"a": "http://www.w3.org/2005/Atom"}
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,80}$", re.I)


def feed_url(slug: str) -> str:
    slug = slug.strip().lower()
    if not _SLUG_RE.match(slug):
        raise ValueError(f"homerun: bad slug {slug!r}")
    return f"https://{FEED_HOST}/{slug}"


def _fetch_feed(url: str, *, timeout: float = 30.0) -> bytes:
    req = Request(url, headers={"User-Agent": UA, "Accept": "application/atom+xml,application/xml,*/*"})
    with urlopen(req, timeout=timeout) as resp:  # noqa: S310 — fixed https host
        final = urlparse(resp.geturl()).hostname or ""
        if final.startswith("404."):
            raise HTTPError(url, 404, "Not Found (no such Homerun tenant)", hdrs=None, fp=None)
        return resp.read()


def _txt(el: ET.Element | None, path: str) -> str:
    if el is None:
        return ""
    found = el.find(path, _NS)
    return (found.text or "").strip() if found is not None and found.text else ""


def parse_feed(xml: bytes, company: str, slug: str) -> list[NormalizedJob]:
    root = ET.fromstring(xml)
    out: list[NormalizedJob] = []
    for entry in root.findall("a:entry", _NS):
        title = _txt(entry, "a:title")
        url = ""
        for link in entry.findall("a:link", _NS):
            href = (link.get("href") or "").strip()
            if href.startswith("https://") and link.get("rel", "alternate") == "alternate":
                url = href
                break
        if not title or not url:
            continue
        desc = strip_html(_txt(entry, "a:description") or _txt(entry, "a:content") or _txt(entry, "a:summary"))
        loc = _txt(entry, "a:location/a:name")
        etype = _txt(entry, "a:type/a:name") or None
        updated = _txt(entry, "a:updated")
        out.append(
            NormalizedJob(
                title=title,
                company=_txt(entry, "a:author/a:name") or company,
                url=url,
                source="homerun",
                location=loc,
                country=detect_country(loc, desc),
                workplace=detect_workplace(loc, desc),
                employment_type=etype,
                published_date=updated[:10] if len(updated) >= 10 else None,
                description=desc,
                salary=_txt(entry, "a:salary_indication") or None,
                sponsorship=classify_sponsorship(desc, source_url=url),
                status="open",
                source_job_id=_txt(entry, "a:id") or None,
                raw={"board": slug},
            )
        )
    return out


class HomerunSource(SourceAdapter):
    meta = SourceMeta(
        name="homerun",
        official_api=True,
        notes="Public Atom feed feed.homerun.co/<slug> (no auth); boards from the career-ops registry.",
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
                parsed = parse_feed(_fetch_feed(feed_url(slug)), company, slug)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"homerun/{slug}: {exc}")
                continue
            kept = 0
            for job in parsed:
                if role_filter and not title_matches_roles(job.title):
                    continue
                jobs.append(job)
                kept += 1
                if kept >= max_per_board or len(jobs) >= max_jobs:
                    break
            if len(jobs) >= max_jobs:
                break
        return FetchResult(jobs=jobs, errors=errors, meta={"boards": len(boards or [])})
