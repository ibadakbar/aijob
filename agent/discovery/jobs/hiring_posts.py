"""'We are hiring' social posts with a published email / phone (free, no logins).

Finds posts like a recruiter's LinkedIn "WE ARE HIRING – Full Stack Developer,
Location: Qatar, send your CV to x@gmail.com" and turns each into a job row with
the contact that the post itself shows.

Sources (all free, public, no account):
  * LinkedIn posts — found through web search (DuckDuckGo via ddgs, then Bing and
    DuckDuckGo HTML pages). The public post page is opened when LinkedIn allows
    guests; otherwise the search snippet is used. No LinkedIn login (that risks a ban).
  * Telegram public channels — t.me/s/<channel> web preview. Channels are found by
    search and from engines.jobs.hiring_posts.telegram_channels in default.yaml.
  * Mastodon hashtags (#hiring, #jobs, …) — public API, no login.
  * Bluesky post search — public API (skipped quietly if it asks for a login).
Facebook groups and X need a login, so only search-snippet hits from them are used.

Only emails / phones written in the post are kept. Nothing is guessed.
"""

from __future__ import annotations

import html as _html
import json
import logging
import re
import time
from typing import Any, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import quote_plus, urlparse, parse_qs, unquote
from urllib.request import Request, urlopen

log = logging.getLogger("opportunity_agent")

_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
_TIMEOUT = 15

_HIRING = re.compile(
    r"(?i)\b(we\s*(?:'re|\s+are)\s+hiring|we\s+are\s+looking\s+for|now\s+hiring|#hiring|hiring\s*[:!–-]|"
    r"is\s+hiring|job\s+opening|urgent(?:ly)?\s+(?:hiring|required|requirement)|vacanc(?:y|ies)|"
    r"open\s+position|join\s+our\s+team|looking\s+to\s+hire|immediate\s+joiner|walk[\s-]?in)\b"
)
_APPLY = re.compile(
    r"(?i)(share|send|email|drop|forward|submit)\s+(?:your\s+)?(?:updated\s+)?(?:cv|resume|profile|portfolio)|"
    r"interested\s+candidates|how\s+to\s+apply|apply\s+(?:at|via|now)|whats\s*app|contact\s*:"
)
_EMAIL = re.compile(r"(?<![A-Za-z0-9._%+-])([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,24})(?![A-Za-z0-9._%+-])")
_WEB = re.compile(r"(?i)\b((?:https?://)?(?:www\.)[a-z0-9.-]+\.[a-z]{2,}(?:/[^\s<>\"')]*)?|https?://[a-z0-9.-]+\.[a-z]{2,}(?:/[^\s<>\"')]*)?)")
_SOCIAL = ("linkedin.", "facebook.", "instagram.", "t.me", "telegram.", "twitter.", "x.com", "youtube.",
           "wa.me", "whatsapp.", "bit.ly", "lnkd.in", "mastodon", "bsky.", "google.", "bing.", "duckduckgo.",
           "licdn.com", "tiktok.")
_LOCATION = re.compile(r"(?im)^\W*(?:location|job\s+location|work\s+location|based\s+in|place)\s*[:\-–]\s*(.{2,60})$")
_TITLE_PATTERNS = (
    re.compile(r"(?im)we\s*(?:'re|\s+are)\s+hiring\s*[:\-–—!|]*\s*(?:an?\s+)?(.{3,90})$"),
    re.compile(r"(?im)^\W*(?:position|job\s+title|role|designation|vacancy|opening)\s*[:\-–]\s*(.{3,90})$"),
    re.compile(r"(?im)(?:hiring|looking\s+for)\s+(?:an?\s+)?(?:experienced\s+|skilled\s+)?(.{3,70}?)(?:\s+(?:for|in|at|to)\b|[.!\n])"),
)
_COMPANY_PATTERNS = (
    re.compile(r"(?m)\b([A-Z][\w&.\- ]{1,50}?)\s+is\s+(?:hiring|looking)\b"),
    re.compile(r"(?im)^\W*(?:company|client|employer)\s*[:\-–]\s*(.{2,60})$"),
)


