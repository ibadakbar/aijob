"""Public posts on sites that block bots, found through free web search.

X, LinkedIn posts, Indie Hackers, Product Hunt, Facebook groups, Contra,
PeoplePerHour and Guru cannot be scraped directly (login walls / bot blocking).
Search engines index some of their public posts, so we run `site:` queries through the
free `ddgs` search and keep only results whose visible text says someone needs a
developer. Coverage is partial and results are only what the search engine shows;
no logins, no scraping behind logins, no private groups.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import date
from typing import Any
from urllib.parse import urlparse

from ..model import SearchCriteria
from ._client_signal import STACK_RE, is_client_post
from ._lead_builder import build_post_lead
from .base import FetchResult, LeadSourceAdapter, SourceMeta

log = logging.getLogger("opportunity_agent")

SITES: dict[str, str] = {
    "x.com": "X",
    "linkedin.com/posts": "LinkedIn",
    "indiehackers.com": "Indie Hackers",
    "producthunt.com": "Product Hunt",
    "facebook.com/groups": "Facebook group",
    "contra.com": "Contra",
    "peopleperhour.com": "PeoplePerHour",
    "guru.com": "Guru",
}
PHRASES = (
    '"looking for a react developer"',
    '"need a next.js developer"',
    '"hiring a freelance developer"',
    '"looking for a freelance full stack developer"',
    '"need a developer" saas mvp',
    '"looking for an agency" react OR nextjs',
    '"need a website built"',
    '"looking for a web developer"',
    '"need a shopify developer"',
    '"looking for a mobile app developer" react native',
    '"need help building" mvp saas',
    '"hiring a developer" startup',
    '"looking for a cto" OR "technical cofounder" react',
    '"who can build" web app',
)


# X/Twitter: founders post "we're hiring ... DM me / email me" — the reply-first leads.
X_PHRASES = (  # loose on purpose: several quoted phrases return nothing for site:x.com
    "hiring react developer dm",
    "hiring full stack developer remote",
    '"looking for a developer" dm',
    '"looking for a react developer"',
    '"we\'re hiring" nextjs remote',
    "hiring freelance developer email",
    '"need a developer" mvp',
    "looking for contractor react nextjs",
    "hiring frontend engineer remote worldwide",
    '"technical cofounder" looking',
    "hiring node.js developer remote",
    '"we are hiring" developer remote',
)
X_PER_RUN = 4

# Job-change signals: a company that just got its first CTO / engineering lead usually
# builds the team next. Found as public LinkedIn posts via search.
SIGNAL_PHRASES = (
    '"excited to join" "as CTO"',
    '"joined as CTO"',
    '"as our new CTO"',
    '"new head of engineering"',
    '"first engineering hire"',
    '"building out the engineering team"',
    '"building our engineering team" startup',
    '"as founding engineer" hiring',
    '"new VP of engineering"',
    '"scaling the tech team" hiring',
)
SIGNAL_PER_RUN = 2

# Clients writing in their own language (searched on X + LinkedIn posts). Many are
# happy to work in English with a remote developer; the lead says which language the
# post is in so English can be confirmed before replying.
FOREIGN_PHRASES: dict[str, tuple[str, ...]] = {
    "es": ('"busco desarrollador react"', '"necesito programador freelance"', '"busco desarrollador web" remoto'),
    "pt": ('"procuro desenvolvedor react"', '"preciso de programador"', '"procuro desenvolvedor freelancer"'),
    "de": ('"suche react entwickler" freelance', '"freelancer gesucht" next.js', '"suchen einen react entwickler"'),
    "fr": ('"recherche développeur react freelance"', '"cherche développeur web freelance"'),
    "nl": ('"zoek freelance react developer"', '"op zoek naar een freelance developer"'),
}
FOREIGN_SITES = ("x.com", "linkedin.com/posts")
FOREIGN_PER_RUN = 3
LANG_NAMES = {"es": "Spanish", "pt": "Portuguese", "de": "German", "fr": "French", "nl": "Dutch"}

# Someone needs a developer (not a developer offering work), per language.
_FOREIGN_BUYER: dict[str, re.Pattern[str]] = {
    "es": re.compile(r"(?i)\b(?:busco|buscamos|necesito|necesitamos|se\s+busca|contratamos)\b[^.\n]{0,40}\b(?:desarrollador|programador|developer|dev)"),
    "pt": re.compile(r"(?i)\b(?:procuro|procuramos|preciso|precisamos|contratamos|busco)\b[^.\n]{0,40}\b(?:desenvolvedor|programador|developer|dev)"),
    "de": re.compile(r"(?i)\b(?:suche|suchen|gesucht)\b[^.\n]{0,40}\b(?:entwickler|programmierer|developer|freelancer)|\b(?:entwickler|freelancer|programmierer)\w*\s+gesucht\b"),
    "fr": re.compile(r"(?i)\b(?:recherche|recherchons|cherche|cherchons|besoin\s+d)\b[^.\n]{0,40}\b(?:développeur|developpeur|développeuse|freelance|dev)"),
    "nl": re.compile(r"(?i)\b(?:zoek|zoeken|op\s+zoek\s+naar|gezocht)\b[^.\n]{0,40}\b(?:developer|ontwikkelaar|programmeur|freelancer)"),
}
_FOREIGN_SELF_PROMO = re.compile(
    r"(?i)\b(?:soy|sou|ich\s+bin|je\s+suis|ik\s+ben)\s+(?:un[ae]?\s+|ein\s+|een\s+)?(?:desarrollador|desenvolvedor|programador|entwickler|développeur|developer|ontwikkelaar)"
    r"|\b(?:ofrezco|ofereço|ich\s+biete|je\s+propose|ik\s+bied)\b|\bdisponible\s+para\b|\bdisponível\b|\bverfügbar\b|\bbeschikbaar\b"
)
_MENTIONS_ENGLISH = re.compile(r"(?i)\b(?:english|inglés|ingles|inglês|englisch|anglais|engels)\b")


# Buyers in the focus markets. The client hunt runs many times a day, so these rotate by
# the hour instead of by the day.
FOCUS_PLACES = ("Pakistan", "Germany", "Saudi Arabia", "Australia", "New Zealand")
FOCUS_PHRASES = (
    '"looking for a shopify developer"',
    '"need a shopify developer"',
    '"looking for a web developer"',
    '"need a website" business',
    '"looking for a react developer" freelance',
)
FOCUS_SITES = ("linkedin.com/posts", "facebook.com/groups")


def focus_queries(step: int) -> list[str]:
    """One search per focus market."""
    combos = [f"site:{s} {p}" for p in FOCUS_PHRASES for s in FOCUS_SITES]
    return [f"{combos[(step + i) % len(combos)]} {place}" for i, place in enumerate(FOCUS_PLACES)]


def foreign_queries(day: int) -> list[str]:
    qs = [f"site:{site} {p}" for lang in FOREIGN_PHRASES for p in FOREIGN_PHRASES[lang] for site in FOREIGN_SITES]
    start = (day * FOREIGN_PER_RUN) % len(qs)
    return (qs[start:] + qs[:start])[:FOREIGN_PER_RUN]


def foreign_buyer_lang(text: str) -> str:
    """Language code when the text is a non-English 'need a developer' post, else ''."""
    if _FOREIGN_SELF_PROMO.search(text or ""):
        return ""
    for lang, pat in _FOREIGN_BUYER.items():
        if pat.search(text or ""):
            return lang
    return ""


def build_queries(day_ordinal: int | None = None, per_run: int = 16) -> list[str]:
    """Rotate through every site x phrase combination so all get covered over a few runs,
    plus X_PER_RUN X/Twitter hiring searches every run."""
    day = date.today().toordinal() if day_ordinal is None else day_ordinal
    x_qs = [f"site:x.com {p}" for p in X_PHRASES]
    xs = (day * X_PER_RUN) % len(x_qs)
    x_pick = (x_qs[xs:] + x_qs[:xs])[:X_PER_RUN]
    s_qs = [f"site:linkedin.com/posts {p}" for p in SIGNAL_PHRASES]
    ss = (day * SIGNAL_PER_RUN) % len(s_qs)
    x_pick += (s_qs[ss:] + s_qs[:ss])[:SIGNAL_PER_RUN]
    x_pick += foreign_queries(day)
    x_pick = focus_queries(day if day_ordinal is not None else int(time.time() // 3600)) + x_pick
    combos = [f"site:{site} {phrase}" for site in SITES for phrase in PHRASES]
    start = (day * per_run) % len(combos)
    rotated = [q for q in combos[start:] + combos[:start] if q not in x_pick]
    return (x_pick + rotated[: max(0, per_run - len(x_pick))])[:per_run]


def _label_for(url: str) -> str:
    low = url.lower()
    for key, label in SITES.items():
        if key in low or (key == "x.com" and "twitter.com" in low):
            return label
    return urlparse(url).hostname or "web"


def _company_from(url: str, title: str, label: str) -> str:
    p = urlparse(url)
    parts = [x for x in (p.path or "").split("/") if x]
    if label == "X" and parts:
        return f"@{parts[0]} (X)"
    if label == "LinkedIn" and len(parts) >= 2:
        slug = parts[1].split("_")[0]
        slug = re.sub(r"-(?=[a-z0-9]*\d)[a-z0-9]{6,12}$", "", slug).replace("-", " ").strip()
        return f"{slug.title()} (LinkedIn)" if slug else "LinkedIn poster"
    head = re.split(r"\s[-|–—]\s", title)[0].strip()
    return f"{head[:50]} ({label})" if head else f"{label} poster"


_X_HIRING = re.compile(
    r"(?i)\b(?:we(?:'|’)?re|we\s+are|i(?:'|’)?m|now|currently)\s+hiring\b|"
    r"\bhiring\b[^.\n]{0,40}\b(?:developer|engineer|dev|programmer)s?\b|"
    r"\blooking\s+for\s+(?:a|an)\s+[^.\n]{0,30}(?:developer|engineer|dev)\b"
)
_X_SELF_PROMO = re.compile(
    r"(?i)\bi\s+(?:build|help|make|create|develop)\b|\bopen\s+(?:to|for)\s+work\b|"
    r"\bavailable\s+for\s+(?:work|hire|freelance)\b|\bhire\s+me\b|\bmy\s+(?:portfolio|services)\b"
)


# X noise: job-board / recruiter accounts, reposts of other companies' jobs, replies,
# profile pages, people looking for work. Real client posts come from the buyer itself.
_X_POST_URL = re.compile(r"(?i)(?:x|twitter)\.com/[^/]+/status(?:es)?/\d+")
_X_BOARD_ACCOUNT = re.compile(
    r"(?i)jobs?\b|jobber|recruit|hiring\s*(?:hub|alert|board)|\btalent|careers?\b|\bhr\b|vacanc|"
    r"job\s*board|remote\s*work\b|opportunit"
)
_X_REPOST = re.compile(
    r"(?i)\b(?:job|hiring)\s+alert\b|#(?:remotejobs|jobs|jobalert|techjobs|jobsearch)\b|"
    r"\b\d{2,}\s+(?:open\s+)?(?:remote\s+)?(?:\w+\s+)?(?:roles|jobs|positions|openings)\b|"
    r"\b(?:opening|position|role)\s+is\s+(?:now\s+)?(?:closed|filled)\b|\bapply\s+(?:here|via|now|link)\b"
)
_X_JOB_SEEKER = re.compile(
    r"(?i)\blooking\s+for\s+(?:a\s+)?(?:new\s+)?(?:full[-\s]?time\s+|part[-\s]?time\s+|remote\s+)?(?:job|role|position|work)\b|"
    r"\bi(?:'|’)?m\s+(?:a\s+)?freelance\b|\bi\s+am\s+(?:a\s+)?freelance\b"
)
# "Buffer Is Hiring" posted by someone else (a capitalised name, not "my agency is hiring")
_X_THIRD_PARTY = re.compile(r"\b([A-Z][\w.&-]{1,30})\s+(?:is|Is|IS)\s+(?:now\s+)?(?:hiring|Hiring|HIRING)\b")


# Replies quoted without the @: "Hi Jackson, ..." / "Hey, documenting your journey ..."
_X_GREETING_REPLY = re.compile(r"(?i)^(?:hi|hey|hello)\b(?!\s+(?:everyone|all|guys|folks|devs|developers|twitter|x)\b)[^.!?\n]{0,25}[,!]")
_X_INDIA_PAY = re.compile(r"₹|\b\d+\s*(?:-|–|to)?\s*\d*\s*LPA\b")


def x_noise_reason(url: str, title: str, snippet: str) -> str:
    """Why an X result is not a buyer's own post ('' when it may be one)."""
    if not _X_POST_URL.search(url or ""):
        return "not a single post (profile, replies page or article)"
    account, _, post = (title or "").partition(" on X:")
    post = (post or "").strip().lstrip('"“ ').strip()
    if post.startswith("@") or (snippet or "").lstrip().startswith("@") or _X_GREETING_REPLY.match(post):
        return "reply to someone else's post"
    from agent.quality.geo_gate import _INDIA_FALSE_POSITIVE, _INDIA_MARKERS

    blob = f"{title} {snippet}"
    if _X_INDIA_PAY.search(blob) or (_INDIA_MARKERS.search(blob) and not _INDIA_FALSE_POSITIVE.search(blob)):
        return "India role (not a target market)"
    if _X_BOARD_ACCOUNT.search(account):
        return "job board or recruiter account"
    text = f"{post} {snippet}"
    if _X_REPOST.search(text):
        return "job repost or closed opening"
    if _X_JOB_SEEKER.search(text) or _X_SELF_PROMO.search(text):
        return "developer or job seeker, not a buyer"
    m = _X_THIRD_PARTY.search(text)
    if m and m.group(1).casefold() not in ("we", "who", "team", "everyone", "company", "agency", "startup", "it", "this") and m.group(1).casefold() not in f"{account} {url}".casefold():
        return "reposting another company's job"
    if not STACK_RE.search(f"{title} {snippet}"):
        return "not your stack"
    return ""


