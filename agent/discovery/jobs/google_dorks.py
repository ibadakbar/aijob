"""Google-dork listing discovery from Looking-for / titles (any profession).

Builds ``site:`` queries (LinkedIn Jobs, Indeed, Greenhouse, Ashby, Lever, …)
and runs them via (in order):
  1. Google Programmable Search (GOOGLE_API_KEY + GOOGLE_CSE_ID)
  2. SerpAPI (SERPAPI_KEY)
  3. DuckDuckGo / multi-engine via ``ddgs`` (no key)

Hits are normalized to the same scrape-hit shape as JobSpy / freehire.
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import httpx

log = logging.getLogger("opportunity_agent")

_AD_HOST_MARKERS = (
    "bing.com/aclick",
    "googleadservices.com",
    "doubleclick.net",
    "msn.com/spartan",
)

# Job / ATS hosts commonly used in public dork playbooks
_SITE_TARGETS = (
    "linkedin.com/jobs",
    "indeed.com",
    "boards.greenhouse.io",
    "jobs.ashbyhq.com",
    "jobs.lever.co",
    "jobs.workable.com",
    "*.recruitee.com",
    "jobs.smartrecruiters.com",
)

_MOBILITY = (
    'remote OR "visa sponsorship" OR relocation OR "work from anywhere" '
    'OR worldwide OR "from anywhere" OR "hire globally"'
)

_NOISE_HOSTS = {
    "youtube.com",
    "facebook.com",
    "twitter.com",
    "x.com",
    "instagram.com",
    "pinterest.com",
    "reddit.com",
    "quora.com",
    "wikipedia.org",
}


def _quote_phrase(text: str) -> str:
    t = re.sub(r"\s+", " ", (text or "").strip())
    if not t:
        return ""
    if " OR " in t.upper() or " OR " in t:
        return t
    if " " in t and not (t.startswith('"') and t.endswith('"')):
        return f'"{t}"'
    return t


def build_dorks(
    *,
    looking_for: str = "",
    titles: list[str] | None = None,
    markets: list[str] | None = None,
    keywords: list[str] | None = None,
    max_dorks: int = 8,
) -> list[str]:
    """Build Google-style site: dorks from profile hunt terms."""
    titles = [str(t).strip() for t in (titles or []) if str(t).strip()]
    markets = [str(m).strip() for m in (markets or []) if str(m).strip()][:6]
    keywords = [str(k).strip() for k in (keywords or []) if str(k).strip()][:4]
    looking = (looking_for or "").strip()

    role_bits: list[str] = []
    if looking:
        # Prefer short looking-for; drop huge OR dumps to first 3 clauses
        parts = re.split(r"\s+OR\s+", looking, flags=re.I)
        looking_short = " OR ".join(p.strip() for p in parts[:3] if p.strip())[:160]
        role_bits.append(looking_short)
    for t in titles[:4]:
        q = _quote_phrase(t)
        if q and q not in role_bits:
            role_bits.append(q)
    if not role_bits and keywords:
        role_bits.append(" OR ".join(_quote_phrase(k) for k in keywords[:3]))
    if not role_bits:
        return []

    geo = ""
    if markets:
        geo_parts = []
        for m in markets:
            ml = m.casefold()
            if ml in ("remote", "worldwide", "global"):
                continue
            geo_parts.append(_quote_phrase(m) if " " in m else m)
        if geo_parts:
            geo = "(" + " OR ".join(geo_parts[:5]) + ")"

    dorks: list[str] = []
    role0 = role_bits[0]

    # Primary boards
    for site in _SITE_TARGETS[:6]:
        q = f"site:{site} {role0} ({_MOBILITY})"
        if geo:
            q = f"{q} {geo}"
        dorks.append(q)

    # Extra title × LinkedIn / Indeed
    for role in role_bits[1:3]:
        dorks.append(f"site:linkedin.com/jobs {role} ({_MOBILITY})")
        dorks.append(f'site:indeed.com {role} (remote OR "visa sponsorship" OR relocation)')

    # Careers-page style (no site) — hiring language
    dorks.append(
        f'{role0} ("we\'re hiring" OR "we are hiring" OR "apply now" OR "open role") '
        f"({_MOBILITY})"
    )

    # Dedupe preserve order
    seen: set[str] = set()
    out: list[str] = []
    for d in dorks:
        key = d.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
        if len(out) >= max_dorks:
            break
    return out


def build_dorks_from_profile(profile: Any) -> list[str]:
    return build_dorks(
        looking_for=str(getattr(profile, "looking_for", "") or ""),
        titles=list(getattr(profile, "target_titles", None) or []),
        markets=list(getattr(profile, "markets", None) or []),
        keywords=list(getattr(profile, "keywords", None) or [])
        or list(getattr(profile, "skills", None) or [])[:6],
    )


def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").casefold().removeprefix("www.")
    except Exception:  # noqa: BLE001
        return ""


def _guess_company(title: str, url: str) -> str:
    # "Role at Company - LinkedIn" / "Company hiring Role"
    for sep in (" at ", " - ", " | ", " – ", " — "):
        if sep in title:
            parts = [p.strip() for p in title.split(sep) if p.strip()]
            if len(parts) >= 2:
                # Prefer last chunk for LinkedIn-style
                cand = parts[-1]
                for noise in ("LinkedIn", "Indeed", "Glassdoor", "Job", "Jobs", "Hiring"):
                    cand = cand.replace(noise, "").strip(" -|")
                if 2 <= len(cand) <= 80:
                    return cand
    host = _host(url)
    if host:
        base = host.split(".")[0]
        if base and base not in ("www", "jobs", "boards", "careers", "linkedin", "indeed"):
            return base.replace("-", " ").title()
    return "Unknown"


def _guess_title(raw_title: str) -> str:
    t = re.sub(r"\s+", " ", (raw_title or "").strip())
    # Strip trailing " - LinkedIn" etc.
    t = re.split(r"\s+[\-|–|—]\s+(LinkedIn|Indeed|Glassdoor|Greenhouse|Ashby|Lever)\b", t, maxsplit=1)[
        0
    ]
    return t[:180] or "Unknown role"


def _unwrap_redirect(url: str) -> str:
    """Unwrap Bing/Google ad or redirect wrappers when possible."""
    u = (url or "").strip()
    if not u:
        return u
    low = u.casefold()
    if "bing.com/aclick" in low or "bing.com/ck/" in low:
        try:
            qs = parse_qs(urlparse(u).query)
            for key in ("u", "r", "url"):
                if key in qs and qs[key]:
                    return unquote(qs[key][0])
        except Exception:  # noqa: BLE001
            pass
    if "google.com/url" in low:
        try:
            qs = parse_qs(urlparse(u).query)
            if "q" in qs and qs["q"]:
                return unquote(qs["q"][0])
            if "url" in qs and qs["url"]:
                return unquote(qs["url"][0])
        except Exception:  # noqa: BLE001
            pass
    return u


def _hit_from_result(item: dict[str, Any], *, dork: str, backend: str) -> dict[str, Any] | None:
    url = str(item.get("link") or item.get("href") or item.get("url") or "").strip()
    url = _unwrap_redirect(url)
    title_raw = str(item.get("title") or "").strip()
    snippet = str(item.get("body") or item.get("snippet") or item.get("description") or "")
    if not url or not url.startswith("http"):
        return None
    if any(m in url.casefold() for m in _AD_HOST_MARKERS):
        return None
    host = _host(url)
    if any(host.endswith(n) or host == n for n in _NOISE_HOSTS):
        return None
    # Prefer job-ish URLs; still keep careers pages
    path = (urlparse(url).path or "").casefold()
    jobish = any(
        x in path or x in host
        for x in (
            "/jobs",
            "/job/",
            "/careers",
            "/career",
            "greenhouse",
            "ashby",
            "lever",
            "workable",
            "smartrecruiters",
            "recruitee",
            "indeed.",
            "linkedin.com/jobs",
        )
    )
    if not jobish and "hiring" not in title_raw.casefold() and "job" not in title_raw.casefold():
        # Soft keep if site: was in dork targeting boards
        if "site:" not in dork.casefold():
            return None

    title = _guess_title(title_raw)
    company = _guess_company(title_raw, url)
    return {
        "title": title,
        "company": company,
        "url": url,
        "location": "",
        "description": snippet[:1500],
        "source": f"google_dork:{backend}",
        "portal": "google_dork",
        "approach": "google_dork",
        "dork": dork[:240],
        "workplace": "remote" if "remote" in (title_raw + snippet).casefold() else "unknown",
    }


def _search_google_cse(query: str, *, num: int = 8) -> list[dict[str, Any]]:
    key = (os.environ.get("GOOGLE_API_KEY") or "").strip()
    cx = (os.environ.get("GOOGLE_CSE_ID") or os.environ.get("GOOGLE_CX") or "").strip()
    if not key or not cx:
        return []
    url = "https://www.googleapis.com/customsearch/v1"
    params = {"key": key, "cx": cx, "q": query, "num": min(num, 10)}
    with httpx.Client(timeout=25.0) as client:
        r = client.get(url, params=params)
        r.raise_for_status()
        data = r.json()
    out = []
    for item in data.get("items") or []:
        out.append(
            {
                "title": item.get("title"),
                "link": item.get("link"),
                "snippet": item.get("snippet"),
            }
        )
    return out


def _search_serpapi(query: str, *, num: int = 8) -> list[dict[str, Any]]:
    key = (os.environ.get("SERPAPI_KEY") or "").strip()
    if not key:
        return []
    params = {
        "engine": "google",
        "q": query,
        "api_key": key,
        "num": num,
        "hl": "en",
    }
    with httpx.Client(timeout=30.0) as client:
        r = client.get("https://serpapi.com/search.json", params=params)
        r.raise_for_status()
        data = r.json()
    out = []
    for item in data.get("organic_results") or []:
        out.append(
            {
                "title": item.get("title"),
                "link": item.get("link"),
                "snippet": item.get("snippet"),
            }
        )
    return out


def _search_ddgs(query: str, *, num: int = 8) -> list[dict[str, Any]]:
    try:
        from ddgs import DDGS
    except ImportError:
        return []
    backends = [
        b.strip()
        for b in (os.environ.get("DDGS_BACKEND") or "bing,duckduckgo,yahoo,google").split(",")
        if b.strip()
    ]
    from agent.net_health import breaker, looks_like_network_error, online

    if not online():
        log.info("ddgs skipped: offline")
        return []
    last_err: Exception | None = None
    tried = 0
    for backend in backends:
        name = f"ddgs:{backend}"
        if not breaker.allow(name):
            continue  # paused after repeated failures
        tried += 1
        try:
            rows = list(
                DDGS().text(query, max_results=num, backend=backend, timelimit="m")
            )
            breaker.ok(name)
            if rows:
                return rows
        except Exception as exc:  # noqa: BLE001
            if "no results" in str(exc).lower():
                breaker.ok(name)  # an empty answer is not a broken backend
                continue
            last_err = exc
            log.debug("ddgs backend %s failed: %s", backend, exc)
            if looks_like_network_error(exc) and not online(cache_seconds=0):
                break  # the network is down, not the backend: don't blame it
            breaker.fail(name, exc)
            continue
    if last_err:
        log.warning("ddgs all backends failed: %s", last_err)
    elif not tried:
        log.info("ddgs skipped: every backend paused (cool-down)")
    return []


def search_dork(
    dork: str,
    *,
    num: int = 8,
    prefer: str | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Run one dork; return (raw results, backend_name)."""
    order = []
    prefer = (prefer or os.environ.get("GOOGLE_DORK_BACKEND") or "").strip().casefold()
    if prefer in ("cse", "google_cse", "google"):
        order = ["cse", "serpapi", "ddgs"]
    elif prefer in ("serpapi", "serp"):
        order = ["serpapi", "cse", "ddgs"]
    else:
        # Prefer keyed Google when configured, else ddgs
        if (os.environ.get("GOOGLE_API_KEY") and (os.environ.get("GOOGLE_CSE_ID") or os.environ.get("GOOGLE_CX"))):
            order = ["cse", "serpapi", "ddgs"]
        elif os.environ.get("SERPAPI_KEY"):
            order = ["serpapi", "cse", "ddgs"]
        else:
            order = ["ddgs", "cse", "serpapi"]

    for backend in order:
        try:
            if backend == "cse":
                rows = _search_google_cse(dork, num=num)
            elif backend == "serpapi":
                rows = _search_serpapi(dork, num=num)
            else:
                rows = _search_ddgs(dork, num=num)
            if rows:
                return rows, backend
        except Exception as exc:  # noqa: BLE001
            log.warning("google_dork backend %s error: %s", backend, exc)
    return [], "none"