# ------------------------------------------------------------------ fetching
def _get(url: str, *, timeout: int = _TIMEOUT, accept: str = "text/html,*/*") -> str:
    try:
        req = Request(url, headers={"User-Agent": _UA, "Accept": accept, "Accept-Language": "en-US,en;q=0.8"})
        with urlopen(req, timeout=timeout) as resp:
            raw = resp.read(800_000)
            cs = resp.headers.get_content_charset() or "utf-8"
            try:
                return raw.decode(cs, errors="replace")
            except LookupError:
                return raw.decode("utf-8", errors="replace")
    except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
        log.debug("hiring_posts fetch failed %s: %s", url, exc)
        return ""


def _get_json(url: str, *, timeout: int = _TIMEOUT) -> Any:
    txt = _get(url, timeout=timeout, accept="application/json")
    try:
        return json.loads(txt) if txt else None
    except ValueError:
        return None


def _text(html: str) -> str:
    t = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html or "")
    t = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>", "\n", t)
    t = re.sub(r"(?s)<[^>]+>", " ", t)
    t = _html.unescape(t)
    t = re.sub(r"[ \t\r\f\v]+", " ", t)
    return re.sub(r"\n\s*\n+", "\n", t).strip()


# ------------------------------------------------------------------ search
def _ddgs(query: str, n: int) -> list[dict[str, str]]:
    try:
        from ddgs import DDGS  # type: ignore
    except ImportError:
        try:
            from duckduckgo_search import DDGS  # type: ignore
        except ImportError:
            return []
    try:
        with DDGS() as d:
            rows = list(d.text(query, max_results=n) or [])
        return [{"url": r.get("href") or r.get("url") or "", "title": r.get("title") or "", "snippet": r.get("body") or ""} for r in rows]
    except Exception as exc:  # noqa: BLE001
        log.debug("ddgs failed: %s", exc)
        return []


def _bing(query: str, n: int) -> list[dict[str, str]]:
    page = _get(f"https://www.bing.com/search?q={quote_plus(query)}&count={min(n, 50)}&setlang=en")
    out: list[dict[str, str]] = []
    for block in re.findall(r'(?is)<li class="b_algo".*?</li>', page):
        m = re.search(r'(?is)<h2[^>]*>\s*<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', block)
        if not m:
            continue
        snip = re.search(r'(?is)<p[^>]*>(.*?)</p>', block)
        out.append({"url": _html.unescape(m.group(1)), "title": _text(m.group(2)), "snippet": _text(snip.group(1)) if snip else ""})
    return out[:n]


def _ddg_html(query: str, n: int) -> list[dict[str, str]]:
    page = _get(f"https://html.duckduckgo.com/html/?q={quote_plus(query)}")
    out: list[dict[str, str]] = []
    for m in re.finditer(r'(?is)<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>(.*?)(?=<a[^>]+class="result__a"|$)', page):
        href = _html.unescape(m.group(1))
        if "uddg=" in href:
            href = unquote(parse_qs(urlparse(href).query).get("uddg", [href])[0])
        snip = re.search(r'(?is)class="result__snippet"[^>]*>(.*?)</a>', m.group(3))
        out.append({"url": href, "title": _text(m.group(2)), "snippet": _text(snip.group(1)) if snip else ""})
    return out[:n]


def web_search(query: str, n: int = 15) -> list[dict[str, str]]:
    """Free search with fallbacks (the first engine that answers wins)."""
    for fn in (_ddgs, _bing, _ddg_html):
        rows = [r for r in fn(query, n) if r.get("url")]
        if rows:
            return rows
    return []