def _x_hiring_post(text: str) -> bool:
    """A company/founder hiring post on X, not a developer advertising themselves."""
    return bool(_X_HIRING.search(text)) and not _X_SELF_PROMO.search(text)


_TEAM_SIGNAL = re.compile(
    r"(?i)\b(?:join(?:ed|ing)?|start(?:ed|ing)?|welcom\w*|announc\w*|promot\w*)\b[^.\n]{0,60}"
    r"\b(?:cto|chief\s+technology\s+officer|head\s+of\s+engineering|vp\s+(?:of\s+)?engineering|"
    r"engineering\s+(?:lead|manager)|founding\s+engineer|technical\s+co-?founder)\b|"
    r"\b(?:building|build(?:ing)?\s+out|scaling|grow(?:ing)?)\s+(?:out\s+)?(?:our|the|a)\s+"
    r"(?:engineering|tech|dev(?:elopment)?|product)\s+team\b|\bfirst\s+engineering\s+hire\b"
)


def _team_signal_post(text: str) -> bool:
    """A new technical leader / team-building announcement (not someone job-hunting)."""
    return bool(_TEAM_SIGNAL.search(text)) and not re.search(
        r"(?i)\bopen\s+to\s+work\b|\blooking\s+for\s+(?:a\s+)?(?:new\s+)?(?:role|job|position)\b", text
    )


