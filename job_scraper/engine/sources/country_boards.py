"""Country job boards with public JSON APIs (endpoints as used by career-ops providers, MIT).

- ``mycareersfuture``: Singapore government job board (MyCareersFuture)
- ``thehub``: Nordic startup jobs (Denmark, Sweden, Norway, Finland)
- ``justjoin``: Poland IT jobs (justjoin.it)
- ``nofluffjobs``: Poland / CEE IT jobs (nofluffjobs.com)

Each adapter lists recent postings, keeps the titles that pass the role filter,
then reads the detail endpoint for the JD text, because the gate needs the body
to judge country locks, visa wording and language. Polish boards are read
remote-first: an onsite Polish role without sponsorship is dropped by the gate
anyway, so fetching its detail page is wasted traffic.
"""

from __future__ import annotations

import json
import re
import time
import urllib.request
from typing import Any, Iterable, Optional
from urllib.parse import quote

from ..http import UA, fetch_json
from ..model import NormalizedJob
from ..normalize import detect_country, detect_workplace, strip_html, title_matches_roles
from ..sponsorship import classify_sponsorship
from .base import FetchResult, SourceAdapter, SourceMeta

DEFAULT_KEYWORDS = ("react", "frontend", "full stack", "next.js", "typescript", "node.js")


def _post_json(url: str, body: Any, *, content_type: str = "application/json", timeout: float = 25.0) -> Any:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"User-Agent": UA, "Accept": "application/json", "Content-Type": content_type},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _job(
    *,
    title: str,
    company: str,
    url: str,
    source: str,
    location: str,
    desc: str,
    published: Optional[str],
    job_id: str,
    workplace_hint: str = "",
    country_hint: Optional[str] = None,
) -> NormalizedJob:
    country = detect_country(location, desc) or country_hint
    workplace = workplace_hint or detect_workplace(location, desc)
    return NormalizedJob(
        title=title,
        company=company,
        url=url,
        source=source,
        location=location,
        country=country,
        workplace=workplace,  # type: ignore[arg-type]
        published_date=published,
        description=desc,
        sponsorship=classify_sponsorship(desc, source_url=url),
        status="open",
        source_job_id=job_id,
    )


def _keywords(kw: Optional[Iterable[str]]) -> list[str]:
    out = [k for k in (kw or DEFAULT_KEYWORDS) if k and k.strip()]
    return out[:8]


# --------------------------------------------------------------------------
# MyCareersFuture (Singapore)
# --------------------------------------------------------------------------


class MyCareersFutureSource(SourceAdapter):
    meta = SourceMeta(
        name="mycareersfuture",
        official_api=True,
        notes="api.mycareersfuture.gov.sg v2 search (POST) + job detail; Singapore",
    )

    def fetch(
        self,
        *,
        keywords: Optional[Iterable[str]] = None,
        max_jobs: int = 40,
        per_keyword: int = 20,
        role_filter: bool = True,
        **_: Any,
    ) -> FetchResult:
        jobs: list[NormalizedJob] = []
        errors: list[str] = []
        seen: set[str] = set()
        for kw in _keywords(keywords):
            try:
                data = _post_json(
                    f"https://api.mycareersfuture.gov.sg/v2/search?limit={per_keyword}&page=0",
                    {"search": kw, "sortBy": ["new_posting_date"], "page": 0},
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"mycareersfuture/{kw}: {exc}")
                continue
            for r in (data or {}).get("results") or []:
                uuid = str(r.get("uuid") or "")
                title = str(r.get("title") or "").strip()
                if not uuid or not title or uuid in seen:
                    continue
                if (r.get("address") or {}).get("isOverseas"):
                    continue
                if role_filter and not title_matches_roles(title):
                    continue
                seen.add(uuid)
                try:
                    d = fetch_json(f"https://api.mycareersfuture.gov.sg/v2/jobs/{uuid}", max_retries=1, timeout=20)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"mycareersfuture/{uuid}: {exc}")
                    continue
                desc = strip_html(str(d.get("description") or ""))
                company = str(((d.get("hiringCompany") or d.get("postedCompany")) or {}).get("name") or "").strip()
                meta = d.get("metadata") or {}
                url = str(meta.get("jobDetailsUrl") or f"https://www.mycareersfuture.gov.sg/job/{uuid}")
                posted = str(meta.get("newPostingDate") or meta.get("createdAt") or "")[:10] or None
                flex = " ".join(str(x.get("flexibleWorkArrangement") or "") for x in d.get("flexibleWorkArrangements") or [] if isinstance(x, dict))
                yrs = d.get("minimumYearsExperience")
                if yrs:
                    desc = f"{desc}\nMinimum {yrs} years of experience."
                jobs.append(
                    _job(
                        title=title,
                        company=company,
                        url=url,
                        source="mycareersfuture",
                        location="Singapore",
                        desc=f"{desc}\n{flex}".strip(),
                        published=posted,
                        job_id=uuid,
                        country_hint="SG",
                    )
                )
                if len(jobs) >= max_jobs:
                    return FetchResult(jobs=jobs, errors=errors, meta={"keywords": len(_keywords(keywords))})
                time.sleep(0.15)
        return FetchResult(jobs=jobs, errors=errors, meta={"keywords": len(_keywords(keywords))})