# ------------------------------------------------------------------ extraction
def extract_post(text: str, *, url: str = "", author: str = "") -> dict[str, Any] | None:
    """Turn one post's text into a job dict, or None if it isn't a hiring post with a contact."""
    t = (text or "").strip()
    if len(t) < 40 or not (_HIRING.search(t) or _APPLY.search(t)):
        return None
    try:
        from agent.enrichment.contact_chain import _clean_email
    except Exception:  # noqa: BLE001
        def _clean_email(e: str) -> str:  # type: ignore[misc]
            return e.lower()
    emails: list[str] = []
    for m in _EMAIL.finditer(t):
        e = _clean_email(m.group(1))
        if e and e not in emails:
            emails.append(e)
    try:
        from agent.quality.contact_ladder import extract_published_phone, extract_published_whatsapp

        phone = extract_published_phone(t) or ""
        wa = extract_published_whatsapp(t) or ""
    except Exception:  # noqa: BLE001
        phone, wa = "", ""
    if not phone:
        m = re.search(r"(?<!\d)(\+\d[\d\s\-()]{8,16}\d)(?!\d)", t)
        phone = re.sub(r"[^\d+]", "", m.group(1)) if m else ""
    if not wa and phone and re.search(r"(?i)whats\s*app", t):
        wa = phone
    site = ""
    for m in _WEB.finditer(t):
        cand = m.group(1).rstrip(".,;:")
        host = (urlparse(cand if "://" in cand else "http://" + cand).hostname or "").lower()
        if host and not any(s in host for s in _SOCIAL) and "@" not in cand:
            site = cand if "://" in cand else "https://" + cand
            break
    if not (emails or phone or wa):
        return None  # the point is a published contact

    title = ""
    for pat in _TITLE_PATTERNS:
        m = pat.search(t)
        if m:
            title = re.sub(r"[#*🚀🔥📢✅|]+", " ", m.group(1)).strip(" -–—:!.")
            title = re.sub(r"\s+", " ", title)
            if 3 <= len(title) <= 90:
                break
            title = ""
    if not title:
        first = next((ln.strip() for ln in t.splitlines() if len(ln.strip()) > 8), t[:80])
        title = re.sub(r"\s+", " ", first)[:90]
    loc = ""
    m = _LOCATION.search(t)
    if m:
        loc = m.group(1).strip(" .")
    company = ""
    for pat in _COMPANY_PATTERNS:
        m = pat.search(t)
        if m:
            company = m.group(1).strip(" .-")
            if company.casefold() not in {"we", "our team", "who"}:
                break
            company = ""
    if not company and site:
        company = (urlparse(site).hostname or "").removeprefix("www.").split(".")[0].title()
    if not company and emails and not emails[0].endswith(("gmail.com", "yahoo.com", "outlook.com", "hotmail.com")):
        company = emails[0].split("@", 1)[1].split(".")[0].title()
    company = company or author or "Hiring post"
    try:
        from job_scraper.engine.normalize import detect_country, detect_workplace

        country = detect_country(loc, t) or ""
        workplace = detect_workplace(loc, t)
    except Exception:  # noqa: BLE001
        country, workplace = "", "unknown"
    return {
        "title": title,
        "company": company[:80],
        "url": url,
        "location": loc,
        "country": country,
        "workplace": workplace or "unknown",
        "description": t[:2000],
        "contact_email": emails[0] if emails else "",
        "contact_phone": phone,
        "contact_whatsapp": wa,
        "contact_name": author[:80],
        "company_website": site,
        "source": "hiring_posts",
    }


def _matches_profile(text: str, terms: list[str]) -> bool:
    if not terms:
        return True
    low = text.casefold()
    return any(t and t.casefold() in low for t in terms)


# ------------------------------------------------------------------ sources
def linkedin_queries(roles: list[str], places: list[str], *, max_q: int = 8) -> list[str]:
    contact = '("@gmail.com" OR "send your cv" OR "share your cv" OR "whatsapp")'
    out: list[str] = []
    places = places or [""]
    for role in roles[:4]:
        for place in places[:3]:
            q = f'site:linkedin.com/posts "hiring" "{role}" {contact}'
            if place:
                q += f' "{place}"'
            if q not in out:
                out.append(q)
    return out[:max_q]