def signal_to_lead(url: str, title: str, snippet: str):
    text = f"{title}\n{snippet}"
    if "linkedin.com/" not in url.lower() or not _team_signal_post(text):
        return None
    lead = build_post_lead(
        source="web_posts_signal",
        company=_company_from(url, title, "LinkedIn"),
        title=f"New tech leader / team building — {title or snippet[:100]}"[:200],
        body=snippet,
        url=url,
        evidence_summary="Public LinkedIn post: new CTO / engineering lead or team build-out (hiring usually follows)",
        raw={"via": "web_search", "site": "LinkedIn", "signal": "team_building"},
        risks="Signal, not a job post: congratulate + offer specific help; they may hire locally or not yet",
    )
    if lead is not None:
        lead.lead_type = "client"  # type: ignore[assignment]
        lead.next_action = "Comment/congratulate on the post, then DM the new leader with a short, specific offer."
    return lead


def foreign_to_lead(url: str, title: str, snippet: str, label: str, lang: str):
    name = LANG_NAMES.get(lang, lang)
    english = bool(_MENTIONS_ENGLISH.search(f"{title} {snippet}"))
    check = "post mentions English" if english else "English not confirmed - ask before quoting"
    return build_post_lead(
        source=f"web_posts_{label.split()[0].lower()}_{lang}",
        company=_company_from(url, title, label),
        title=title or snippet[:120],
        body=snippet,
        url=url,
        evidence_summary=f"Public {label} post in {name} (client needs a developer), found via web search",
        raw={"via": "web_search", "site": label, "language": lang, "english_mentioned": english},
        risks=f"Post written in {name}: {check}. Found via search - may be old; reply publicly or by published email only",
    )


