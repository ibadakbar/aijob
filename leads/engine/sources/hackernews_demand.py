"""Hacker News Algolia — public client / freelance demand posts (no login).

Uses the official HN Search API (Algolia). Extracts published emails from
post text when present; never invents contacts.
"""

from __future__ import annotations

import re
import time
from datetime import date, datetime, timezone
from typing import Any
from urllib.parse import urlencode

from job_scraper.engine.http import fetch_json
from job_scraper.engine.normalize import detect_country, detect_workplace

from ..contacts import build_contacts_from_listing
from ..dedupe import make_lead_id
from ..intent import classify_intent
from ..model import Evidence, Lead, LeadType, SearchCriteria
from ..sanitize import safe_excerpt, sanitize_text
from .base import FetchResult, LeadSourceAdapter, SourceMeta

ALGOLIA = "https://hn.algolia.com/api/v1/search_by_date"
RECENT_DAYS = 60

_STACK_RE = re.compile(
    r"(?i)\b(react(?:\.?js)?|next\.?js|typescript|javascript|node\.?js|full[-\s]?stack|"
    r"frontend|front-end|saas|mern|web\s*app|developer|engineer)\b"
)

# True client demand: hire/need + role (bare "hiring" alone matches job-seeker Ask HNs)
_DEMAND_RE = re.compile(
    r"(?i)\b("
    r"hiring\s+(?:a|an|our|the)?\s*"
    r"(?:react|next\.?js|typescript|frontend|front-end|full[-\s]?stack|node|"
    r"web|software|senior|junior|lead|staff)?\s*"
    r"(?:developer|engineer|freelancer|contractor|dev|programmer)|"
    r"(?:looking for|seeking|need(?:s|ed)?|want(?:ed)?)\s+(?:a|an|our|the)?\s*"
    r"(?:react|next\.?js|typescript|frontend|front-end|full[-\s]?stack|node|"
    r"web|software|senior|junior|lead|staff)?\s*"
    r"(?:developer|engineer|freelancer|contractor|dev|programmer)|"
    r"(?:looking for|need)\s+(?:help|someone)\s+(?:to\s+)?(?:build|develop|code)|"
    r"who wants to (?:build|help)|"
    r"(?:pay(?:ing)?|budget)\s+(?:for\s+)?(?:a\s+)?(?:developer|freelancer|contractor)|"
    r"engage(?: a)?\s+(?:freelancer|developer|contractor)|"
    r"(?:lead|senior|staff|principal)\s+(?:full[-\s]?stack|frontend|front-end|software)\s+"
    r"(?:developer|engineer)\b"
    r")"
)

# Developer supply / career advice / product launches — not clients
_SUPPLY_RE = re.compile(
    r"(?i)("
    r"seeking work|"
    r"anyone\s+(?:hiring|needs?)\b|"
    r"are there any startups|"
    r"are (?:any|there)\s+(?:startups?|companies)\s+(?:hiring|looking)|"
    r"is it okay to apply|"
    r"(?:i'?m|i am|we are)\s+(?:a\s+)?(?:looking for|seeking|available for)\s+"
    r"(?:freelance|contract|remote)\s*(?:work|gigs?|projects?)|"
    r"(?:developer|engineer|freelancer)\s+looking for\s+(?:freelance|contract|work)|"
    r"looking for (?:freelance|contract) work|"
    r"open to (?:freelance|contract) (?:work|opportunities)|"
    r"available for (?:hire|freelance)|seeking freelance work|"
    r"looking for (?:clients?|gigs?|projects?)|"
    r"(?:freelancer|developer|engineer)\s+for hire|"
    r"how do i find|"
    r"how (?:are|should|do|can|to)\s+(?:you|i|we|build|a)|"
    r"best career|peak unemployment|rate my (?:resume|cv)|"
    r"what should i (?:learn|do)|stand out|"
    r"validating a|marketplace where|"
    r"rewrite my (?:ui|app)|finding jobs|"
    r"quit my|regretting|diy hiring|"
    r"need help to choose|choose the front.?end|"
    r"can't find work|not able to find a job|should i switch|"
    r"getting spam|commenting on monthly|who's hiring posts|"
    r"approach startups that aren't|landing paid startup|"
    r"open source\?"
    r")"
)
_SHOW_HN_RE = re.compile(r"(?i)^show\s*hn\b")