def _linkedin_post_text(url: str) -> str:
    """Public LinkedIn post text when LinkedIn shows it to guests ('' if login wall)."""
    page = _get(url)
    if not page or "authwall" in page[:5000].casefold():
        return ""
    m = re.search(r'(?is)<p[^>]*class="[^"]*attributed-text-segment-list__content[^"]*"[^>]*>(.*?)</p>', page)
    if m:
        return _text(m.group(1))
    m = re.search(r'(?is)<meta[^>]+property="og:description"[^>]+content="([^"]*)"', page)
    return _html.unescape(m.group(1)) if m else ""


def from_linkedin(roles: list[str], places: list[str], terms: list[str], *, max_q: int = 8, per_q: int = 12,
                  open_posts: int = 15) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    seen: set[str] = set()
    opened = 0
    for q in linkedin_queries(roles, places, max_q=max_q):
        for r in web_search(q, per_q):
            url = r["url"].split("?")[0]
            if "linkedin.com/" not in url or url in seen:
                continue
            seen.add(url)
            text = f"{r.get('title', '')}\n{r.get('snippet', '')}"
            if opened < open_posts and "/posts/" in url:
                opened += 1
                full = _linkedin_post_text(url)
                if full:
                    text = full
                time.sleep(0.6)
            author = ""
            m = re.search(r"linkedin\.com/posts/([a-z0-9\-]+?)(?:-\d+|_)", url)
            if m:
                author = m.group(1).replace("-", " ").title()
            job = extract_post(text, url=url, author=author)
            if job and _matches_profile(text, terms):
                job["approach"] = "linkedin_posts"
                jobs.append(job)
        time.sleep(1.0)
    return jobs


def telegram_channels_from_search(roles: list[str], places: list[str], *, max_q: int = 3) -> list[str]:
    chans: list[str] = []
    for place in (places or ["remote"])[:max_q]:
        role = roles[0] if roles else "jobs"
        for r in web_search(f'site:t.me "{place}" jobs "{role}"', 15):
            m = re.search(r"t\.me/(?:s/)?([A-Za-z0-9_]{5,32})", r["url"])
            if m and m.group(1).casefold() not in {"share", "joinchat", "addstickers", "proxy", "iv"} and m.group(1) not in chans:
                chans.append(m.group(1))
    return chans


def from_telegram(channels: Iterable[str], terms: list[str], *, max_channels: int = 12) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    for ch in list(dict.fromkeys(c.strip().lstrip("@") for c in channels if c and c.strip()))[:max_channels]:
        page = _get(f"https://t.me/s/{ch}")
        if not page:
            continue
        for m in re.finditer(
            r'(?is)<div class="tgme_widget_message_wrap.*?data-post="([^"]+)".*?'
            r'<div class="tgme_widget_message_text[^"]*"[^>]*>(.*?)</div>', page):
            post_id, body = m.group(1), _text(m.group(2))
            if not _matches_profile(body, terms):
                continue
            job = extract_post(body, url=f"https://t.me/{post_id}", author=f"Telegram @{ch}")
            if job:
                job["approach"] = "telegram_channels"
                jobs.append(job)
        time.sleep(0.8)
    return jobs


def from_mastodon(terms: list[str], *, instances: Iterable[str] = ("mastodon.social", "hachyderm.io", "fosstodon.org"),
                  tags: Iterable[str] = ("hiring", "jobs", "jobsearch", "nowhiring")) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for inst in instances:
        for tag in tags:
            data = _get_json(f"https://{inst}/api/v1/timelines/tag/{tag}?limit=40") or []
            for st in data if isinstance(data, list) else []:
                url = str(st.get("url") or st.get("uri") or "")
                if not url or url in seen:
                    continue
                seen.add(url)
                body = _text(str(st.get("content") or ""))
                if not _matches_profile(body, terms):
                    continue
                acct = (st.get("account") or {}).get("display_name") or (st.get("account") or {}).get("acct") or ""
                job = extract_post(body, url=url, author=str(acct))
                if job:
                    job["approach"] = "mastodon"
                    job["published_date"] = str(st.get("created_at") or "")[:10]
                    jobs.append(job)
    return jobs


