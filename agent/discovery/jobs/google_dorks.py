"""Google-dork listing discovery from Looking-for / titles (any profession).

Builds ``site:`` queries (LinkedIn Jobs, Indeed, Greenhouse, Ashby, Lever, …)
and runs them via:
  1. SerpAPI (real Google results) when SERPAPI_KEY is set — only for the first
     SERPAPI_PER_RUN searches of a run and within a monthly budget
     (SERPAPI_MONTHLY_LIMIT, default 90), so the free allowance lasts the month
  2. Free multi-engine search via ``ddgs`` (Bing / DuckDuckGo / Yahoo) otherwise

(Google's own Custom Search JSON API is closed to new customers and shuts down on
2027-01-01, so it is not used.)

Hits are normalized to the same scrape-hit shape as JobSpy / freehire.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import date
from pathlib import Path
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

# Regional boards that block bots (Cloudflare / login) — reached only through public
# search results. Each region has its own hire-path wording.
_GULF = '"visa provided" OR "visa sponsorship" OR "employment visa" OR relocation OR remote'
_ASIA = 'remote OR "visa sponsorship" OR relocation OR "employment pass"'
_PK = "Karachi OR remote OR Pakistan"
_AUNZ = '"visa sponsorship" OR "sponsorship available" OR "482 visa" OR relocation'
_REGIONAL_TARGETS = (
    ("bayt.com", _GULF),
    ("gulftalent.com", _GULF),
    ("naukrigulf.com", _GULF),
    ("nodeflair.com", _ASIA),
    ("techinasia.com/jobs", _ASIA),
    ("rozee.pk", _PK),
    ("seek.com.au", _AUNZ),
    ("seek.co.nz", _AUNZ),
)
# Short form for the free engines (long OR chains time out there).
_SHORT_CLAUSE = {
    _MOBILITY: "remote",
    _GULF: "visa",
    _ASIA: "remote",
    _PK: "",
    _AUNZ: '"visa sponsorship"',
}
# Remote roles that hire by time zone / region including UTC+5 (Pakistan).
_TIMEZONE = '"APAC" OR "EMEA" OR "Asia timezone" OR "GMT+5" OR "UTC+5"'
_TIMEZONE_SHORT = "remote (APAC OR EMEA OR \"GMT+5\")"
_TZ_SITES = (
    "site:linkedin.com/jobs",
    "(site:boards.greenhouse.io OR site:jobs.lever.co OR site:jobs.ashbyhq.com)",
)
# Location implied by a regional board's host (search snippets rarely carry it).
_HOST_LOCATION = {
    "seek.com.au": "Australia",
    "seek.co.nz": "New Zealand",
    "rozee.pk": "Pakistan",
}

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


def _role_groups(profile: Any, size: int = 3) -> list[str]:
    """Quoted title groups: ("Full Stack Developer" OR "React Developer" OR ...).
    Target titles first; else the Looking-for list split on OR — never a bare
    unquoted OR-salad (Google reads 'Full Stack OR Frontend Engineer' wrongly)."""
    titles = [str(t).strip() for t in (getattr(profile, "target_titles", None) or []) if str(t).strip()]
    if not titles:
        looking = str(getattr(profile, "looking_for", "") or "")
        titles = [t.strip() for t in re.split(r"\s+OR\s+|\|", looking, flags=re.I) if t.strip()]
    titles = list(dict.fromkeys(titles))[:12]
    groups = []
    for i in range(0, len(titles), size):
        chunk = [f'"{t}"' if " " in t or any(c in t for c in ".-/") else t for t in titles[i : i + size]]
        groups.append("(" + " OR ".join(chunk) + ")" if len(chunk) > 1 else chunk[0])
    return groups


def build_dork_pool(profile: Any) -> list[str]:
    """Every target site x each title group, plus a careers-page search per group.
    Best first: the first title group on the big boards leads the list."""
    groups = _role_groups(profile)
    pool: list[str] = []
    for group in groups:
        for site in _SITE_TARGETS:
            pool.append(f"site:{site} {group} ({_MOBILITY})")
        pool.append(f'{group} ("we\'re hiring" OR "we are hiring" OR "join our team") ({_MOBILITY})')
    pool.extend(regional_dorks(groups))
    pool.extend(timezone_dorks(groups))
    return list(dict.fromkeys(pool))


def regional_dorks(groups: list[str]) -> list[str]:
    """Gulf / Asia / Pakistan / AU-NZ boards, best title group only (keeps the pool
    small enough that every region comes round within a day of rounds)."""
    if not groups:
        return []
    return [f"site:{site} {groups[0]} ({clause})" for site, clause in _REGIONAL_TARGETS]


def timezone_dorks(groups: list[str]) -> list[str]:
    """Remote roles hiring by time zone (APAC / EMEA / GMT+5) — first two title groups."""
    return [f"{site} {group} remote ({_TIMEZONE})" for group in groups[:2] for site in _TZ_SITES]


def pick_dorks(pool: list[str], cursor: int, n: int = 8) -> list[str]:
    """Rotate through the pool: each run takes the next ``n`` searches."""
    if not pool:
        return []
    start = (cursor * n) % len(pool)
    return (pool[start:] + pool[:start])[: min(n, len(pool))]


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


_NOT_A_COMPANY = re.compile(r"(?i)^(?:remote(?:\s+work)?|hybrid|on-?site|full[- ]time|contract|ref\b.*|linkedin|indeed|jobs?)\b")


def _company_from_url(url: str) -> str:
    """LinkedIn job links carry the company: /jobs/view/<title>-at-<company>-<id>."""
    m = re.search(r"/jobs/view/[^/?#]*?-at-([a-z0-9-]+?)-\d{6,}", url, re.I)
    if not m:
        return ""
    return m.group(1).replace("-", " ").strip().title()


def _guess_company(title: str, url: str) -> str:
    from_url = _company_from_url(url)
    if from_url:
        return from_url
    guess = _guess_company_from_title(title, url)
    return "" if _NOT_A_COMPANY.match(guess or "") else guess


def _guess_company_from_title(title: str, url: str) -> str:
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


# Search-result / category pages, not one job: "Web Developer Jobs in Karachi",
# "Remote Laravel Jobs in Singapore (81 Open Roles)", rozee /jsearch/ pages.
_LISTING_TITLE = re.compile(
    r"(?i)\bjobs\s+in\b|\(\d[\d,]*\+?\s+(?:open\s+)?(?:roles?|jobs?)\)|\blatest\b.*\bjobs\b|^\d[\d,]*\+?\s.*\bjobs\b"
)
_LISTING_PATH = re.compile(r"(?i)/jsearch/|/search/|/jobs/search|/jobs/?$")


def _listing_page(url: str, title: str) -> bool:
    parsed = urlparse(url)
    host = (parsed.hostname or "").casefold()
    path = parsed.path or ""
    if "linkedin.com" in host and "/jobs" in path and "/view/" not in path:
        return True
    return bool(_LISTING_PATH.search(path) or _LISTING_TITLE.search(title or ""))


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
    if host.startswith("in.linkedin.") or _listing_page(url, title_raw):
        return None  # India-hosted post (not a target market) or a list page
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
            "bayt.com",
            "gulftalent.com",
            "naukrigulf.com",
            "nodeflair.com",
            "rozee.pk",
            "seek.co",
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
        "location": next((loc for h, loc in _HOST_LOCATION.items() if host == h or host.endswith("." + h)), ""),
        "description": snippet[:1500],
        "source": f"google_dork:{backend}",
        "portal": "google_dork",
        "approach": "google_dork",
        "dork": dork[:240],
        "workplace": "remote" if "remote" in (title_raw + snippet).casefold() else "unknown",
    }


SERPAPI_PER_RUN = 2          # best searches of each run go to real Google results
SERPAPI_MONTHLY_DEFAULT = 90  # stay under a small free monthly allowance
PAUSE_BETWEEN_SEARCHES = 3.0  # seconds — free engines block bursts


def _setting(name: str) -> str:
    """Env var, else Streamlit Secrets, else .env (keys never live in code)."""
    val = (os.environ.get(name) or "").strip()
    if val:
        return val
    try:
        import streamlit as st

        val = str(st.secrets.get(name, "") or "").strip()
        if val:
            return val
    except Exception:  # noqa: BLE001
        pass
    try:
        env = Path(__file__).resolve().parents[3] / ".env"
        for line in env.read_text(encoding="utf-8").splitlines():
            k, sep, v = line.strip().partition("=")
            if sep and k.strip() == name:
                return v.strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def _usage_path() -> Path:
    from agent.profile.workspace import workspace_dir

    return workspace_dir() / "tmp" / "serpapi_usage.json"


def serpapi_left() -> int:
    """SerpAPI searches still allowed this month (0 when no key / used up)."""
    if not _setting("SERPAPI_KEY"):
        return 0
    try:
        limit = int(_setting("SERPAPI_MONTHLY_LIMIT") or SERPAPI_MONTHLY_DEFAULT)
    except ValueError:
        limit = SERPAPI_MONTHLY_DEFAULT
    month = date.today().strftime("%Y-%m")
    try:
        data = json.loads(_usage_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if data.get("month") != month:
        return limit
    if data.get("exhausted"):
        return 0
    return max(0, limit - int(data.get("used") or 0))


def _serpapi_count(*, exhausted: bool = False) -> None:
    month = date.today().strftime("%Y-%m")
    p = _usage_path()
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    if data.get("month") != month:
        data = {"month": month, "used": 0}
    data["used"] = int(data.get("used") or 0) + (0 if exhausted else 1)
    if exhausted:
        data["exhausted"] = True
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(data), encoding="utf-8")
    except OSError:
        pass


def _search_serpapi(query: str, *, num: int = 8) -> list[dict[str, Any]]:
    key = _setting("SERPAPI_KEY")
    if not key or serpapi_left() <= 0:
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
        if r.status_code in (401, 403, 429):
            _serpapi_count(exhausted=True)  # bad key or allowance used up: free search for the month
            raise RuntimeError(f"SerpAPI HTTP {r.status_code}")
        r.raise_for_status()
        data = r.json()
    _serpapi_count()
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


def _search_ddgs(query: str, *, num: int = 8, timelimit: str = "m") -> list[dict[str, Any]]:
    """Free web search. timelimit: d (past day), w, m (default) or y."""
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
                DDGS().text(query, max_results=num, backend=backend, timelimit=timelimit)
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


def free_engine_query(dork: str) -> str:
    """Free engines time out on long OR chains: keep site + titles, swap the long
    remote/visa clause for a single word (the quality gate checks remote/visa later)."""
    short = dork.replace(f"remote ({_TIMEZONE})", _TIMEZONE_SHORT)
    for clause, word in _SHORT_CLAUSE.items():
        short = short.replace(f"({clause})", word)
    return re.sub(r"\s+", " ", short).strip()


def search_dork(
    dork: str,
    *,
    num: int = 8,
    prefer: str | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Run one dork; return (raw results, backend_name).

    ``prefer="serpapi"`` tries real Google results first (budget permitting);
    otherwise the free engines only.
    """
    prefer = (prefer or "").strip().casefold()
    order = ["serpapi", "ddgs"] if prefer in ("serpapi", "serp") and serpapi_left() > 0 else ["ddgs"]

    for backend in order:
        try:
            if backend == "serpapi":
                rows = _search_serpapi(dork, num=num)
            else:
                rows = _search_ddgs(free_engine_query(dork), num=num)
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

    for i, dork in enumerate(dorks):
        if len(hits) >= limit:
            break
        if i:
            time.sleep(PAUSE_BETWEEN_SEARCHES)
        raw, backend = search_dork(dork, num=per_dork, prefer="serpapi" if i < SERPAPI_PER_RUN else None)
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
