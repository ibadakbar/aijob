"""Recently funded startups, from public news RSS feeds.

A startup that just raised a seed / Series A round usually hires engineers within weeks,
often before it posts any job. Each funding headline becomes a "company" lead with the
startup's website (taken from the article's own links when it names the company), so
the contact chain can then look for a published email / founder on that site.

Read-only public RSS feeds. Feeds that refuse automated readers (HTTP 403) are not used.
"""

from __future__ import annotations

import html
import re
import urllib.request
from datetime import date, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlparse

from job_scraper.engine.http import UA

from ._lead_builder import build_post_lead
from .base import FetchResult, LeadSourceAdapter, SourceMeta

FEEDS: dict[str, str] = {
    "TechCrunch": "https://techcrunch.com/category/fundraising/feed/",
    "TechCrunch startups": "https://techcrunch.com/category/startups/feed/",
    "Crunchbase News": "https://news.crunchbase.com/feed/",
    "Tech.eu": "https://tech.eu/feed/",
    "Sifted": "https://sifted.eu/feed",  # European startups (EU-Startups blocks bots: Cloudflare)
    "Wamda": "https://www.wamda.com/feed",  # Gulf / Middle East / North Africa startup rounds
}
MAX_AGE_DAYS = 30
# Early rounds hire hands-on engineers; mega-rounds and VC funds are not leads.
MAX_ROUND_MUSD = 80.0
MAX_ARTICLE_LOOKUPS = 25

_RAISE = re.compile(
    r"^(?P<company>.{2,80}?)\s+(?:has\s+)?(?:raises?|raised|secures?|secured|closes?|closed|lands?|landed|bags?|nabs?|snags?)\b"
    r"(?P<rest>.*)$",
    re.I,
)
_AMOUNT = re.compile(r"(?i)([$€£])\s?(\d+(?:\.\d+)?)\s*(m|mn|million|b|bn|billion|k)\b")
_STAGE = re.compile(r"(?i)\b(pre-?seed|seed|series\s+[a-b])\b")
_NOT_A_STARTUP_ROUND = re.compile(
    r"(?i)\b(fund\s+(?:i|ii|iii|iv|v|\d)|venture\s+fund|new\s+fund|closes?\s+[$€£]?\d+\S*\s+fund|debt|ipo|acquires?|acquired)\b"
)
# Software-ish companies (the ones that hire developers)
_SOFTWARE = re.compile(
    r"(?i)\b(ai|saas|software|platform|app|api|developer|cloud|data|fintech|marketplace|"
    r"automation|startup|analytics|e-?commerce|cyber|security|agent|llm|web|mobile|devtools?)\b"
)
_SKIP_HOSTS = (
    "techcrunch.com", "crunchbase.com", "tech.eu", "twitter.com", "x.com", "linkedin.com",
    "facebook.com", "youtube.com", "instagram.com", "wikipedia.org", "bloomberg.com",
    "reuters.com", "wsj.com", "ft.com", "medium.com", "apple.com", "google.com", "github.com",
)


def _get(url: str, timeout: int = 20) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/rss+xml,text/xml,*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def _tag(block: str, name: str) -> str:
    m = re.search(rf"<{name}[^>]*>(.*?)</{name}>", block, re.S | re.I)
    if not m:
        return ""
    val = m.group(1).strip()
    val = re.sub(r"^<!\[CDATA\[(.*)\]\]>$", r"\1", val, flags=re.S)
    return html.unescape(val).strip()


def parse_feed(xml: str) -> list[dict[str, str]]:
    items = []
    for block in re.findall(r"<item\b.*?</item>", xml, re.S | re.I):
        items.append(
            {
                "title": _tag(block, "title"),
                "link": _tag(block, "link"),
                "date": _tag(block, "pubDate"),
                "content": _tag(block, "content:encoded") or _tag(block, "description"),
            }
        )
    return items


def _round_musd(rest: str) -> float | None:
    m = _AMOUNT.search(rest)
    if not m:
        return None
    n = float(m.group(2))
    unit = m.group(3).lower()
    if unit.startswith("b"):
        return n * 1000
    if unit == "k":
        return n / 1000
    return n


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def company_website(company: str, content: str) -> str:
    """The article's link to the startup itself (host contains the company's name)."""
    slug = _slug(company)[:12]
    if len(slug) < 3:
        return ""
    for href in re.findall(r'href=["\'](https?://[^"\']+)["\']', content or ""):
        host = (urlparse(href).hostname or "").lower().removeprefix("www.")
        if not host or any(host == h or host.endswith("." + h) for h in _SKIP_HOSTS):
            continue
        if slug in _slug(host.split(".")[0]) or _slug(host.split(".")[0]) in slug:
            return f"https://{host}"
    return ""