# --------------------------------------------------------------------------
# The Hub (Nordics)
# --------------------------------------------------------------------------


class TheHubSource(SourceAdapter):
    meta = SourceMeta(
        name="thehub",
        official_api=False,
        notes="thehub.io public feed api/v2/jobsandfeatured + api/jobs/{id}; Nordic startups",
    )

    def fetch(
        self,
        *,
        country_codes: Iterable[str] = ("EU",),
        pages: int = 4,
        max_jobs: int = 40,
        role_filter: bool = True,
        **_: Any,
    ) -> FetchResult:
        jobs: list[NormalizedJob] = []
        errors: list[str] = []
        seen: set[str] = set()
        for cc in country_codes:
            for page in range(1, max(1, pages) + 1):
                try:
                    data = fetch_json(
                        f"https://thehub.io/api/v2/jobsandfeatured?countryCode={quote(cc)}&page={page}",
                        max_retries=1,
                        timeout=20,
                    )
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"thehub/{cc}/{page}: {exc}")
                    break
                docs = ((data or {}).get("jobs") or {}).get("docs") or []
                if not docs:
                    break
                for j in docs:
                    jid = str(j.get("id") or "")
                    title = str(j.get("title") or "").strip()
                    if not jid or not title or jid in seen:
                        continue
                    if role_filter and not title_matches_roles(title):
                        continue
                    seen.add(jid)
                    try:
                        d = (fetch_json(f"https://thehub.io/api/jobs/{jid}", max_retries=1, timeout=20) or {}).get("doc") or {}
                    except Exception as exc:  # noqa: BLE001
                        errors.append(f"thehub/{jid}: {exc}")
                        d = {}
                    loc = j.get("location") or {}
                    location = str(loc.get("address") or ", ".join(x for x in (loc.get("locality"), loc.get("country")) if x))
                    desc = strip_html(str(d.get("description") or ""))
                    remote = bool(j.get("isRemote"))
                    jobs.append(
                        _job(
                            title=title,
                            company=str((j.get("company") or {}).get("name") or "").strip(),
                            url=f"https://thehub.io/jobs/{quote(jid)}",
                            source="thehub",
                            location=f"{location}{' (Remote)' if remote else ''}",
                            desc=desc,
                            published=str(d.get("publishedAt") or d.get("createdAt") or "")[:10] or None,
                            job_id=jid,
                            workplace_hint="remote" if remote else "",
                        )
                    )
                    if len(jobs) >= max_jobs:
                        return FetchResult(jobs=jobs, errors=errors, meta={})
                    time.sleep(0.15)
        return FetchResult(jobs=jobs, errors=errors, meta={})


# --------------------------------------------------------------------------
# justjoin.it (Poland)
# --------------------------------------------------------------------------


