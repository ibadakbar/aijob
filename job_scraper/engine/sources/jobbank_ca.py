"""Canada Job Bank — software / web developer jobs with a foreign-worker signal.

Job Bank (jobbank.gc.ca, Government of Canada) has two useful public filters:
- ``fskl=101010`` "LMIA requested": the employer is applying to hire a foreign worker
  (Labour Market Impact Assessment — the Canadian work-permit sponsorship step).
  These are marked sponsorship-verified, with the LMIA flag as evidence.
- ``fglo=1`` "Canadians and international candidates": open to applicants abroad, but
  that alone is not sponsorship — the listing text still goes through the normal
  classifier, so onsite roles only pass when the text offers sponsorship / relocation.

Occupation codes (NOC 2021): 21231 software engineers, 21232 software developers and
programmers, 21234 web developers. Search pages are HTML; each kept posting page is
read once for its description.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from ..model import NormalizedJob, SponsorshipEvidence, SponsorshipResult
from ..normalize import strip_html, title_matches_roles
from ..sponsorship import classify_sponsorship
from .base import FetchResult, SourceAdapter, SourceMeta

BASE = "https://www.jobbank.gc.ca"
NOC = {"21231": "software engineer", "21232": "software developer", "21234": "web developer"}
FILTERS = (("lmia", "fskl=101010"), ("international", "fglo=1"))
RUN_EVERY_HOURS = 12
MAX_DETAILS = 10  # Job Bank is slow (~15-20 s a page): LMIA rows are read first
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"
_ARTICLE = re.compile(r'(<article id="article-(\d+)".*?</article>)', re.S)


def _get(url: str) -> str:
    import requests

    r = requests.get(url, headers={"User-Agent": _UA}, timeout=60)
    r.raise_for_status()
    return r.text


def parse_results(page: str) -> list[dict[str, str]]:
    out = []
    for block, art_id in _ARTICLE.findall(page):
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", block)).strip()
        title_m = re.search(r'<span class="noctitle">\s*(.*?)\s*</span>', block, re.S)
        title = re.sub(r"<[^>]+>|\s+", " ", title_m.group(1)).strip() if title_m else ""
        href = re.search(r'href="(/jobsearch/jobposting/\d+)', block)
        biz = re.search(r'<li class="business">\s*(.*?)\s*</li>', block, re.S)
        loc = re.search(r'<li class="location">.*?</span>\s*(.*?)\s*</li>', block, re.S)
        date_m = re.search(r'<li class="date">\s*(.*?)\s*</li>', block, re.S)
        workplace = "onsite"
        if re.search(r"\bRemote\b", text[:200]):
            workplace = "remote"
        elif re.search(r"\bHybrid\b", text[:200]):
            workplace = "hybrid"
        out.append(
            {
                "id": art_id,
                "title": title,
                "url": BASE + href.group(1) if href else f"{BASE}/jobsearch/jobposting/{art_id}",
                "company": re.sub(r"<[^>]+>|\s+", " ", biz.group(1)).strip() if biz else "",
                "location": re.sub(r"^Location\s+", "", re.sub(r"<[^>]+>|\s+", " ", loc.group(1)).strip()) if loc else "",
                "date": re.sub(r"<[^>]+>|\s+", " ", date_m.group(1)).strip() if date_m else "",
                "workplace": workplace,
                "lmia": "yes" if "LMIA requested" in text or "LMIA approved" in text else "",
            }
        )
    return out


def _iso(d: str) -> str | None:
    try:
        return datetime.strptime(d.strip(), "%B %d, %Y").date().isoformat()
    except ValueError:
        return None


def lmia_sponsorship(url: str, desc: str) -> SponsorshipResult:
    base = classify_sponsorship(desc, source_url=url)
    if base.classification == "not_available":
        return base
    return SponsorshipResult(
        classification="verified_in_listing",
        confidence=0.85,
        evidence=[
            SponsorshipEvidence(
                excerpt="Job Bank: LMIA requested — the employer is applying to hire a foreign worker for this job.",
                source_url=url,
                pattern="jobbank LMIA requested",
            ),
            *base.evidence[:2],
        ],
        relocation_support=base.relocation_support,
        verified_at=datetime.now().date().isoformat(),
        notes="Canada Job Bank LMIA flag (work-permit sponsorship step).",
    )


class JobBankCanadaSource(SourceAdapter):
    meta = SourceMeta(
        name="jobbank_ca",
        official_api=False,
        notes="Government of Canada Job Bank: developer jobs with LMIA requested / open to international candidates.",
    )

    def fetch(self, *, role_filter: bool = True, max_jobs: int = 30, force: bool = False, **_: Any) -> FetchResult:
        import time
        from pathlib import Path

        stamp = Path(__file__).resolve().parents[2] / "cache" / ".last_jobbank_ca"
        try:  # slow government site: at most every RUN_EVERY_HOURS
            if not force and time.time() - stamp.stat().st_mtime < RUN_EVERY_HOURS * 3600:
                return FetchResult(jobs=[], errors=[], meta={"skipped": "not_due"})
        except OSError:
            pass
        try:
            stamp.parent.mkdir(parents=True, exist_ok=True)
            stamp.write_text(str(int(time.time())), encoding="utf-8")
        except OSError:
            pass
        jobs: list[NormalizedJob] = []
        errors: list[str] = []
        rows: dict[str, dict[str, str]] = {}
        for kind, flt in FILTERS:
            for noc, term in NOC.items():
                url = f"{BASE}/jobsearch/jobsearch?fn21={noc}&term={term.replace(' ', '+')}&sort=D&{flt}"
                try:
                    for r in parse_results(_get(url)):
                        prev = rows.get(r["id"])
                        if prev is None or (r["lmia"] and not prev["lmia"]):
                            rows[r["id"]] = {**r, "filter": kind}
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"jobbank_ca {kind}/{noc}: {exc}")
        ordered = sorted(rows.values(), key=lambda r: not r["lmia"])  # LMIA first
        reads = 0
        for r in ordered:
            if len(jobs) >= max_jobs or reads >= MAX_DETAILS:
                break
            if role_filter and not title_matches_roles(r["title"]):
                continue
            reads += 1
            try:
                desc = strip_html(_get(r["url"]))[:8000]
            except Exception as exc:  # noqa: BLE001
                if " 410 " in f" {exc} " or "expired" in str(exc).lower():
                    continue  # posting expired: not a lead
                errors.append(f"jobbank_ca posting {r['id']}: {exc}")
                desc = ""
            sponsorship = (
                lmia_sponsorship(r["url"], desc) if r["lmia"] else classify_sponsorship(desc, source_url=r["url"])
            )
            note = "LMIA requested (Job Bank)" if r["lmia"] else "Open to Canadians and international candidates (Job Bank filter)"
            jobs.append(
                NormalizedJob(
                    title=r["title"],
                    company=r["company"] or "Employer (Job Bank)",
                    url=r["url"],
                    source="jobbank_ca",
                    location=f"{r['location']}, Canada" if r["location"] else "Canada",
                    country="CA",
                    workplace=r["workplace"],  # type: ignore[arg-type]
                    published_date=_iso(r.get("date") or ""),
                    description=f"{note}.\n\n{desc}",
                    sponsorship=sponsorship,
                    status="open",
                    source_job_id=r["id"],
                    raw={"board": "jobbank_ca", "filter": r["filter"], "lmia": bool(r["lmia"])},
                )
            )
        return FetchResult(jobs=jobs, errors=errors, meta={"listed": len(rows), "read": reads})