def result_to_lead(item: dict[str, Any]):
    url = str(item.get("href") or item.get("link") or item.get("url") or "").strip()
    title = str(item.get("title") or "").strip()
    snippet = str(item.get("body") or item.get("snippet") or "").strip()
    if not url.startswith("http"):
        return None
    text = f"{title}\n{snippet}"
    label = _label_for(url)
    if label == "X" and x_noise_reason(url, title, snippet):
        return None
    if not is_client_post(text):
        lang = foreign_buyer_lang(text)
        if lang:
            return foreign_to_lead(url, title, snippet, label, lang)
    if label == "LinkedIn" and not is_client_post(text):
        return signal_to_lead(url, title, snippet)
    # X: company "we're hiring" posts count too (not only "I need a freelancer")
    if not is_client_post(text) and not (label == "X" and _x_hiring_post(text)):
        return None
    return build_post_lead(
        source=f"web_posts_{label.split()[0].lower()}",
        company=_company_from(url, title, label),
        title=title or snippet[:120],
        body=snippet,
        url=url,
        evidence_summary=f"Public {label} post found via web search",
        raw={"via": "web_search", "site": label},
        risks=f"{label} post found via search - may be old or closed; contact only via a published email or public reply",
    )


class WebPostsSource(LeadSourceAdapter):
    meta = SourceMeta(
        name="web_posts",
        official_api=False,
        notes="Free web search (ddgs) for public client posts on X, LinkedIn, Indie Hackers, Product Hunt, Facebook groups, Contra, PeoplePerHour, Guru.",
    )

    def fetch(self, criteria: SearchCriteria, **kwargs: Any) -> FetchResult:
        try:
            from agent.discovery.jobs.google_dorks import _search_ddgs
        except Exception as exc:  # noqa: BLE001
            return FetchResult(errors=[f"web_posts: search backend unavailable: {exc}"])
        from ._post_age import max_age_days, post_date

        leads, errors, seen = [], [], set()
        stale = undated = 0
        max_days = max_age_days()
        today = date.today()
        queries = kwargs.get("queries") or build_queries()
        for i, q in enumerate(queries):
            if i:
                time.sleep(2.0)  # be gentle with the search engines
            try:
                # Past day only: these posts go stale fast (the post date is checked below)
                rows = _search_ddgs(q, num=10, timelimit="d")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"web_posts {q!r}: {exc}")
                continue
            for row in rows or []:
                try:
                    lead = result_to_lead(row)
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"web_posts parse: {exc}")
                    continue
                if lead and lead.id not in seen:
                    posted = post_date(lead.url, f"{row.get('body') or ''} {row.get('title') or ''}", today)
                    if posted is None:
                        undated += 1
                        continue
                    if (today - posted).days > max_days:
                        stale += 1
                        continue
                    lead.published_date = posted.isoformat()
                    for ev in lead.evidence:
                        ev.published_date = lead.published_date
                    if not lead.country:
                        from agent.quality.client_focus import MARKETS, market_from_text

                        iso = market_from_text(str(row.get("title") or ""), str(row.get("body") or ""))
                        lead.country = MARKETS[iso][0] if iso else lead.country
                    seen.add(lead.id)
                    leads.append(lead)
        if stale or undated:
            log.info("web_posts: dropped %d posts older than %d days and %d with no date", stale, max_days, undated)
        return FetchResult(
            leads=leads,
            errors=errors,
            meta={"queries": queries, "raw_count": len(leads), "dropped_old": stale, "dropped_undated": undated},
        )
