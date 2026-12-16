"""Shopify store owners to pitch to — found with free web search ("powered by Shopify").

Stores built on Shopify say so in their footer, and search engines index that text.
A few rotating searches per run (niche × target market) collect store domains; each
becomes a *client* lead with its website, and the contact chain looks for a published
email on the store. Noisy by nature (directories, Shopify's own pages and marketplaces
are skipped), so leads are marked POTENTIAL_FIT and capped per run.
"""

from __future__ import annotations

import re
import time
from datetime import date
from typing import Any
from urllib.parse import urlparse

from ._lead_builder import build_post_lead
from .base import FetchResult, LeadSourceAdapter, SourceMeta

NICHES = (
    "skincare", "coffee", "pet supplies", "fitness apparel", "jewellery", "home decor",
    "supplements", "outdoor gear", "kids clothing", "tea", "candles", "bike parts",
)
MARKETS = ("UK", "Australia", "Canada", "Ireland", "New Zealand", "Netherlands", "Germany", "UAE")
SEARCHES_PER_RUN = 4
MAX_PER_RUN = 25
MAX_AUDITS = 8  # homepage checks per run (+ PageSpeed when PAGESPEED_API_KEY is set)

_SKIP_HOSTS = (
    "shopify.com", "myshopify.com", "shopifycdn", "amazon.", "ebay.", "etsy.com", "facebook.com", "instagram.com",
    "pinterest.", "youtube.com", "reddit.com", "linkedin.com", "trustpilot.", "wikipedia.org", "medium.com",
    "builtwith.com", "storeleads", "eachspy", "spy.", "storeinspector", "myip.ms", "wappalyzer", "similarweb.com", "store-locator", "tiktok.com", "x.com", "twitter.com",
    "yelp.", "tripadvisor.", "google.", "bing.", "yahoo.", "duckduckgo.", "apps.apple.com", "play.google.com",
    "wordpress.com", "wix.com", "squarespace.com", "bigcommerce.com", "gumroad.com", "ycombinator.com",
)
_DIRECTORY = re.compile(
    r"(?i)\b(top\s+\d+|best\s+\d+|\d+\s+best|list\s+of|examples?\s+of|directory|review[s]?\s+of|"
    r"shopify\s+stores|stores?\s+(?:list|database|finder)|store\s+spy|dropship\w*)\b|[\d,]{3,}\s+\w+\s+stores"
)


def build_queries(day: int | None = None) -> list[str]:
    d = date.today().toordinal() if day is None else day
    combos = [f'"powered by shopify" {n} {m}' for m in MARKETS for n in NICHES]
    start = (d * SEARCHES_PER_RUN) % len(combos)
    return (combos[start:] + combos[:start])[:SEARCHES_PER_RUN]


def store_host(url: str) -> str:
    host = (urlparse(url or "").hostname or "").lower().removeprefix("www.")
    if not host or "." not in host or any(s in host for s in _SKIP_HOSTS):
        return ""
    return host


def result_to_lead(row: dict[str, Any], query: str):
    url = str(row.get("href") or row.get("url") or row.get("link") or "")
    title = str(row.get("title") or "").strip()
    snippet = str(row.get("body") or row.get("snippet") or "").strip()
    host = store_host(url)
    if not host or _DIRECTORY.search(title):
        return None
    name = re.split(r"\s[-|–—:]\s", title)[0].strip() or host.split(".")[0].title()
    niche = query.split('"powered by shopify"')[-1].strip()
    lead = build_post_lead(
        source="shopify_stores",
        company=name[:80],
        title=f"Shopify store ({niche}) — pitch custom features / speed / conversion work"[:200],
        body=f"{title}\n{snippet}\nStore: https://{host}",
        url=f"https://{host}",
        evidence_summary="Shopify store found via search ('powered by Shopify'); a possible buyer of Shopify dev work",
        raw={"website": f"https://{host}", "via": "shopify_store_search", "query": query},
        risks="Cold lead: no stated need. Lead with one concrete improvement you spotted on their store",
    )
    if lead is not None:
        lead.lead_type = "client"  # type: ignore[assignment]
        lead.intent = "POTENTIAL_FIT"  # type: ignore[assignment]
        lead.next_action = "Audit the store (speed, mobile, checkout), then email one specific improvement + offer."
    return lead


def add_audit(lead: Any, audit: Any = None) -> bool:
    """Run the site audit and put any concrete problems into the lead (True if found)."""
    from ..site_audit import audit_site, pitch_line

    result = audit if audit is not None else audit_site(str((lead.raw or {}).get("website") or lead.url))
    line = pitch_line(result)
    lead.raw = {**(lead.raw or {}), "audit_issues": result.get("issues") or [], "pagespeed": result.get("pagespeed")}
    if not line:
        return False
    if lead.evidence:
        lead.evidence[0].summary = f"{line} Shopify store found via search ('powered by Shopify')."[:500]
    lead.title = f"Shopify store with fixable problems ({result['issues'][0]})"[:200]
    lead.next_action = (
        f"Pitch the fix: '{result['issues'][0]}' — offer a fixed-price speed/cleanup job; "
        "send a 2-minute video or a short before/after plan."
    )
    reasons = list(getattr(lead, "profile_match_reasons", None) or [])
    lead.profile_match_reasons = reasons + ["store_audit_issues"]
    return True


class ShopifyStoresSource(LeadSourceAdapter):
    meta = SourceMeta(
        name="shopify_stores",
        official_api=False,
        notes="Free web search for 'powered by Shopify' stores by niche and target market (rotating, capped).",
    )

    def fetch(self, criteria: Any, **kwargs: Any) -> FetchResult:
        search = kwargs.get("search")
        if search is None:
            try:
                from agent.discovery.jobs.google_dorks import _search_ddgs as search
            except Exception as exc:  # noqa: BLE001
                return FetchResult(errors=[f"shopify_stores: search unavailable: {exc}"])
        leads, errors, hosts = [], [], set()
        queries = kwargs.get("queries") or build_queries()
        for i, q in enumerate(queries):
            if i:
                time.sleep(2.0)
            try:
                rows = search(q, num=10) or []
            except Exception as exc:  # noqa: BLE001
                errors.append(f"shopify_stores {q!r}: {exc}")
                continue
            for row in rows:
                lead = result_to_lead(row, q)
                host = (lead.raw.get("website") if lead else "") or ""
                if lead and host not in hosts and len(leads) < MAX_PER_RUN:
                    hosts.add(host)
                    leads.append(lead)
        audited = slow = 0
        if kwargs.get("audit", True):
            for lead in leads[:MAX_AUDITS]:
                try:
                    if add_audit(lead):
                        slow += 1
                    audited += 1
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"shopify_stores audit {lead.company}: {exc}")
        # Stores with a concrete problem first: those are the pitchable ones
        leads.sort(key=lambda l: 0 if (l.raw or {}).get("audit_issues") else 1)
        return FetchResult(leads=leads, errors=errors, meta={"queries": queries, "audited": audited, "with_issues": slow})
