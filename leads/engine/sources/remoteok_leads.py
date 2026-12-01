"""RemoteOK public JSON — remote contract / freelance / full-time leads."""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from typing import Any

from job_scraper.engine.http import fetch_json
from job_scraper.engine.normalize import detect_country, detect_workplace, strip_html

from ..contacts import build_contacts_from_listing
from ..dedupe import make_lead_id
from ..intent import classify_intent
from ..model import Evidence, Lead, LeadType, SearchCriteria
from ..sanitize import safe_excerpt, sanitize_text
from .base import FetchResult, LeadSourceAdapter, SourceMeta

URL = "https://remoteok.com/api"

# Prefer Ibad's stack; fall back to software/dev only if no narrow tag exists
_CORE_STACK = (
    "react",
    "typescript",
    "nextjs",
    "next.js",
    "javascript",
    "frontend",
    "front-end",
    "node",
    "nodejs",
    "full-stack",
    "fullstack",
    "vue",
    "angular",
)
_BROAD_STACK = ("software", "engineer", "developer", "web", "backend", "api")
_STACK = _CORE_STACK + _BROAD_STACK
_EXCLUDE_TITLE = re.compile(
    r"(?i)("
    r"account\s+(?:executive|manager|manag)|"
    r"\bsales\b|\brecruiter\b|customer success|\brevenue\b|"
    r"marketing manager|ops(?:erations)? analyst|\bsdr\b|\bbdr\b|"
    r"business development|\bseo\b|developer advocate|"
    r"partner solution|channel manager|executive assistant|"
    r"director of software|engineering manager|people manager|"
    r"knowledge engineer|talent operations|"
    r"offensive security|security incident|security engineer|"
    r"threat research|product manager"
    r")"
)


def _lead_type_from_tags(tags: list[str], title: str) -> LeadType:
    blob = " ".join(tags).lower() + " " + title.lower()
    if "freelance" in blob:
        return "freelance"
    if "contract" in blob:
        return "contract"
    return "full_time"


class RemoteOKLeadsSource(LeadSourceAdapter):
    meta = SourceMeta(
        name="remoteok",
        official_api=True,
        notes="RemoteOK public JSON API. Attribute/link back to remoteok.com. Worldwide remote.",
    )

    def fetch(self, criteria: SearchCriteria, **kwargs: Any) -> FetchResult:
        if "remoteok" in {s.lower() for s in criteria.excluded_sources}:
            return FetchResult(meta={"skipped": "excluded_sources"})
        try:
            data = fetch_json(URL)
        except Exception as exc:  # noqa: BLE001
            return FetchResult(errors=[f"remoteok: {exc}"])
        if not isinstance(data, list):
            return FetchResult(errors=["remoteok: unexpected payload"])

        wanted = set(criteria.lead_types) or {"all"}
        if "all" in wanted or "client" in wanted:
            wanted |= {"freelance", "contract", "full_time", "client"}

        leads: list[Lead] = []
        errors: list[str] = []
        today = date.today().isoformat()

        for row in data:
            if not isinstance(row, dict) or "id" not in row:
                continue
            try:
                lead = self._normalize(row, criteria=criteria, today=today)
            except ValueError:
                continue
            except Exception as exc:  # noqa: BLE001
                errors.append(f"remoteok parse: {exc}")
                continue
            if lead.lead_type not in wanted and "all" not in criteria.lead_types:
                continue
            leads.append(lead)
            if len(leads) >= criteria.limit * 2:
                break

        return FetchResult(
            leads=leads,
            errors=errors,
            meta={
                "url": URL,
                "attribution": "Source: RemoteOK (https://remoteok.com). Link back to listing URLs.",
                "raw_count": len(leads),
            },
        )

    def _normalize(self, row: dict, *, criteria: SearchCriteria, today: str) -> Lead:
        title = (row.get("position") or row.get("title") or "").strip()
        company = (row.get("company") or "").strip() or "RemoteOK"
        url = (row.get("url") or row.get("apply_url") or "").strip()
        if url.startswith("/"):
            url = "https://remoteok.com" + url
        if not title or not url:
            raise ValueError("missing title/url")
        if _EXCLUDE_TITLE.search(title):
            raise ValueError("non-dev role")

        tags = [str(t).lower() for t in (row.get("tags") or [])]
        tag_blob = " ".join(tags)
        title_l = title.lower()
        desc_preview = strip_html(str(row.get("description") or ""))[:800].lower()
        hay = f"{title_l} {tag_blob} {desc_preview}"
        has_core = any(k in hay for k in _CORE_STACK)
        has_broad = any(k in hay for k in _BROAD_STACK)
        if not has_core and not has_broad:
            raise ValueError("stack filter")
        # Prefer core stack; allow broad only when title looks like IC eng/dev
        if not has_core:
            if not re.search(r"(?i)\b(software|full[-\s]?stack|backend|frontend)\b", title_l):
                if not re.search(r"(?i)\b(developer|engineer)\b", title_l):
                    raise ValueError("broad stack without eng title")

        desc = sanitize_text(strip_html(row.get("description") or ""), max_len=5000)
        desc = (desc + "\n\nWorldwide remote / work from anywhere (RemoteOK).").strip()
        lead_type = _lead_type_from_tags(tags, title)
        # Client hunter: treat contract/freelance as client-adjacent demand
        if "client" in criteria.lead_types and lead_type in ("freelance", "contract"):
            pass

        published = None
        epoch = row.get("epoch") or row.get("date")
        try:
            if isinstance(epoch, (int, float)):
                published = datetime.fromtimestamp(epoch, tz=timezone.utc).date().isoformat()
            elif isinstance(epoch, str) and len(epoch) >= 10:
                published = epoch[:10]
        except (OverflowError, OSError, ValueError):
            published = None

        expired = False
        if published:
            try:
                age = (date.today() - datetime.strptime(published, "%Y-%m-%d").date()).days
                expired = age > max(criteria.freshness_days * 3, 90)
            except ValueError:
                expired = False

        loc = (row.get("location") or "Worldwide Remote").strip()
        intent, intent_expl = classify_intent(
            title=title,
            description=desc,
            lead_type_hint=lead_type,
            source_kind="job_listing",
        )
        contacts = build_contacts_from_listing(
            description=desc,
            listing_url=url,
            company=company,
            check_mx=False,
        )
        salary = None
        if row.get("salary_min") or row.get("salary_max"):
            salary = f"{row.get('salary_min') or ''}-{row.get('salary_max') or ''} USD"

        return Lead(
            id=make_lead_id(source="remoteok", company=company, title=title, url=url),
            name=f"{company} — {title}",
            lead_type=lead_type,
            company=company,
            title=title,
            url=url,
            source="remoteok",
            intent=intent,
            intent_explanation=intent_expl,
            evidence=[
                Evidence(
                    summary=f"RemoteOK {lead_type} listing: {title}",
                    excerpt=safe_excerpt(desc, max_len=280),
                    source_url=url,
                    published_date=published,
                    checked_date=today,
                )
            ],
            technical_requirements=tags[:12],
            profile_match_reasons=["remoteok_public"],
            recommended_service="Remote React/Next.js product delivery (apply via RemoteOK URL).",
            contacts=contacts,
            budget_or_salary=salary,
            location=loc,
            workplace=detect_workplace(loc, desc, explicit="remote"),
            country=detect_country(loc, desc),
            published_date=published,
            checked_date=today,
            expired=expired,
            risks=["Confirm listing still open on RemoteOK"],
            next_action="Review RemoteOK listing; apply manually (no auto-send).",
            raw={"remoteok_id": row.get("id"), "tags": tags},
        )