class JustJoinSource(SourceAdapter):
    meta = SourceMeta(
        name="justjoin",
        official_api=False,
        notes="justjoin.it candidate-api offers list + detail; remote offers only by default",
    )

    def fetch(
        self,
        *,
        pages: int = 3,
        page_size: int = 100,
        max_jobs: int = 40,
        remote_only: bool = True,
        role_filter: bool = True,
        **_: Any,
    ) -> FetchResult:
        jobs: list[NormalizedJob] = []
        errors: list[str] = []
        for page in range(max(1, pages)):
            url = (
                "https://justjoin.it/api/candidate-api/offers?"
                f"from={page * page_size}&itemsCount={page_size}&orderBy=descending&sortBy=publishedAt"
                "&keywordType=any&currency=pln&cityRadius=30&isPromoted=true"
            )
            try:
                data = fetch_json(url, max_retries=1, timeout=25)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"justjoin/{page}: {exc}")
                break
            offers = (data or {}).get("data") or []
            if not offers:
                break
            for o in offers:
                slug = str(o.get("slug") or "")
                title = str(o.get("title") or "").strip()
                wp = str(o.get("workplaceType") or "").lower()
                if not slug or not title:
                    continue
                if remote_only and wp != "remote":
                    continue
                if role_filter and not title_matches_roles(title):
                    continue
                try:
                    d = fetch_json(f"https://justjoin.it/api/candidate-api/offers/{quote(slug)}", max_retries=1, timeout=20)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"justjoin/{slug}: {exc}")
                    continue
                skills = ", ".join(str(s.get("name") or "") for s in (d.get("requiredSkills") or []) if isinstance(s, dict))
                desc = strip_html(str(d.get("body") or ""))
                if skills:
                    desc = f"{desc}\nRequired skills: {skills}"
                city = str(o.get("city") or "")
                jobs.append(
                    _job(
                        title=title,
                        company=str(o.get("companyName") or "").strip(),
                        url=f"https://justjoin.it/job-offer/{slug}",
                        source="justjoin",
                        location=f"{'Remote, ' if wp == 'remote' else ''}{city}, Poland".strip(", "),
                        desc=desc,
                        published=str(o.get("publishedAt") or "")[:10] or None,
                        job_id=slug,
                        workplace_hint=wp if wp in ("remote", "hybrid") else ("onsite" if wp == "office" else ""),
                        country_hint="PL",
                    )
                )
                if len(jobs) >= max_jobs:
                    return FetchResult(jobs=jobs, errors=errors, meta={})
                time.sleep(0.15)
        return FetchResult(jobs=jobs, errors=errors, meta={})


# --------------------------------------------------------------------------
# No Fluff Jobs (Poland / CEE)
# --------------------------------------------------------------------------


class NoFluffJobsSource(SourceAdapter):
    meta = SourceMeta(
        name="nofluffjobs",
        official_api=False,
        notes="nofluffjobs.com search API (POST, infiniteSearch) + posting detail; fully remote first",
    )

    def fetch(
        self,
        *,
        keywords: Optional[Iterable[str]] = None,
        max_jobs: int = 40,
        per_keyword: int = 40,
        remote_only: bool = True,
        role_filter: bool = True,
        **_: Any,
    ) -> FetchResult:
        jobs: list[NormalizedJob] = []
        errors: list[str] = []
        seen_ref: set[str] = set()
        for kw in _keywords(keywords):
            search = f"{kw} remote" if remote_only else kw
            try:
                data = _post_json(
                    "https://nofluffjobs.com/api/search/posting?sort=newest&pageTo=1"
                    f"&pageSize={per_keyword}&salaryCurrency=PLN&salaryPeriod=month&region=pl&language=en-GB&withSalaryMatch=true",
                    {"rawSearch": search, "criteria": "", "url": {"searchParam": search}, "pageSize": per_keyword, "withSalaryMatch": True},
                    content_type="application/infiniteSearch+json",
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"nofluffjobs/{kw}: {exc}")
                continue
            for p in (data or {}).get("postings") or []:
                ref = str(p.get("reference") or p.get("id") or "")
                slug = str(p.get("url") or "")
                title = str(p.get("title") or "").strip()
                if not slug or not title or ref in seen_ref:
                    continue
                remote = bool((p.get("location") or {}).get("fullyRemote") or p.get("fullyRemote"))
                if remote_only and not remote:
                    continue
                if role_filter and not title_matches_roles(title):
                    continue
                seen_ref.add(ref)
                try:
                    d = fetch_json(f"https://nofluffjobs.com/api/posting/{quote(slug)}", max_retries=1, timeout=20)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"nofluffjobs/{slug}: {exc}")
                    continue
                req = d.get("requirements") or {}
                musts = ", ".join(str(m.get("value") or "") for m in req.get("musts") or [] if isinstance(m, dict))
                parts = [
                    strip_html(str(req.get("description") or "")),
                    strip_html(str((d.get("details") or {}).get("description") or "")),
                    f"Must have: {musts}" if musts else "",
                ]
                desc = "\n".join(x for x in parts if x)
                posted = p.get("posted")
                pub = time.strftime("%Y-%m-%d", time.gmtime(posted / 1000)) if isinstance(posted, (int, float)) else None
                jobs.append(
                    _job(
                        title=title,
                        company=str(p.get("name") or "").strip(),
                        url=f"https://nofluffjobs.com/job/{slug}",
                        source="nofluffjobs",
                        location="Remote, Poland" if remote else "Poland",
                        desc=desc,
                        published=pub,
                        job_id=ref or slug,
                        workplace_hint="remote" if remote else "",
                        country_hint="PL",
                    )
                )
                if len(jobs) >= max_jobs:
                    return FetchResult(jobs=jobs, errors=errors, meta={})
                time.sleep(0.15)
        return FetchResult(jobs=jobs, errors=errors, meta={})


