"""Reddit r/forhire, r/hiring, r/slavelabour public posts tagged [Hiring].

Reads through the official Reddit API (OAuth, read-only) when REDDIT_CLIENT_ID /
REDDIT_CLIENT_SECRET are set — see reddit_api.py. Without keys it tries the anonymous
public JSON once, which Reddit now usually blocks (403). Failures are reported as
errors and never stop the agent.
Email only if literally written in the post.
"""

from __future__ import annotations

import re
import time
import urllib.error
from datetime import date, datetime, timezone
from typing import Any

from job_scraper.engine.http import fetch_json
from job_scraper.engine.normalize import detect_country, detect_workplace

from ..contacts import build_contacts_from_listing
from ..dedupe import make_lead_id
from ..intent import classify_intent
from ..model import Evidence, Lead, SearchCriteria
from ..sanitize import safe_excerpt, sanitize_text
from ._client_signal import is_client_post
from .web_posts import LANG_NAMES, foreign_buyer_lang
from . import reddit_api
from .base import FetchResult, LeadSourceAdapter, SourceMeta

# Tagged hiring boards first, then general communities where owners ask for help.
TAGGED_SUBS = ("forhire", "hiring", "jobbit", "slavelabour")
GENERAL_SUBS = (
    "startups", "SaaS", "Entrepreneur", "smallbusiness", "webdev", "reactjs", "nextjs",
    "SideProject", "microsaas", "shopify", "ecommerce", "nocode",
)
# Non-English developer communities (Brazil, Argentina, Spanish-speaking, German IT):
# owners there post "procuro desenvolvedor" / "busco programador" requests.
FOREIGN_SUBS = ("brdev", "devsarg", "programacion", "de_EDV")
SUBREDDITS = TAGGED_SUBS + GENERAL_SUBS + FOREIGN_SUBS
_HIRING_TAG = re.compile(r"(?i)^\s*\[\s*(?:hiring|task)\s*\]")
_STACK_RE = re.compile(
    r"(?i)\b(react(?:\.?js)?|next\.?js|typescript|javascript|node\.?js|full[-\s]?stack|"
    r"front[-\s]?end|saas|mern|web\s*(?:app|dev\w*|site)|mobile\s*app|react\s*native|shopify|supabase)\b"
)


def post_to_lead(post: dict[str, Any], *, today: str) -> Lead | None:
    title = sanitize_text(post.get("title") or "", max_len=240)
    body = sanitize_text(post.get("selftext") or "", max_len=6000)
    blob = f"{title}\n{body}"
    tagged = bool(_HIRING_TAG.search(title))
    # Untagged communities (r/startups, r/SaaS...) only count when the post clearly asks for a developer
    lang = ""
    if not tagged and not is_client_post(blob):
        lang = foreign_buyer_lang(blob)  # "procuro desenvolvedor react", "busco programador" ...
        if not lang:
            return None
    if not _STACK_RE.search(blob):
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
        technical_requirements=sorted({m.group(0).lower() for m in _STACK_RE.finditer(blob)}),
        profile_match_reasons=["reddit_hiring_post"],
        recommended_service="Freelance React/Next.js/full-stack delivery (reply on Reddit or published email).",
        contacts=contacts,
        location="",
        workplace=detect_workplace("", blob, explicit="remote" if "remote" in low else None),
        country=detect_country("", blob),
        published_date=published,
        checked_date=today,
        expired=False,
        risks=["Reddit post — verify still open; no budget guaranteed; no auto-contact"]
        + ([f"Post written in {LANG_NAMES.get(lang, lang)}: confirm the client is fine working in English"] if lang else []),
        next_action="Review the post; reply publicly or use a published email (no auto-send).",
        raw={"subreddit": post.get("subreddit"), "author": author, "score": post.get("score"), "language": lang or "en"},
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
        use_api = reddit_api.configured()
        if not use_api:
            # Anonymous .json is blocked (HTTP 403) on most networks; try once and stop
            # instead of hammering every subreddit with a request that will fail.
            errors.append(
                "reddit: REDDIT_CLIENT_ID / REDDIT_CLIENT_SECRET not set — add a free Reddit "
                "'script' app's keys to Streamlit Secrets or .env (see leads/engine/sources/reddit_api.py)"
            )
        for i, sub in enumerate(kwargs.get("subreddits") or SUBREDDITS):
            try:
                if use_api:
                    data = reddit_api.get(f"/r/{sub}/new", {"limit": 100, "raw_json": 1})
                else:
                    if i:
                        time.sleep(2.0)
                    data = fetch_json(
                        f"https://www.reddit.com/r/{sub}/new.json?limit=100&raw_json=1",
                        timeout=25.0, max_retries=1,
                    )
            except reddit_api.RedditAuthError as exc:
                errors.append(f"reddit: {exc}")
                break
            except urllib.error.HTTPError as exc:
                errors.append(f"reddit r/{sub}: HTTP {exc.code}")
                if exc.code == 403 and not use_api:
                    break  # blocked for anonymous clients — the rest will fail the same way
                continue
            except Exception as exc:  # noqa: BLE001
                errors.append(f"reddit r/{sub}: {exc}")
                continue
            for child in ((data or {}).get("data") or {}).get("children") or []:
                post = (child or {}).get("data") or {}
                try:
                    lead = post_to_lead(post, today=today)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"reddit parse: {exc}")
                    continue
                if lead and lead.id not in seen:
                    seen.add(lead.id)
                    leads.append(lead)
        return FetchResult(
            leads=leads,
            errors=errors,
            meta={"attribution": "Source: Reddit API." if use_api else "Source: public Reddit JSON.", "raw_count": len(leads), "reddit_api": use_api},
        )