def from_bluesky(roles: list[str], terms: list[str], *, max_q: int = 4) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    for role in roles[:max_q]:
        data = _get_json(
            "https://public.api.bsky.app/xrpc/app.bsky.feed.searchPosts?limit=50&q="
            + quote_plus(f"hiring {role}")
        )
        if not isinstance(data, dict):
            continue  # needs login on this network/day — skip quietly
        for p in data.get("posts") or []:
            rec = p.get("record") or {}
            body = str(rec.get("text") or "")
            if not _matches_profile(body, terms):
                continue
            handle = (p.get("author") or {}).get("handle") or ""
            rkey = str(p.get("uri") or "").rsplit("/", 1)[-1]
            url = f"https://bsky.app/profile/{handle}/post/{rkey}" if handle and rkey else ""
            job = extract_post(body, url=url, author=handle)
            if job and url:
                job["approach"] = "bluesky"
                job["published_date"] = str(rec.get("createdAt") or "")[:10]
                jobs.append(job)
    return jobs


# ------------------------------------------------------------------ entry point
def _profile_bits(profile: Any) -> tuple[list[str], list[str], list[str]]:
    roles: list[str] = []
    for t in list(getattr(profile, "target_titles", None) or []):
        t = str(t).strip()
        if t and t not in roles:
            roles.append(t)
    looking = str(getattr(profile, "looking_for", "") or "")
    for t in re.split(r"\s+OR\s+|,|\|", looking):
        t = t.strip().strip('"')
        if 2 < len(t) < 50 and t not in roles:
            roles.append(t)
    terms = list(roles)
    for s in list(getattr(profile, "skills", None) or [])[:8]:
        s = str(s).strip()
        if len(s) > 2 and s not in terms:
            terms.append(s)
    places = [str(m).strip() for m in (getattr(profile, "markets", None) or []) if str(m).strip()]
    places = [p for p in places if "remote" not in p.casefold()] or places
    return roles, terms, places


def find_hiring_posts(profile: Any = None, *, config: dict[str, Any] | None = None,
                      cursor: int = 0) -> dict[str, Any]:
    """Run every source for this profile. Returns {"jobs": [...], "per_source": {...}}."""
    cfg = config or {}
    if profile is None:
        from agent.profile.loader import get_active_profile

        profile = get_active_profile(refresh=True)
    roles, terms, places = _profile_bits(profile)
    if not roles:
        return {"jobs": [], "per_source": {}, "skipped": "no roles in profile"}
    # Rotate countries so every target market gets a turn over a few rounds
    if places:
        k = cursor % len(places)
        places = places[k:] + places[:k]
    per: dict[str, int] = {}
    jobs: list[dict[str, Any]] = []

    def _run(name: str, fn, *a, **kw) -> None:
        if not cfg.get(name, True):
            return
        try:
            got = fn(*a, **kw)
        except Exception as exc:  # noqa: BLE001
            log.warning("hiring_posts %s failed: %s", name, exc)
            got = []
        per[name] = len(got)
        jobs.extend(got)

    _run("linkedin", from_linkedin, roles, places, terms, max_q=int(cfg.get("linkedin_queries", 8)))
    chans = list(cfg.get("telegram_channels") or [])
    if cfg.get("telegram", True):
        chans += telegram_channels_from_search(roles, places)
    _run("telegram", from_telegram, chans, terms)
    _run("mastodon", from_mastodon, terms)
    _run("bluesky", from_bluesky, roles, terms)

    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for j in jobs:
        key = (j.get("url") or "").rstrip("/").casefold() or f"{j.get('contact_email')}|{j.get('title')}".casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(j)
    return {"jobs": out, "per_source": per, "roles": roles[:4], "places": places[:3]}
