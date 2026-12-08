"""Fetch one job page and pull out what the gate needs to decide.

Most job pages (freehire, Greenhouse, Lever, Ashby, Workable, Indeed, many
company sites) embed a schema.org ``JobPosting`` in JSON-LD. That carries the
full description, and often the exact list of countries applicants may live in
(``applicantLocationRequirements``), whether the job is remote
(``jobLocationType: TELECOMMUTE``) and an expiry date (``validThrough``).
Without JSON-LD the visible page text is used as the description.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Optional

from .http import UA
from .normalize import strip_html

_LD_RE = re.compile(r"<script[^>]*application/ld\+json[^>]*>(.*?)</script>", re.S | re.I)
_BODY_RE = re.compile(r"<body[^>]*>(.*)</body>", re.S | re.I)
_DROP_TAGS = re.compile(r"<(script|style|noscript|svg|nav|footer|header)[^>]*>.*?</\1>", re.S | re.I)


@dataclass
class Posting:
    ok: bool
    description: str = ""
    remote: Optional[bool] = None
    allowed_countries: list[str] = field(default_factory=list)  # names as published
    valid_through: Optional[str] = None
    date_posted: Optional[str] = None
    expired: bool = False
    http_status: Optional[int] = None
    via: str = ""  # jsonld | page
    error: str = ""


def _get(url: str, timeout: float) -> tuple[Optional[int], str]:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read(3_000_000)
            charset = resp.headers.get_content_charset() or "utf-8"
            return resp.status, raw.decode(charset, errors="replace")
    except urllib.error.HTTPError as exc:
        return exc.code, ""
    except Exception as exc:  # noqa: BLE001
        return None, str(exc)


def _job_postings(html: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for m in _LD_RE.finditer(html):
        try:
            data = json.loads(m.group(1).strip())
        except ValueError:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            it = stack.pop()
            if isinstance(it, list):
                stack.extend(it)
                continue
            if not isinstance(it, dict):
                continue
            if "@graph" in it:
                stack.extend(it["@graph"] if isinstance(it["@graph"], list) else [it["@graph"]])
            t = it.get("@type")
            if t == "JobPosting" or (isinstance(t, list) and "JobPosting" in t):
                out.append(it)
    return out


def _names(val: Any) -> list[str]:
    items = val if isinstance(val, list) else [val]
    names: list[str] = []
    for it in items:
        if isinstance(it, str):
            names.append(it.strip())
        elif isinstance(it, dict):
            n = it.get("name")
            if not n and isinstance(it.get("address"), dict):
                n = it["address"].get("addressCountry")
            if isinstance(n, dict):
                n = n.get("name")
            if n:
                names.append(str(n).strip())
    return [n for n in names if n]


def _is_past(stamp: Optional[str]) -> bool:
    if not stamp:
        return False
    try:
        dt = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt < datetime.now(timezone.utc)


def fetch_posting(url: str, *, timeout: float = 25.0) -> Posting:
    if not (url or "").startswith(("http://", "https://")):
        return Posting(ok=False, error="no url")
    status, html = _get(url, timeout)
    if status is None:
        return Posting(ok=False, error=html[:200])
    if status in (404, 410):
        return Posting(ok=True, expired=True, http_status=status, via="page", error=f"http {status}")
    if status >= 400 or not html:
        return Posting(ok=False, http_status=status, error=f"http {status}")

    posts = _job_postings(html)
    if posts:
        jp = posts[0]
        desc = strip_html(str(jp.get("description") or ""))
        loc_type = str(jp.get("jobLocationType") or "").upper()
        return Posting(
            ok=True,
            description=desc,
            remote=True if "TELECOMMUTE" in loc_type else None,
            allowed_countries=_names(jp.get("applicantLocationRequirements")),
            valid_through=str(jp.get("validThrough") or "") or None,
            date_posted=str(jp.get("datePosted") or "")[:10] or None,
            expired=False,  # validThrough is reported, not enforced: boards set it short and renew
            http_status=status,
            via="jsonld",
        )

    m = _BODY_RE.search(html)
    body = _DROP_TAGS.sub(" ", m.group(1) if m else html)
    text = strip_html(body)
    return Posting(ok=bool(text), description=text[:12000], http_status=status, via="page")


def validity_past(p: Posting) -> bool:
    return _is_past(p.valid_through)
