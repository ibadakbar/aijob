"""Reddit r/forhire, r/hiring, r/slavelabour public posts tagged [Hiring].

Public JSON only (no login, no scraping behind auth). Reddit may rate-limit or block
anonymous clients; failure is reported as an error and never stops the agent.
Email only if literally written in the post.
"""

from __future__ import annotations

import re
import time
from datetime import date, datetime, timezone
from typing import Any

from job_scraper.engine.http import fetch_json
from job_scraper.engine.normalize import detect_country, detect_workplace

from ..contacts import build_contacts_from_listing
from ..dedupe import make_lead_id
from ..intent import classify_intent
from ..model import Evidence, Lead, SearchCriteria
from ..sanitize import safe_excerpt, sanitize_text
from ._client_signal import criteria_roles, criteria_terms, is_client_post, matches_topic, topic_hits
from .base import FetchResult, LeadSourceAdapter, SourceMeta

# Tagged hiring boards (every profession posts here), then field-specific communities.
TAGGED_SUBS = ("forhire", "hiring", "jobbit", "slavelabour", "freelance_forhire")
GENERAL_SUBS = (
    "startups", "SaaS", "Entrepreneur", "smallbusiness", "webdev", "reactjs", "nextjs",
    "SideProject", "microsaas", "shopify", "ecommerce", "nocode",
)
SUBREDDITS = TAGGED_SUBS + GENERAL_SUBS
# Extra communities picked from the user's profile words (any profession)
FIELD_SUBS: dict[str, tuple[str, ...]] = {
    "develop|engineer|software|programm|web|react|python|javascript|devops|app": (
        "startups", "SaaS", "Entrepreneur", "smallbusiness", "webdev", "SideProject", "nocode",
    ),
    "design|ui|ux|graphic|logo|illustrat|brand": ("DesignJobs", "HungryArtists", "artcommissions", "logodesign"),
    "writ|copy|content|editor|blog|proofread": ("HireaWriter", "freelanceWriters", "copywriting"),
    "video|editing|motion|animat|youtube": ("VideoEditingRequests", "editors", "NewTubers"),
    "market|seo|social media|ads|growth|ppc": ("marketing", "DigitalMarketing", "SEO", "smallbusiness"),
    "account|bookkeep|tax|finance|cpa|payroll": ("Bookkeeping", "smallbusiness", "Accounting"),
    "assistant|admin|data entry|customer|support|virtual": ("VirtualAssistant", "WorkOnline", "smallbusiness"),
    "translat|language|tutor|teach|english": ("TranslationStudies", "OnlineTutoring", "languagelearning"),
    "photo|camera": ("photography", "photojobs"),
    "music|audio|voice|sound|podcast": ("VoiceActing", "audioengineering", "podcasting"),
    "data|analyst|excel|sql|machine learning|ai": ("datascience", "excel", "dataengineering"),
}


def subreddits_for(terms: list[str]) -> tuple[str, ...]:
    """Tagged hiring boards + communities that match the user's field."""
    if not terms:
        return SUBREDDITS
    blob = " ".join(terms)
    extra: list[str] = []
    for pattern, subs in FIELD_SUBS.items():
        if re.search(pattern, blob):
            extra += [s for s in subs if s not in extra]
    return tuple(TAGGED_SUBS) + tuple(extra[:10])
_HIRING_TAG = re.compile(r"(?i)^\s*\[\s*(?:hiring|task)\s*\]")
_STACK_RE = re.compile(
    r"(?i)\b(react(?:\.?js)?|next\.?js|typescript|javascript|node\.?js|full[-\s]?stack|"
    r"front[-\s]?end|saas|mern|web\s*(?:app|dev\w*|site)|mobile\s*app|react\s*native|shopify|supabase)\b"
)


