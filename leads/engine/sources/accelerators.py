"""Accelerator portfolio startups — freshly funded teams that usually need builders.

Antler publishes its whole portfolio as plain HTML (company, website, country, sectors,
last round, year). Startups from this year and last, in a target market, outside
hardware / biotech, become *client* leads with their website; the contact chain then
looks for a published founder email on that site.

(Y Combinator is already covered by yc_companies. Techstars, 500 Global and Plug and
Play render their portfolios with JavaScript only, so they are not read.)
"""

from __future__ import annotations

import html as _html
import re
from datetime import date
from typing import Any

from ._lead_builder import build_post_lead
from .base import FetchResult, LeadSourceAdapter, SourceMeta

ANTLER_URL = "https://www.antler.co/portfolio"
MAX_PER_RUN = 30
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"
# Physical-product sectors rarely need a React / Next.js contractor
_NOT_SOFTWARE = re.compile(r"(?i)biotech|life sciences|hardware|robotics|energy|materials|semiconductor|space|mining|agri")
_ARTICLE = re.compile(r'<article class="company_wrap"(.*?)</article>', re.S)


def _attr(block: str, name: str) -> str:
    m = re.search(rf'{name}="([^"]*)"', block)
    return _html.unescape(m.group(1)).strip() if m else ""


def parse_antler(page: str) -> list[dict[str, str]]:
    out = []
    for m in _ARTICLE.finditer(page):
        block = m.group(1)
        name = _attr(block, "data-ph-capture-attribute-company")
        site = re.search(r'class="company_visual"\s+href="(https?://[^"]+)"', block)
        text = re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " | ", re.sub(r"<img[^>]*>", "", block))))
        parts = [p.strip() for p in text.split("|") if p.strip() and not p.strip().startswith(("data-", "class="))]
        tagline = ""
        if name in parts:
            after = parts[parts.index(name) + 1 :]
            tagline = after[0] if after else ""
        out.append(
            {
                "name": name,
                "website": site.group(1) if site else "",
                "country": _attr(block, "data-filter-country"),
                "sectors": _attr(block, "data-filter-sectors"),
                "round": _attr(block, "data-filter-lastround"),
                "fundraising": _attr(block, "data-filter-fundraisingstatus"),
                "year": _attr(block, "data-filter-year"),
                "tagline": tagline[:200],
            }
        )
    return out


def keep(item: dict[str, str], *, today: date | None = None) -> bool:
    from job_scraper.engine.markets import find_target_country

    today = today or date.today()
    try:
        year = int(item.get("year") or 0)
    except ValueError:
        return False
    if year < today.year - 1 or not item.get("name") or not item.get("website"):
        return False
    if _NOT_SOFTWARE.search(item.get("sectors") or ""):
        return False
    country = item.get("country") or ""
    if re.search(r"(?i)\bindia\b", country):
        return False
    # Antler fund names like "Nordics" / "Southeast Asia" still count when they name a target
    return bool(find_target_country(country) or re.search(r"(?i)nordic|europe|gulf|mena|middle east", country))


def item_to_lead(item: dict[str, str]):
    lead = build_post_lead(
        source="accelerator_antler",
        company=item["name"],
        title=f"Antler-backed startup ({item.get('round') or 'early stage'}, {item.get('year')}) — {item.get('tagline') or item['name']}"[:200],
        body=(
            f"{item['name']}: {item.get('tagline')}\nCountry: {item.get('country')}\nSectors: {item.get('sectors')}\n"
            f"Last round: {item.get('round') or '?'} ({item.get('year')})"
            + (f"\nFundraising status: {item['fundraising']}" if item.get("fundraising") else "")
            + f"\nWebsite: {item['website']}\nPortfolio: {ANTLER_URL}"
        ),
        url=item["website"],
        published=None,
        evidence_summary="Antler portfolio: a newly funded startup — early teams often contract their first product builds",
        raw={"website": item["website"], "via": "antler", "country": item.get("country"), "round": item.get("round")},
        risks="Portfolio listing, not a job post: pitch one small, specific piece of work; they may not be hiring",
    )
    if lead is not None:
        lead.lead_type = "client"  # type: ignore[assignment]
        lead.next_action = "Look at their product, note 1–2 concrete improvements, then email the founder (published address only)."
    return lead


class AcceleratorsSource(LeadSourceAdapter):
    meta = SourceMeta(
        name="accelerators",
        official_api=False,
        notes="Antler public portfolio page: this/last year's software startups in target markets.",
    )

    def fetch(self, criteria: Any, **kwargs: Any) -> FetchResult:
        import requests

        try:
            r = requests.get(ANTLER_URL, headers={"User-Agent": _UA}, timeout=45)
            r.raise_for_status()
            items = parse_antler(r.text)
        except Exception as exc:  # noqa: BLE001
            return FetchResult(errors=[f"accelerators antler: {exc}"])
        kept = [i for i in items if keep(i)]
        # Newest first, then the ones raising right now
        kept.sort(key=lambda i: (i.get("year") or "", i.get("fundraising") == "Actively Fundraising"), reverse=True)
        # Rotate daily so every eligible startup comes round within a few days
        start = (date.today().toordinal() * MAX_PER_RUN) % len(kept) if kept else 0
        batch = (kept[start:] + kept[:start])[:MAX_PER_RUN]
        leads = [lead for lead in (item_to_lead(i) for i in batch) if lead]
        return FetchResult(leads=leads, meta={"listed": len(items), "eligible": len(kept)})