_DESCRIPTOR = re.compile(
    r"(?i)^(?:[\w&'-]+\s+){0,3}?(?:startup|start-up|scale-?up|company|firm|platform|maker|"
    r"provider|unicorn|[a-z]*tech)\s+"
)
# "UAE's NARVO", "Saudi Arabia’s OORI", "Lebanese-founded Burger Index", "Dubai-based X"
_OWNER = re.compile(r"^(?:[A-Z][\w.]*(?:\s+[A-Z][\w.]*)?['’]s\s+|[\w]+-(?:founded|based|born)\s+)")


def clean_company(raw: str) -> str:
    """'Dutch startup noew' -> 'noew'; headlines with no company name -> ''."""
    name = raw.strip(" ,'\"")
    if "," in name:  # "Kara, the chip-cooling startup" -> "Kara"
        name = name.split(",")[0].strip()
    name = _OWNER.sub("", name).strip(" ,'\"")
    name = _DESCRIPTOR.sub("", name).strip(" ,'\"")
    # "A crypto wunderkind", "Ex-special forces founders" — describes people, not a company
    if not name or re.match(r"(?i)^(?:a|an|the|this|two|three)\s", name):
        return ""
    if re.search(r"(?i)\b(founders?|veterans?|team|ex-|former|alums?)\b", name):
        return ""
    if len(name.split()) > 4:
        return ""
    return name


def funding_item_to_lead(item: dict[str, str], *, feed: str, today: date | None = None):
    title = re.sub(r"(?i)^(exclusive|scoop)\s*:\s*", "", item.get("title") or "").strip()
    m = _RAISE.match(title)
    if not m or _NOT_A_STARTUP_ROUND.search(title):
        return None
    company = clean_company(m.group("company"))
    if not company:
        return None
    rest = m.group("rest")
    musd = _round_musd(rest)
    if musd is not None and musd > MAX_ROUND_MUSD:
        return None
    content_text = re.sub(r"<[^>]+>", " ", item.get("content") or "")
    if not _SOFTWARE.search(f"{title} {content_text[:1500]}"):
        return None
    published = None
    try:
        dt = parsedate_to_datetime(item.get("date") or "")
        published = dt.date().isoformat()
        if dt.date() < (today or date.today()) - timedelta(days=MAX_AGE_DAYS):
            return None
    except (TypeError, ValueError):
        pass
    stage = _STAGE.search(title + " " + content_text[:600])
    round_txt = f"{stage.group(1).title() if stage else 'funding'}" + (f" ~${musd:g}M" if musd else "")
    website = company_website(company, item.get("content") or "")
    lead = build_post_lead(
        source="funding_news",
        company=company,
        title=f"Just raised {round_txt} — likely hiring engineers",
        body=f"{title}\n\n{content_text.strip()[:1500]}",
        url=item.get("link") or "",
        published=published,
        evidence_summary=f"{feed}: recently funded startup (hiring usually follows a new round)",
        raw={"website": website, "feed": feed, "round": round_txt, "via": "funding_news"},
        risks="Funding news, not a job post — reach out to the founder/company with a specific offer; no guarantee they are hiring",
    )
    if lead is not None:
        lead.lead_type = "client"  # type: ignore[assignment]
        lead.next_action = "Find the founder / careers page on the company site and send a short, specific note."
    return lead


class FundingNewsSource(LeadSourceAdapter):
    meta = SourceMeta(
        name="funding_news",
        official_api=False,
        notes="Public RSS: TechCrunch fundraising/startups, Crunchbase News, Tech.eu — seed–Series B software startups from the last 30 days.",
    )

    def fetch(self, criteria: Any, **kwargs: Any) -> FetchResult:
        leads, errors, seen = [], [], set()
        lookups = 0
        for feed, url in (kwargs.get("feeds") or FEEDS).items():
            try:
                items = parse_feed(_get(url))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"funding_news {feed}: {exc}")
                continue
            for it in items:
                try:
                    lead = funding_item_to_lead(it, feed=feed)
                    if lead and not lead.raw.get("website") and lookups < MAX_ARTICLE_LOOKUPS:
                        lookups += 1  # feed text had no company link: read the article
                        try:
                            lead.raw["website"] = company_website(lead.company, _get(lead.url, timeout=15))
                        except Exception:  # noqa: BLE001
                            pass
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"funding_news parse: {exc}")
                    continue
                key = (lead.company.lower() if lead else "")
                if lead and key not in seen:
                    seen.add(key)
                    leads.append(lead)
        return FetchResult(leads=leads, errors=errors, meta={"raw_count": len(leads)})