_COMPANY_RE = re.compile(
    r"(?i)\b(?:(?:at|for|with)\s+)([A-Z][A-Za-z0-9&.\- ]{1,40}?)(?:\s*[-–—|,.]|\s+is\b|\s+we\b|$)"
)


def _default_queries(criteria: SearchCriteria) -> list[str]:
    # Algolia HN Search is picky with nested ORs — keep queries short/simple.
    techs = criteria.technologies[:3] or ["React", "Next.js", "TypeScript"]
    queries: list[str] = []
    for tech in techs:
        queries.append(f"Hiring {tech}")
        queries.append(f"{tech} freelance")
        queries.append(f"looking for {tech} developer")
        queries.append(f"Need {tech} developer")
    queries.extend(
        [
            "Hiring Full-Stack Developer",
            "Hiring frontend developer",
            "Hiring React Native",
            "contract React developer",
            "freelancer needed React",
        ]
    )
    # Dedupe while preserving order
    seen: set[str] = set()
    out: list[str] = []
    for q in queries:
        key = q.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(q)
    return out[:8]


class HackerNewsDemandSource(LeadSourceAdapter):
    meta = SourceMeta(
        name="hackernews",
        official_api=True,
        notes=(
            "HN Search API (Algolia). Public Ask HN / freelance / looking-for posts. "
            "Email only if literally in the post text."
        ),
    )

    def fetch(self, criteria: SearchCriteria, **kwargs: Any) -> FetchResult:
        if "hackernews" in {s.lower() for s in criteria.excluded_sources}:
            return FetchResult(meta={"skipped": "excluded_sources"})

        queries = kwargs.get("queries") or _default_queries(criteria)
        if criteria.query_text:
            queries = [criteria.query_text] + list(queries)

        leads: list[Lead] = []
        errors: list[str] = []
        seen: set[str] = set()
        today = date.today().isoformat()
        wanted = set(criteria.lead_types) or {"all"}
        if "all" in wanted or "client" in wanted:
            wanted |= {"client", "freelance", "contract"}

        run_queries = queries[:8]
        for q in run_queries:
            qs = urlencode(
                {
                    "query": q,
                    "tags": "story",
                    # Only recent posts: without this Algolia returns years-old matches
                    # that the 90-day freshness gate then drops (0 kept).
                    "numericFilters": f"created_at_i>{int(time.time()) - RECENT_DAYS * 86400}",
                    "hitsPerPage": str(min(40, max(criteria.limit * 2, 20))),
                }
            )
            url = f"{ALGOLIA}?{qs}"
            try:
                data = fetch_json(url)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"hackernews: {exc}")
                continue
            for hit in data.get("hits") or []:
                if not isinstance(hit, dict):
                    continue
                try:
                    lead = self._normalize(hit, criteria=criteria, today=today)
                except ValueError:
                    continue
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"hn parse: {exc}")
                    continue
                if lead.id in seen:
                    continue
                if lead.lead_type not in wanted and "all" not in criteria.lead_types:
                    continue
                seen.add(lead.id)
                leads.append(lead)
                if len(leads) >= criteria.limit * 2:
                    break
            if len(leads) >= criteria.limit * 2:
                break

        return FetchResult(
            leads=leads,
            errors=errors,
            meta={
                "queries": run_queries,
                "attribution": "Source: Hacker News via Algolia HN Search API.",
                "raw_count": len(leads),
            },
        )

    def _normalize(self, hit: dict, *, criteria: SearchCriteria, today: str) -> Lead:
        title = sanitize_text(hit.get("title") or "", max_len=240)
        text = sanitize_text(hit.get("story_text") or hit.get("comment_text") or "", max_len=6000)
        blob = f"{title}\n{text}".strip()
        if not title and not text:
            raise ValueError("empty hn hit")
        if _SUPPLY_RE.search(title) or _SUPPLY_RE.search(blob[:500]):
            raise ValueError("developer supply post")
        # Show HN product launches are not client demand unless they hire/need help
        if _SHOW_HN_RE.search(title) and not _DEMAND_RE.search(title):
            raise ValueError("show hn launch")
        title_demand = bool(_DEMAND_RE.search(title))
        body_demand = bool(_DEMAND_RE.search(blob))
        # Prefer demand in the title; body-only only if title already looks like a role post
        title_role = bool(
            re.search(
                r"(?i)\b(developer|engineer|freelancer|contractor|hiring|looking for)\b",
                title,
            )
        )
        if not title_demand and not (body_demand and title_role):
            raise ValueError("no demand language")
        has_stack = bool(_STACK_RE.search(blob))
        if not has_stack and "freelance" not in blob.lower() and "contract" not in blob.lower():
            if not title_demand:
                raise ValueError("no stack/freelance")

        object_id = str(hit.get("objectID") or hit.get("story_id") or "")
        url = (hit.get("url") or "").strip()
        if not url and object_id:
            url = f"https://news.ycombinator.com/item?id={object_id}"
        if not url:
            raise ValueError("no url")

        author = (hit.get("author") or "HN").strip()
        company = f"{author} (HN)" if author else "HN poster"
        junk = re.compile(
            r"(?i)^(one of|my first|looking|hiring|need|seeking|the|a|an|our|this|"
            r"lead|senior|staff|remote|full)\b"
        )
        for pat in (
            r"(?i)^([A-Z][A-Za-z0-9&.\- ]{1,40}?)\s+Hiring\b",
            r"(?i)(?:engineer|developer)\s+([A-Z][A-Za-z0-9&.\- ]{2,40}?)\s*[–—-]",
        ):
            m0 = re.search(pat, title)
            if m0:
                cand = m0.group(1).strip()[:60]
                if cand and not junk.search(cand):
                    company = cand
                    break
        else:
            m = _COMPANY_RE.search(title) or _COMPANY_RE.search(text[:400])
            if m:
                cand = m.group(1).strip()[:60]
                if cand and not junk.search(cand) and len(cand) >= 2:
                    company = cand

        lead_type: LeadType = "client"
        low = blob.lower()
        if "freelance" in low or "freelancer" in low:
            lead_type = "freelance"
        elif "contract" in low:
            lead_type = "contract"

        published = None
        created = hit.get("created_at") or hit.get("created_at_i")
        try:
            if isinstance(created, str) and len(created) >= 10:
                published = created[:10]
            elif isinstance(created, (int, float)):
                published = datetime.fromtimestamp(created, tz=timezone.utc).date().isoformat()
        except (OverflowError, OSError, ValueError):
            published = None

        expired = False
        if published:
            try:
                age = (date.today() - datetime.strptime(published, "%Y-%m-%d").date()).days
                expired = age > max(criteria.freshness_days * 3, 90)
            except ValueError:
                expired = False

        intent, intent_expl = classify_intent(
            title=title or "HN demand",
            description=blob,
            lead_type_hint=lead_type,
            source_kind="public_post",
        )
        contacts = build_contacts_from_listing(
            description=blob,
            listing_url=url,
            company=company,
            check_mx=False,
        )
        techs = sorted({m.group(0).lower() for m in _STACK_RE.finditer(blob)})
        workplace = detect_workplace("", blob, explicit="remote" if "remote" in low else None)
        country = detect_country("", blob)

        return Lead(
            id=make_lead_id(source="hackernews", company=company, title=title or url, url=url),
            name=f"{company} — {title or 'HN demand'}"[:180],
            lead_type=lead_type,
            company=company,
            title=title or "Looking for developer (HN)",
            url=url,
            source="hackernews",
            intent=intent,
            intent_explanation=intent_expl,
            evidence=[
                Evidence(
                    summary=f"Hacker News public post: {title or 'demand signal'}",
                    excerpt=safe_excerpt(blob, max_len=280),
                    source_url=url,
                    published_date=published,
                    checked_date=today,
                )
            ],
            technical_requirements=techs,
            profile_match_reasons=["hn_public_demand"],
            recommended_service="Contract/freelance React/Next.js delivery (reply via HN or published email).",
            contacts=contacts,
            location="",
            workplace=workplace,
            country=country,
            published_date=published,
            checked_date=today,
            expired=expired,
            risks=["HN post — verify still open; email only if published in text"],
            next_action="Review HN thread; contact only via published email or public reply (no auto-send).",
            raw={"objectID": object_id, "author": author, "points": hit.get("points")},
        )
