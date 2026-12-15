"""Shopify Community forum — store owners and agencies hiring Shopify developers.

community.shopify.com runs Discourse, which serves public JSON:
- the "Job Listings" category (id 334), latest topics
- a few searches across the forum ("hire a developer", "need a shopify developer", …)

Only posts that read like someone *buying* help are kept; developers advertising
themselves ("Available for…", "[Offer]") are dropped. No login.
"""

from __future__ import annotations

import json
import re
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote

from ._client_signal import SUPPLY_RE
from ._lead_builder import build_post_lead
from .base import FetchResult, LeadSourceAdapter, SourceMeta

BASE = "https://community.shopify.com"
JOB_CATEGORY = "c/job-listings/334/l/latest.json"
SEARCHES = (
    '"hire a developer"',
    '"need a developer"',
    '"looking for a developer"',
    '"shopify developer" hiring',
    '"looking for a shopify expert"',
    '"paid" developer help',
)
MAX_AGE_DAYS = 45
MAX_TOPIC_READS = 25
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"

_OFFER = re.compile(
    r"(?i)^\s*\[(?:offer|for\s*hire|available)\]|\bavailable\s+for\b|\bi\s+(?:am|'m)\s+(?:a|an)\s+"
    r"(?:shopify\s+)?(?:expert|developer|partner)|\bour\s+(?:team|agency)\s+(?:offers|provides|can)|"
    r"\b(?:team|services?)\s+available\b|\bfree\s+(?:audit|review)\b|\bcollaborat",
)
# Strong hiring words only: "need a …" alone also matches questions and sales pitches
_BUYER = re.compile(
    r"(?i)\[\s*hiring\s*\]|\bhiring\b|\bwe(?:'re|\s+are)\s+looking\s+for\b|"
    r"\b(?:looking|searching)\s+for\s+(?:a|an)\s+(?:[\w-]+\s+){0,3}(?:developer|expert|dev|freelancer|engineer|coder|programmer)\b|"
    r"\b(?:need|seeking)\s+(?:a|an)\s+(?:[\w-]+\s+){0,3}(?:developer|expert|dev|freelancer|engineer|coder|programmer)\b|"
    r"\bwill\s+pay\b|\bpaid\s+(?:job|project|work|gig)\b"
)
_PITCH = re.compile(r"(?i)\byour\s+(?:shopify\s+)?store\b|\bwhat\s+should\s+i\b|\bhow\s+(?:do|can)\s+i\b")
_DEV_WORK = re.compile(
    r"(?i)\b(develop\w*|dev|coder|programmer|engineer|liquid|theme|app|custom\s+(?:section|feature|code)|"
    r"headless|hydrogen|integration|api|script|checkout|migrat\w*|expert)\b"
)


def _get_json(path: str) -> dict[str, Any]:
    req = urllib.request.Request(f"{BASE}/{path.lstrip('/')}", headers={"User-Agent": _UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=25) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _strip(html_text: str) -> str:
    t = re.sub(r"<[^>]+>", " ", html_text or "")
    return re.sub(r"\s+", " ", t).strip()


def _fresh(iso: str, days: int = MAX_AGE_DAYS) -> bool:
    try:
        dt = datetime.fromisoformat((iso or "").replace("Z", "+00:00"))
    except ValueError:
        return False
    return dt >= datetime.now(timezone.utc) - timedelta(days=days)


def is_buyer_post(title: str, body: str) -> bool:
    """Someone paying for Shopify dev work — not a developer/agency advertising."""
    head = f"{title}\n{body[:500]}"
    if _OFFER.search(head) or SUPPLY_RE.search(head):
        return False
    if _PITCH.search(title) and not re.search(r"(?i)hiring", title):
        return False
    blob = f"{title}\n{body}"
    if not _BUYER.search(blob):
        return False
    return bool(_DEV_WORK.search(blob))


def topic_to_lead(topic: dict[str, Any], body: str, author: str = ""):
    title = str(topic.get("title") or topic.get("fancy_title") or "").strip()
    if not title or not is_buyer_post(title, body):
        return None
    slug = topic.get("slug") or "t"
    url = f"{BASE}/t/{slug}/{topic.get('id')}"
    company = author or "Shopify merchant"
    m = re.search(r"\|\s*([A-Z][\w&.' -]{1,40})\s*$", title)  # "[HIRING] … | Brand"
    if m:
        company = m.group(1).strip()
    lead = build_post_lead(
        source="shopify_community",
        company=f"{company} (Shopify Community)" if company == author else company,
        title=title,
        body=body[:4000],
        url=url,
        published=str(topic.get("created_at") or "")[:10] or None,
        evidence_summary="Shopify Community forum post asking for paid Shopify development help",
        raw={"via": "shopify_community", "author": author, "category_id": topic.get("category_id")},
        risks="Forum post: reply publicly or message via the forum; check it is still open and not a spam job",
    )
    if lead is not None:
        lead.next_action = "Reply on the thread (or forum DM) with a short plan + one relevant Shopify example."
    return lead


class ShopifyCommunitySource(LeadSourceAdapter):
    meta = SourceMeta(
        name="shopify_community",
        official_api=False,
        notes="Public Discourse JSON of community.shopify.com: Job Listings category + 'need a developer' searches.",
    )

    def fetch(self, criteria: Any, **kwargs: Any) -> FetchResult:
        leads, errors = [], []
        topics: dict[int, dict[str, Any]] = {}
        try:
            for t in (_get_json(JOB_CATEGORY).get("topic_list") or {}).get("topics") or []:
                if not t.get("pinned") and _fresh(str(t.get("created_at") or "")):
                    topics[int(t["id"])] = t
        except Exception as exc:  # noqa: BLE001
            errors.append(f"shopify_community job-listings: {exc}")
        after = (date.today() - timedelta(days=MAX_AGE_DAYS)).isoformat()
        for q in kwargs.get("searches") or SEARCHES:
            time.sleep(1.0)
            try:
                data = _get_json(f"search.json?q={quote(f'{q} after:{after} order:latest')}")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"shopify_community search {q!r}: {exc}")
                continue
            for t in data.get("topics") or []:
                if _fresh(str(t.get("created_at") or "")):
                    topics.setdefault(int(t["id"]), t)
        reads = 0
        for tid, t in sorted(topics.items(), key=lambda kv: str(kv[1].get("created_at") or ""), reverse=True):
            if reads >= MAX_TOPIC_READS:
                break
            reads += 1
            time.sleep(0.8)
            try:
                d = _get_json(f"t/{tid}.json")
                first = ((d.get("post_stream") or {}).get("posts") or [{}])[0]
                lead = topic_to_lead(t, _strip(first.get("cooked") or ""), str(first.get("username") or ""))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"shopify_community topic {tid}: {exc}")
                continue
            if lead:
                leads.append(lead)
        return FetchResult(leads=leads, errors=errors, meta={"topics_checked": reads, "candidates": len(topics)})
