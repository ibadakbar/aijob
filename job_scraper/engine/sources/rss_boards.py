"""Small remote job boards that publish RSS: NoDesk and Jobspresso.

(Remote.co, JustRemote, DailyRemote and EU Remote Jobs were checked too: no working
public feed / blocked from this network, so they are not included.)
Feeds are short (10–20 items) and descriptions partial; the normal remote/visa gate
decides what survives.
"""

from __future__ import annotations

import html
import re
from email.utils import parsedate_to_datetime
from typing import Any

from ..model import NormalizedJob
from ..normalize import detect_country, detect_workplace, strip_html, title_matches_roles
from ..sponsorship import classify_sponsorship
from .base import FetchResult, SourceAdapter, SourceMeta

FEEDS = {
    "nodesk": "https://nodesk.co/remote-jobs/index.xml",
    "jobspresso": "https://jobspresso.co/feed/?post_type=job_listing",
}
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"


def _get(url: str) -> str:
    import requests

    r = requests.get(url, headers={"User-Agent": _UA}, timeout=30)
    r.raise_for_status()
    return r.text


def _tag(block: str, name: str) -> str:
    m = re.search(rf"<{name}[^>]*>(.*?)</{name}>", block, re.S)
    if not m:
        return ""
    val = m.group(1).strip()
    val = re.sub(r"^<!\[CDATA\[(.*)\]\]>$", r"\1", val, flags=re.S)
    return html.unescape(val).strip()


def parse_feed(xml: str, board: str) -> list[dict[str, str]]:
    out = []
    for block in xml.split("<item>")[1:]:
        title = strip_html(_tag(block, "title"))
        company, location = "", ""
        creator = _tag(block, "dc:creator")
        if creator:  # Jobspresso: "Block<br>⚲&nbsp;Europe"
            parts = re.split(r"<br\s*/?>", creator)
            company = strip_html(parts[0])
            if len(parts) > 1:
                location = strip_html(parts[1]).replace("⚲", "").replace("\xa0", " ").strip()
        m = re.match(r"(?P<role>.+?)\s+at\s+(?P<company>[^|]+)$", title)
        if not company and m:  # NoDesk: "Role at Company"
            title, company = m.group("role").strip(), m.group("company").strip()
        desc = strip_html(_tag(block, "content:encoded") or _tag(block, "description"))
        desc = re.sub(r"The post .* appeared first on .*$", "", desc).strip()
        out.append(
            {
                "title": title,
                "company": company or board,
                "location": location,
                "url": _tag(block, "link") or _tag(block, "guid"),
                "date": _tag(block, "pubDate"),
                "description": desc,
            }
        )
    return out


class RssBoardsSource(SourceAdapter):
    meta = SourceMeta(name="rss_boards", official_api=True, notes="NoDesk + Jobspresso public RSS job feeds.")

    def fetch(self, *, role_filter: bool = True, max_jobs: int = 40, **_: Any) -> FetchResult:
        jobs: list[NormalizedJob] = []
        errors: list[str] = []
        for board, url in FEEDS.items():
            try:
                items = parse_feed(_get(url), board)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"rss_boards {board}: {exc}")
                continue
            for it in items:
                if not it["title"] or not it["url"]:
                    continue
                if role_filter and not title_matches_roles(it["title"]):
                    continue
                published = None
                try:
                    published = parsedate_to_datetime(it["date"]).date().isoformat()
                except (TypeError, ValueError):
                    pass
                loc = it["location"] or "Remote"
                desc = f"{it['description']}\n\nRemote job board listing ({board})."
                jobs.append(
                    NormalizedJob(
                        title=it["title"],
                        company=it["company"],
                        url=it["url"],
                        source=board,
                        location=loc,
                        country=detect_country(loc, desc),
                        workplace=detect_workplace(loc, desc, explicit="remote"),
                        published_date=published,
                        description=desc,
                        sponsorship=classify_sponsorship(desc, source_url=it["url"]),
                        status="open",
                        raw={"board": board},
                    )
                )
                if len(jobs) >= max_jobs:
                    break
        return FetchResult(jobs=jobs, errors=errors, meta={"feeds": list(FEEDS)})
