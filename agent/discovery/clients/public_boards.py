"""Public client/freelance demand boards (no Upwork/Fiverr login).

Sources:
  - Hacker News (Algolia) — looking-for / freelance posts
  - RemoteOK — worldwide remote contract/freelance
  - Remotive — remote jobs API (contract/freelance filtered)

Emails/phones only when literally published. Then contact-chain can enrich
company websites.
"""

from __future__ import annotations

import logging
import re
from datetime import date
from typing import Any

from agent.activity_log import note, scrape_done, scrape_start
from agent.models.opportunity import OpportunityRecord, make_opportunity_id, now_discovered
from agent.quality.contact_ladder import apply_contact_ladder_to_record
from agent.scoring.scores import score_client

log = logging.getLogger("opportunity_agent")


def _lead_to_client_record(lead: Any) -> OpportunityRecord | None:
    company = str(getattr(lead, "company", "") or "").strip()
    title = str(getattr(lead, "title", "") or "").strip()
    url = str(getattr(lead, "url", "") or "").strip()
    if not company or not title or not url:
        return None
    lead_type = str(getattr(lead, "lead_type", "") or "client").lower()
    otype = "client"
    if lead_type in ("freelance", "contract"):
        otype = "contract" if lead_type == "contract" else "client"
    contacts = list(getattr(lead, "contacts", None) or [])
    contact_dicts = []
    for ch in contacts:
        if hasattr(ch, "to_dict"):
            contact_dicts.append(ch.to_dict())
        elif isinstance(ch, dict):
            contact_dicts.append(ch)
        else:
            contact_dicts.append(
                {
                    "channel_type": getattr(ch, "channel_type", ""),
                    "value": getattr(ch, "value", ""),
                    "name": getattr(ch, "name", ""),
                    "title": getattr(ch, "title", ""),
                    "notes": getattr(ch, "notes", ""),
                    "verification_status": getattr(ch, "verification_status", ""),
                }
            )
    evidence_bits = []
    for ev in getattr(lead, "evidence", None) or []:
        summary = getattr(ev, "summary", "") or ""
        if summary:
            evidence_bits.append(summary)
    desc = ""
    if evidence_bits:
        desc = evidence_bits[0]
    raw = getattr(lead, "raw", None) or {}
    website = ""
    if isinstance(raw, dict):
        website = str(raw.get("website") or raw.get("company_website") or "")

    rec = OpportunityRecord(
        id=make_opportunity_id(otype, company, title, url),
        opportunity_type=otype,
        company=company,
        role_or_title=title,
        description=str(getattr(lead, "intent_explanation", "") or desc)[:2000],
        required_skills=", ".join(getattr(lead, "technical_requirements", None) or [])[:400],
        country=str(getattr(lead, "country", "") or ""),
        location=str(getattr(lead, "location", "") or ""),
        remote_type=str(getattr(lead, "workplace", "") or "remote"),
        salary_or_budget=str(getattr(lead, "budget_or_salary", "") or ""),
        posted_date=str(getattr(lead, "published_date", "") or "")[:10],
        discovered_date=now_discovered(),
        last_verified=date.today().isoformat(),
        source_name=str(getattr(lead, "source", "") or "public_boards"),
        source_url=url,
        company_website=website,
        intent_classification=str(getattr(lead, "intent", "") or "STRONG_SIGNAL"),
        evidence=(" | ".join(evidence_bits))[:800],
        status="new",
        next_action="client_outreach_review",
    )
    apply_contact_ladder_to_record(rec, contacts=contact_dicts)
    return score_client(rec)


def _source_toggles() -> dict[str, bool]:
    """engines.clients.sources.* from agent/config/default.yaml (all free; craigslist is opt-in)."""
    try:
        from pathlib import Path

        import yaml

        cfg = Path(__file__).resolve().parents[3] / "agent" / "config" / "default.yaml"
        data = yaml.safe_load(cfg.read_text(encoding="utf-8")) or {}
        src = ((data.get("engines") or {}).get("clients") or {}).get("sources") or {}
        return {str(k): bool(v) for k, v in src.items()}
    except Exception:  # noqa: BLE001
        return {}


