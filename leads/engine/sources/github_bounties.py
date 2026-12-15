"""Paid GitHub issues (Algora bounties) in the profile's languages.

Algora (algora.io) puts a "💎 Bounty" label and an amount label ("$150") on GitHub
issues it funds. GitHub's public search API finds them (no token: 10 searches/min).
Kept: open, created in the last BOUNTY_DAYS days, amount ≥ MIN_USD, not from
bounty-aggregator repos (they repost many low-quality tasks).

Small paid work, open to anyone worldwide; a good first contact with a company.
"""

from __future__ import annotations

import json
import re
import time
import urllib.request
from datetime import date, timedelta
from typing import Any
from urllib.parse import urlencode

from ._lead_builder import build_post_lead
from .base import FetchResult, LeadSourceAdapter, SourceMeta

API = "https://api.github.com/search/issues"
LANGUAGES = ("TypeScript", "JavaScript")
BOUNTY_DAYS = 60
MIN_USD = 100
_AMOUNT = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)\s*(k)?\b", re.I)
_AGGREGATOR = re.compile(r"(?i)bount(?:y|ies)|hunters?|plaza|gigs?|earn")


def _get(url: str) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "job-agent"})
    with urllib.request.urlopen(req, timeout=25) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def bounty_usd(labels: list[str], title: str) -> float:
    """Largest $ amount on the labels or in the title ("$150", "$1.5k")."""
    best = 0.0
    for text in list(labels) + [title]:
        for m in _AMOUNT.finditer(text or ""):
            v = float(m.group(1).replace(",", "")) * (1000 if m.group(2) else 1)
            best = max(best, v)
    return best


def issue_to_lead(item: dict[str, Any], language: str = ""):
    repo = str(item.get("repository_url") or "").split("/repos/")[-1]
    owner = repo.split("/")[0] if repo else ""
    if not repo or _AGGREGATOR.search(repo):
        return None
    labels = [str(lb.get("name") or "") for lb in item.get("labels") or []]
    title = str(item.get("title") or "").strip()
    usd = bounty_usd(labels, title)
    if usd < MIN_USD:
        return None
    url = str(item.get("html_url") or "")
    lead = build_post_lead(
        source="github_bounties",
        company=owner,
        title=f"${usd:,.0f} bounty — {title}"[:200],
        body=(str(item.get("body") or "")[:3000] + f"\n\nRepository: https://github.com/{repo} ({language})"),
        url=url,
        published=str(item.get("created_at") or "")[:10] or None,
        evidence_summary=f"Open paid GitHub issue (Algora bounty ${usd:,.0f}) in a {language or 'JS/TS'} repo",
        budget=f"${usd:,.0f}",
        raw={"website": f"https://github.com/{owner}", "repo": repo, "usd": usd, "via": "algora_bounty"},
        risks="Bounty: paid only if your PR is merged; check nobody else is already assigned (read the comments)",
    )
    if lead is not None:
        lead.lead_type = "freelance"  # type: ignore[assignment]
        lead.next_action = "Read the issue + comments, comment '/attempt' on Algora if free, open a small clean PR."
    return lead


class GitHubBountiesSource(LeadSourceAdapter):
    meta = SourceMeta(
        name="github_bounties",
        official_api=True,
        notes="GitHub search API: open Algora '💎 Bounty' issues in TypeScript/JavaScript repos, last 60 days, ≥ $100.",
    )

    def fetch(self, criteria: Any, **kwargs: Any) -> FetchResult:
        leads, errors, seen = [], [], set()
        since = (date.today() - timedelta(days=BOUNTY_DAYS)).isoformat()
        for i, lang in enumerate(kwargs.get("languages") or LANGUAGES):
            if i:
                time.sleep(7)  # unauthenticated search: 10 requests / minute
            q = f'label:"💎 Bounty" is:open is:issue language:{lang} created:>={since}'
            try:
                data = _get(f"{API}?{urlencode({'q': q, 'sort': 'created', 'order': 'desc', 'per_page': 50})}")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"github_bounties {lang}: {exc}")
                continue
            for item in data.get("items") or []:
                lead = issue_to_lead(item, lang)
                if lead and lead.id not in seen:
                    seen.add(lead.id)
                    leads.append(lead)
        return FetchResult(leads=leads, errors=errors, meta={"since": since, "count": len(leads)})