def post_to_lead(post: dict[str, Any], *, today: str, terms: list[str] | None = None) -> Lead | None:
    title = sanitize_text(post.get("title") or "", max_len=240)
    body = sanitize_text(post.get("selftext") or "", max_len=6000)
    blob = f"{title}\n{body}"
    tagged = bool(_HIRING_TAG.search(title))
    # Untagged communities only count when the post clearly asks to hire someone
    if not tagged and not is_client_post(blob, terms=terms):
        return None
    # Must be in this user's field (profile words); old developer words when no profile
    if terms:
        if not matches_topic(blob, terms):
            return None
    elif not _STACK_RE.search(blob):
        return None
    if post.get("removed_by_category") or post.get("locked"):
        return None
    permalink = str(post.get("permalink") or "")
    url = f"https://www.reddit.com{permalink}" if permalink.startswith("/") else str(post.get("url") or "")
    if not url:
        return None
    author = str(post.get("author") or "reddit user")
    company = f"u/{author} (Reddit)"
    published = None
    ts = post.get("created_utc")
    if isinstance(ts, (int, float)):
        published = datetime.fromtimestamp(ts, tz=timezone.utc).date().isoformat()
    clean_title = _HIRING_TAG.sub("", title).strip()
    intent, intent_expl = classify_intent(
        title=clean_title, description=blob, lead_type_hint="freelance", source_kind="public_post"
    )
    contacts = build_contacts_from_listing(
        description=blob, listing_url=url, company=company, check_mx=False
    )
    low = blob.lower()
    return Lead(
        id=make_lead_id(source="reddit_forhire", company=company, title=clean_title, url=url),
        name=f"{company} — {clean_title}"[:180],
        lead_type="contract" if "contract" in low and "freelanc" not in low else "freelance",
        company=company,
        title=clean_title[:200],
        url=url,
        source="reddit_forhire",
        intent=intent,
        intent_explanation=intent_expl,
        evidence=[
            Evidence(
                summary=f"Reddit r/{post.get('subreddit') or 'forhire'} [Hiring] post",
                excerpt=safe_excerpt(blob, max_len=280),
                source_url=url,
                published_date=published,
                checked_date=today,
            )
        ],
        technical_requirements=(
            sorted(set(topic_hits(blob, terms)))
            if terms
            else sorted({m.group(0).lower() for m in _STACK_RE.finditer(blob)})
        ),
        profile_match_reasons=["reddit_hiring_post"],
        recommended_service="Offer your service (reply on Reddit or via a published email).",
        contacts=contacts,
        location="",
        workplace=detect_workplace("", blob, explicit="remote" if "remote" in low else None),
        country=detect_country("", blob),
        published_date=published,
        checked_date=today,
        expired=False,
        risks=["Reddit post — verify still open; no budget guaranteed; no auto-contact"],
        next_action="Review the post; reply publicly or use a published email (no auto-send).",
        raw={"subreddit": post.get("subreddit"), "author": author, "score": post.get("score")},
    )


class RedditForHireSource(LeadSourceAdapter):
    meta = SourceMeta(
        name="reddit_forhire",
        official_api=False,
        notes="Public Reddit JSON: [Hiring]/[Task] posts in r/forhire, r/hiring, r/jobbit, r/slavelabour and developer requests in r/startups, r/SaaS, r/Entrepreneur, r/smallbusiness. May be rate-limited.",
    )

    def fetch(self, criteria: SearchCriteria, **kwargs: Any) -> FetchResult:
        if "reddit_forhire" in {s.lower() for s in criteria.excluded_sources}:
            return FetchResult(meta={"skipped": "excluded_sources"})
        leads: list[Lead] = []
        errors: list[str] = []
        today = date.today().isoformat()
        seen: set[str] = set()
        terms = criteria_terms(criteria)
        urls: list[str] = [
            f"https://www.reddit.com/r/{sub}/new.json?limit=100&raw_json=1"
            for sub in (kwargs.get("subreddits") or subreddits_for(terms))
        ]
        # Site-wide search for "hiring <your role>" posts (any subreddit, last month)
        from urllib.parse import quote_plus

        for role in criteria_roles(criteria, max_roles=3):
            q = quote_plus(f'(hiring OR "looking for" OR "need a") "{role}"')
            urls.append(f"https://www.reddit.com/search.json?q={q}&sort=new&t=month&limit=100&raw_json=1")
        for i, url in enumerate(urls):
            sub = url.split("/r/")[1].split("/")[0] if "/r/" in url else "search"
            if i:
                time.sleep(2.0)  # stay well under Reddit's anonymous rate limit
            try:
                data = fetch_json(url, timeout=25.0, max_retries=1)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"reddit r/{sub}: {exc}")
                continue
            for child in ((data or {}).get("data") or {}).get("children") or []:
                post = (child or {}).get("data") or {}
                try:
                    lead = post_to_lead(post, today=today, terms=terms)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"reddit parse: {exc}")
                    continue
                if lead and lead.id not in seen:
                    seen.add(lead.id)
                    leads.append(lead)
        return FetchResult(
            leads=leads,
            errors=errors,
            meta={"attribution": "Source: public Reddit JSON.", "raw_count": len(leads)},
        )