def profile_criteria(*, limit: int = 40, profile: Any | None = None) -> Any:
    """Search criteria built from the active user's profile (any profession)."""
    from leads.engine.model import SearchCriteria

    roles: list[str] = []
    skills: list[str] = []
    industries: list[str] = []
    looking = ""
    try:
        if profile is None:
            from agent.profile.loader import get_active_profile

            profile = get_active_profile(refresh=True)
        roles = [str(t) for t in (profile.target_titles or [])[:6] if str(t).strip()]
        skills = [str(s) for s in list(profile.skills or [])[:10] + list(profile.keywords or [])[:4] if str(s).strip()]
        if getattr(profile, "industry", ""):
            industries = [str(profile.industry)]
        looking = str(profile.looking_for or "").strip()
    except Exception:  # noqa: BLE001
        pass
    if not roles and looking:
        roles = [x.strip() for x in re.split(r"\s+OR\s+|[,;|/]", looking) if x.strip()][:6]
    return SearchCriteria(
        lead_types=["client", "freelance", "contract"],
        technologies=skills or roles or ["remote"],
        industries=industries,
        roles=roles,
        limit=max(limit, 12),
        freshness_days=45,
        query_text=looking[:160],
        discovery_modes=["radar"],
    )


def fetch_public_client_leads(*, limit: int = 40) -> list[OpportunityRecord]:
    """Pull HN + RemoteOK (+ Remotive contract/freelance) into OpportunityRecords.

    Fair-shares across sources so one board cannot starve the others.
    Upwork/Fiverr stay stubs (login walls) — not fetched here.
    """
    from leads.engine.model import SearchCriteria
    from leads.engine.sources.hackernews_demand import HackerNewsDemandSource
    from leads.engine.sources.hackernews_freelancer import HackerNewsFreelancerSource
    from leads.engine.sources.reddit_forhire import RedditForHireSource
    from leads.engine.sources.remoteok_leads import RemoteOKLeadsSource
    from leads.engine.sources.remotive import RemotiveSource

    criteria = profile_criteria(limit=limit)
    out: list[OpportunityRecord] = []
    seen: set[str] = set()
    toggles = _source_toggles()
    adapters: list[tuple[str, Any]] = [
        # Real "I need a freelancer" posts first so they are never starved by job boards
        ("hackernews_freelancer", HackerNewsFreelancerSource()),
    ]
    if toggles.get("reddit", True):
        adapters.append(("reddit_forhire", RedditForHireSource()))
    if toggles.get("freelancer_com", True):
        from leads.engine.sources.freelancer_com import FreelancerComSource

        adapters.append(("freelancer_com", FreelancerComSource()))
    if toggles.get("web_posts", True):
        # X, LinkedIn posts, Indie Hackers, Product Hunt, Facebook groups, Contra, PeoplePerHour, Guru
        from leads.engine.sources.web_posts import WebPostsSource

        adapters.append(("web_posts", WebPostsSource()))
    if toggles.get("craigslist", False):  # opt-in: Craigslist restricts automated access
        from leads.engine.sources.craigslist_gigs import CraigslistGigsSource

        adapters.append(("craigslist_gigs", CraigslistGigsSource()))
    adapters += [
        ("hackernews", HackerNewsDemandSource()),
        ("remoteok", RemoteOKLeadsSource()),
        ("remotive", RemotiveSource()),
    ]
    # Per-source soft cap; leftover slots filled in a second pass
    per_cap = max(4, (limit + len(adapters) - 1) // len(adapters))
    leftovers: list[tuple[str, Any]] = []

    def _accept(name: str, lead: Any) -> OpportunityRecord | None:
        lt = str(getattr(lead, "lead_type", "") or "").lower()
        # Remotive: contract/freelance only. RemoteOK: allow FT too (few CF tags in feed;
        # hiring companies are still valid outreach / apply leads).
        if name == "remotive" and lt not in ("freelance", "contract", "client"):
            return None
        if name == "remoteok" and lt not in ("freelance", "contract", "client", "full_time"):
            return None
        rec = _lead_to_client_record(lead)
        if not rec:
            return None
        key = (rec.source_url or "").rstrip("/").casefold()
        if not key or key in seen:
            return None
        seen.add(key)
        return rec

    for name, adapter in adapters:
        scrape_start(f"public_boards:{name}", note=f"limit={limit} per_cap={per_cap}")
        try:
            result = adapter.fetch(criteria)
        except Exception as exc:  # noqa: BLE001
            log.warning("public_boards %s failed: %s", name, exc)
            scrape_done(f"public_boards:{name}", error=str(exc))
            continue
        scrape_done(
            f"public_boards:{name}",
            hits=len(result.leads or []),
            samples=result.leads or [],
        )
        taken = 0
        for lead in result.leads or []:
            if taken >= per_cap:
                leftovers.append((name, lead))
                continue
            rec = _accept(name, lead)
            if not rec:
                continue
            out.append(rec)
            taken += 1
            if len(out) >= limit:
                return out

    for name, lead in leftovers:
        if len(out) >= limit:
            break
        rec = _accept(name, lead)
        if rec:
            out.append(rec)
    note(f"public_boards merged → {len(out)} client/contract rows")
    return out
