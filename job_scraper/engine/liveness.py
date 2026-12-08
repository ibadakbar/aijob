"""Is a job posting still open? (career-ops liveness-api.mjs + liveness-core.mjs, MIT)

Two rungs, zero LLM:

1. ATS public API — exact answer from the employer's own board:
   Greenhouse ``boards-api.greenhouse.io/v1/boards/{board}/jobs/{id}``,
   Lever ``api.lever.co/v0/postings/{site}/{id}``,
   Ashby ``api.ashbyhq.com/posting-api/job-board/{board}`` (id listed?),
   SmartRecruiters ``api.smartrecruiters.com/v1/companies/{co}/postings/{id}``,
   Workable ``apply.workable.com/api/v1/widget/accounts/{acct}`` (shortcode listed?).
2. The page itself — HTTP 404/410, or closed-posting wording in the body.

Verdicts: ``open`` | ``closed`` | ``unknown``. Throttles, timeouts and DNS
failures are ``unknown``, never ``closed`` — a wrong "closed" hides a real job.
"""

from __future__ import annotations

import re
import urllib.error
from dataclasses import dataclass
from typing import Any, Optional

from .http import fetch_json, fetch_status

_CLOSED_BODY = re.compile(
    r"(no longer (?:available|accepting applications|open)|job (?:is )?not found|"
    r"position (?:has been )?(?:filled|closed)|this (?:job|position|role|posting) (?:is|has been) (?:closed|filled|removed)|"
    r"posting (?:has )?expired|job (?:posting )?(?:has )?expired|requisition (?:not found|closed)|"
    r"we(?:'|’)re no longer hiring for this|this job is no longer|the job you are looking for (?:is|was)|"
    r"page not found)",
    re.I,
)


@dataclass(frozen=True)
class Liveness:
    status: str  # open | closed | unknown
    via: str  # api:<ats> | page
    note: str = ""


def _gh(url: str) -> Optional[tuple[str, str]]:
    m = re.search(r"greenhouse\.io/(?:embed/job_app\?for=)?([A-Za-z0-9_-]+)/jobs/(\d+)", url)
    if m:
        return m.group(1), m.group(2)
    m = re.search(r"greenhouse\.io/embed/job_app\?for=([A-Za-z0-9_-]+)&token=(\d+)", url)
    if m:
        return m.group(1), m.group(2)
    return None


def _lever(url: str) -> Optional[tuple[str, str]]:
    m = re.search(r"jobs\.(?:eu\.)?lever\.co/([A-Za-z0-9_.-]+)/([0-9a-f-]{36})", url)
    return (m.group(1), m.group(2)) if m else None


def _ashby(url: str) -> Optional[tuple[str, str]]:
    m = re.search(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)/([0-9a-f-]{36})", url)
    return (m.group(1), m.group(2)) if m else None


def _smartr(url: str) -> Optional[tuple[str, str]]:
    m = re.search(r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_-]+)/(\d{6,})", url)
    return (m.group(1), m.group(2)) if m else None


def _workable(url: str) -> Optional[tuple[str, str]]:
    m = re.search(r"apply\.workable\.com/([A-Za-z0-9_-]+)/j/([A-Z0-9]{6,})", url)
    return (m.group(1), m.group(2)) if m else None


def _api_check(url: str) -> Optional[Liveness]:
    try:
        if (gh := _gh(url)) is not None:
            board, jid = gh
            try:
                fetch_json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{jid}", max_retries=1, timeout=15)
                return Liveness("open", "api:greenhouse")
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return Liveness("closed", "api:greenhouse", "404 from board API")
                return None
        if (lv := _lever(url)) is not None:
            site, pid = lv
            host = "api.eu.lever.co" if "eu.lever.co" in url else "api.lever.co"
            try:
                fetch_json(f"https://{host}/v0/postings/{site}/{pid}", max_retries=1, timeout=15)
                return Liveness("open", "api:lever")
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return Liveness("closed", "api:lever", "404 from postings API")
                return None
        if (ab := _ashby(url)) is not None:
            board, jid = ab
            data: Any = fetch_json(
                f"https://api.ashbyhq.com/posting-api/job-board/{board}", max_retries=1, timeout=20
            )
            ids = {str(j.get("id")) for j in (data or {}).get("jobs") or [] if isinstance(j, dict)}
            if ids:
                return Liveness("open" if jid in ids else "closed", "api:ashby", "" if jid in ids else "not on board")
            return None
        if (sr := _smartr(url)) is not None:
            co, pid = sr
            try:
                data = fetch_json(
                    f"https://api.smartrecruiters.com/v1/companies/{co}/postings/{pid}", max_retries=1, timeout=15
                )
                active = (data or {}).get("active")
                if active is False:
                    return Liveness("closed", "api:smartrecruiters", "inactive")
                return Liveness("open", "api:smartrecruiters")
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    return Liveness("closed", "api:smartrecruiters", "404 from postings API")
                return None
        if (wk := _workable(url)) is not None:
            acct, code = wk
            data = fetch_json(
                f"https://apply.workable.com/api/v1/widget/accounts/{acct}", max_retries=1, timeout=20
            )
            codes = {str(j.get("shortcode")) for j in (data or {}).get("jobs") or [] if isinstance(j, dict)}
            if codes:
                return Liveness("open" if code in codes else "closed", "api:workable", "" if code in codes else "not on board")
            return None
    except (urllib.error.URLError, TimeoutError, ValueError, RuntimeError):
        return None
    return None


def check(url: str) -> Liveness:
    url = (url or "").strip()
    if not url.startswith(("http://", "https://")):
        return Liveness("unknown", "none", "no url")
    api = _api_check(url)
    if api is not None:
        return api
    code, body = fetch_status(url)
    if code is None:
        return Liveness("unknown", "page", body)
    if code in (404, 410):
        return Liveness("closed", "page", f"http {code}")
    if code in (401, 403, 429) or code >= 500:
        return Liveness("unknown", "page", f"http {code}")
    if code >= 400:
        return Liveness("unknown", "page", f"http {code}")
    if isinstance(body, str) and _CLOSED_BODY.search(body):
        return Liveness("closed", "page", "closed wording on page")
    return Liveness("open", "page")