# --------------------------------------------------------------------------
# Relocate.me (jobs that come with relocation)
# --------------------------------------------------------------------------

_RELOC_HREF = re.compile(r'href="(/[a-z-]+/[a-z-]+/[a-z0-9-]+/([a-z0-9-]+)-(\d+))"')


class RelocateMeSource(SourceAdapter):
    meta = SourceMeta(
        name="relocate.me",
        official_api=False,
        notes="relocate.me listing pages + job pages (JSON-LD); robots.txt allows job pages, not /api/",
    )

    def fetch(self, *, pages: int = 4, max_jobs: int = 30, role_filter: bool = True, **_: Any) -> FetchResult:
        from ..jd_fetch import _get, _job_postings

        jobs: list[NormalizedJob] = []
        errors: list[str] = []
        seen: set[str] = set()
        links: list[tuple[str, str, str]] = []
        for page in range(1, max(1, pages) + 1):
            url = "https://relocate.me/international-jobs" + (f"?page={page}" if page > 1 else "")
            status, html = _get(url, 25)
            if status != 200 or not html:
                errors.append(f"relocate.me/page{page}: http {status}")
                break
            found = 0
            for path, slug, jid in _RELOC_HREF.findall(html):
                if jid in seen or path.startswith("/remote/remote/the-global-move"):
                    continue
                seen.add(jid)
                found += 1
                links.append((path, slug.replace("-", " "), jid))
            if not found:
                break
            time.sleep(0.3)

        for path, slug_title, jid in links:
            if role_filter and not title_matches_roles(slug_title):
                continue
            url = f"https://relocate.me{path}"
            status, html = _get(url, 25)
            if status != 200 or not html:
                errors.append(f"relocate.me/{jid}: http {status}")
                continue
            posts = _job_postings(html)
            if not posts:
                continue
            jp = posts[0]
            title = str(jp.get("title") or slug_title).strip()
            if role_filter and not title_matches_roles(title):
                continue
            org = jp.get("hiringOrganization") or {}
            loc = jp.get("jobLocation") or {}
            if isinstance(loc, list):
                loc = loc[0] if loc else {}
            addr = (loc.get("address") or {}) if isinstance(loc, dict) else {}
            country_name = addr.get("addressCountry")
            if isinstance(country_name, dict):
                country_name = country_name.get("name")
            location = ", ".join(str(x) for x in (addr.get("addressLocality"), country_name) if x)
            desc = strip_html(str(jp.get("description") or ""))
            remote = "TELECOMMUTE" in str(jp.get("jobLocationType") or "").upper()
            jobs.append(
                _job(
                    title=title,
                    company=str(org.get("name") or "").strip() if isinstance(org, dict) else "",
                    url=url,
                    source="relocate.me",
                    location=location + (" (Remote)" if remote else ""),
                    desc=desc,
                    published=str(jp.get("datePosted") or "")[:10] or None,
                    job_id=jid,
                    workplace_hint="remote" if remote else "onsite",
                )
            )
            if len(jobs) >= max_jobs:
                break
            time.sleep(0.3)
        return FetchResult(jobs=jobs, errors=errors, meta={"pages_links": len(links)})
