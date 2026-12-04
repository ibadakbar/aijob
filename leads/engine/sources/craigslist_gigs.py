"""Craigslist computer-gigs RSS (OPT-IN, off by default).

Craigslist's terms restrict automated access, so this only runs when you switch it on
in agent/config/default.yaml (engines.clients.sources.craigslist: true). One request
per city, spaced out. Poster emails are anonymized relays, so no email is stored.
"""

from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from html import unescape
from typing import Any
from urllib.parse import quote_plus

from ..model import SearchCriteria
from ._client_signal import criteria_roles, criteria_terms, fetch_text, is_client_post
from ._lead_builder import build_post_lead
from .base import FetchResult, LeadSourceAdapter, SourceMeta

CITIES = ("newyork", "losangeles", "sfbay", "chicago", "seattle", "austin", "toronto", "sydney")
_NS = {"rss": "http://purl.org/rss/1.0/", "dc": "http://purl.org/dc/elements/1.1/"}


def parse_rss(xml_text: str) -> list[dict[str, str]]:
    """Return [{title, link, description, date}] from Craigslist RSS (RDF or RSS 2.0)."""
    out: list[dict[str, str]] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return out
    for item in list(root.iter("{http://purl.org/rss/1.0/}item")) + list(root.iter("item")):
        def g(tag: str) -> str:
            for ns in ("{http://purl.org/rss/1.0/}", ""):
                el = item.find(f"{ns}{tag}")
                if el is not None and el.text:
                    return el.text.strip()
            return ""
        d = item.find("{http://purl.org/dc/elements/1.1/}date")
        out.append(
            {
                "title": unescape(g("title")),
                "link": g("link"),
                "description": re.sub(r"(?s)<[^>]+>", " ", unescape(g("description"))),
                "date": (d.text or "")[:10] if d is not None and d.text else "",
            }
        )
    return out


class CraigslistGigsSource(LeadSourceAdapter):
    meta = SourceMeta(
        name="craigslist_gigs",
        official_api=False,
        notes="Craigslist computer gigs RSS. Opt-in only; their terms restrict automation.",
    )

    def fetch(self, criteria: SearchCriteria, **kwargs: Any) -> FetchResult:
        leads, errors, seen = [], [], set()
        terms = criteria_terms(criteria)
        roles = criteria_roles(criteria, max_roles=4)
        search = " OR ".join(roles) if roles else "react OR next.js OR typescript OR web"
        # computer gigs for tech profiles, every gig category otherwise
        cat = "cpg" if not terms or any(w in " ".join(terms) for w in ("develop", "engineer", "web", "software", "it ")) else "ggg"
        for i, city in enumerate(kwargs.get("cities") or CITIES):
            if i:
                time.sleep(3.0)
            host = "london.craigslist.co.uk" if city == "london" else f"{city}.craigslist.org"
            url = f"https://{host}/search/{cat}?query={quote_plus(search)}&format=rss"
            try:
                items = parse_rss(fetch_text(url))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"craigslist {city}: {exc}")
                continue
            for it in items:
                text = f"{it['title']}\n{it['description']}"
                if not it["link"] or not is_client_post(text, terms=terms):
                    continue
                lead = build_post_lead(
                    source="craigslist_gigs",
                    company=f"Craigslist {city} poster",
                    title=it["title"],
                    body=it["description"],
                    url=it["link"],
                    published=it["date"] or None,
                    evidence_summary=f"Craigslist {city} gig",
                    terms=terms,
                    risks="Craigslist gig - beware scams; reply only via the Craigslist relay; never pay upfront",
                )
                if lead and lead.id not in seen:
                    seen.add(lead.id)
                    leads.append(lead)
        return FetchResult(leads=leads, errors=errors, meta={"raw_count": len(leads)})
