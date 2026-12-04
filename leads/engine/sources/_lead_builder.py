"""Build a Lead from a plain public post (shared by the new client sources)."""

from __future__ import annotations

from datetime import date
from typing import Any

from job_scraper.engine.normalize import detect_country, detect_workplace

from ..contacts import build_contacts_from_listing
from ..dedupe import make_lead_id
from ..intent import classify_intent
from ..model import Evidence, Lead
from ..sanitize import safe_excerpt, sanitize_text
from ._client_signal import STACK_RE, topic_hits


def build_post_lead(
    *,
    source: str,
    company: str,
    title: str,
    body: str,
    url: str,
    published: str | None = None,
    evidence_summary: str = "",
    budget: str = "",
    raw: dict[str, Any] | None = None,
    terms: list[str] | None = None,
    risks: str = "Public post - verify it is still open; contact only via a published email or public reply",
) -> Lead | None:
    title = sanitize_text(title or "", max_len=200)
    body = sanitize_text(body or "", max_len=6000)
    if not url or not (title or body):
        return None
    today = date.today().isoformat()
    blob = f"{title}\n{body}"
    low = blob.lower()
    lead_type = "contract" if "contract" in low and "freelanc" not in low else "freelance"
    intent, intent_expl = classify_intent(
        title=title, description=blob, lead_type_hint=lead_type, source_kind="public_post"
    )
    contacts = build_contacts_from_listing(
        description=blob, listing_url=url, company=company, check_mx=False
    )
    return Lead(
        id=make_lead_id(source=source, company=company, title=title or url, url=url),
        name=f"{company} - {title}"[:180],
        lead_type=lead_type,  # type: ignore[arg-type]
        company=company[:80],
        title=(title or "Looking for developer")[:200],
        url=url,
        source=source,
        intent=intent,
        intent_explanation=intent_expl,
        evidence=[
            Evidence(
                summary=evidence_summary or f"Public post on {source}",
                excerpt=safe_excerpt(blob, max_len=280),
                source_url=url,
                published_date=published,
                checked_date=today,
            )
        ],
        technical_requirements=(
            sorted(set(topic_hits(blob, terms)))
            if terms
            else sorted({m.group(0).lower() for m in STACK_RE.finditer(blob)})
        ),
        profile_match_reasons=[f"{source}_public_demand"],
        recommended_service="Offer your service (reply publicly or via a published email).",
        contacts=contacts,
        budget_or_salary=budget or None,
        location="",
        workplace=detect_workplace("", blob, explicit="remote" if "remote" in low else None),
        country=detect_country("", blob),
        published_date=published,
        checked_date=today,
        expired=False,
        risks=[risks],
        next_action="Review the post; contact only via a published email or public reply (no auto-send).",
        raw=raw or {},
    )