def run_google_dork_search(
    *,
    dorks: list[str] | None = None,
    profile: Any | None = None,
    limit: int = 40,
    per_dork: int = 8,
    max_dorks: int = 6,
) -> dict[str, Any]:
    """Execute dorks and return normalized job hits + meta."""
    if not dorks:
        if profile is None:
            try:
                from agent.profile.loader import get_active_profile

                profile = get_active_profile(refresh=True)
            except Exception:  # noqa: BLE001
                profile = None
        dorks = build_dorks_from_profile(profile) if profile is not None else []
    dorks = [d for d in (dorks or []) if d.strip()][:max_dorks]
    if not dorks:
        return {
            "ok": False,
            "error": "no_dorks",
            "hits": [],
            "dorks": [],
            "backends": [],
        }

    hits: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    backends_used: list[str] = []
    errors: list[str] = []

    for dork in dorks:
        if len(hits) >= limit:
            break
        raw, backend = search_dork(dork, num=per_dork)
        if backend != "none" and backend not in backends_used:
            backends_used.append(backend)
        if not raw:
            errors.append(f"empty:{dork[:60]}")
            continue
        for item in raw:
            hit = _hit_from_result(item, dork=dork, backend=backend)
            if not hit:
                continue
            url = hit["url"].rstrip("/").casefold()
            if url in seen_urls:
                continue
            seen_urls.add(url)
            hits.append(hit)
            if len(hits) >= limit:
                break

    return {
        "ok": True,
        "hits": hits[:limit],
        "count": len(hits[:limit]),
        "dorks": dorks,
        "backends": backends_used,
        "errors": errors[:12],
    }
