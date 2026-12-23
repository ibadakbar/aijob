"""Find a lead's own website, and published emails on that website's domain.

Client leads often arrive with only a directory or news page (BetaList,
Product Hunt, YC, a funding article). Their contact pages belong to the
directory, not the startup, so the contact chain needs the company's real site
first. Order:

1. the saved ``company_website`` when it is a real company site
2. the directory's own "visit website" link (BetaList ``/visit`` redirect)
3. an outbound link on the listing / article page whose domain matches the name
4. a web search for the company, kept only when the domain matches the name
   and the homepage names the company

Also:

- ``is_foreign_email``: an address on a directory / job board / news domain
  (``x@remoteok.com``) is the platform's, never the client's
- ``search_domain_emails``: a web search for ``"@domain"``; only addresses on
  the company's own domain are kept (published, never guessed)
"""

from __future__ import annotations

import logging
import re
from typing import Any, Callable, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

log = logging.getLogger("opportunity_agent")

# Platforms whose pages list other companies. Their own addresses and hosts are
# never the client's.
DIRECTORY_HOSTS = (
    "remoteok.com", "remoteok.io", "ycombinator.com", "betalist.com", "producthunt.com",
    "arbeitnow.com", "techcrunch.com", "crunchbase.com", "tech.eu", "eu-startups.com",
    "sifted.eu", "wamda.com", "venturebeat.com", "businessinsider.", "forbes.com",
    "bloomberg.com", "reuters.com", "theverge.com", "wired.com", "medium.com",
    "freelancer.com", "upwork.com", "fiverr.com", "peopleperhour.com", "guru.com",
    "remotive.com", "weworkremotely.com", "wellfound.com", "angel.co", "indiehackers.com",
    "freelancermap.", "linkedin.com", "facebook.com", "twitter.com", "x.com",
    "instagram.com", "youtube.com", "tiktok.com", "github.com", "gitlab.com",
    "google.com", "gstatic.com", "googleapis.com", "googletagmanager.com", "goo.gl",
    "apple.com", "play.google.com", "cloudflare", "cdn.", "w3.org", "schema.org",
    "wikipedia.org", "linktr.ee", "calendly.com", "typeform.com", "bit.ly", "t.co",
    "glassdoor.", "indeed.", "adzuna.", "jooble.", "talent.com", "ziprecruiter.", "lever.co", "greenhouse.io", "ashbyhq.com", "workable.com",
    "teamtailor.com", "personio.", "recruitee.com", "smartrecruiters.com",
    "jsdelivr.net", "unpkg.com", "wp.com", "wordpress.org", "gravatar.com",
    "stripe.com", "intercom.io", "hubspot.com", "hsforms.", "mailchimp.com",
    "sentry.io", "segment.com", "hotjar.com", "vimeo.com", "openstreetmap.org",
)
_NAME_NOISE = {
    "inc", "ltd", "llc", "gmbh", "ag", "bv", "sa", "sas", "srl", "plc", "co", "corp",
    "company", "limited", "the", "labs", "lab", "technologies", "technology", "tech",
    "software", "group", "holdings", "studio", "studios", "app", "hq", "io", "ai",
    "and", "of", "pvt", "private", "pty",
}
_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120 Safari/537.36"
)
_TIMEOUT = 12


def _host(url: str) -> str:
    try:
        return (urlparse(url).hostname or "").lower().removeprefix("www.")
    except ValueError:
        return ""


def host_in(host: str, parts: tuple[str, ...] | list[str]) -> bool:
    """Match blocklist entries on domain boundaries, never as bare substrings.

    ``x.com`` matches x.com / mail.x.com but not dropbox.com; ``indeed.`` (trailing
    dot) matches any indeed.<tld>; ``cdn.`` matches a cdn.<...> host; an entry
    without a dot (``cloudflare``) matches a whole label containing it.
    """
    h = (host or "").lower().strip(".").removeprefix("www.")
    if not h:
        return False
    labels = h.split(".")
    for part in parts:
        p = part.lower()
        if p.endswith("."):
            stem = p[:-1]
            if stem in labels[:-1] or h.startswith(p):
                return True
        elif "." in p:
            if h == p or h.endswith("." + p):
                return True
        elif any(p in lab for lab in labels):
            return True
    return False


def is_directory_host(host_or_url: str) -> bool:
    h = _host(host_or_url) if "/" in (host_or_url or "") else (host_or_url or "").lower()
    return host_in(h, DIRECTORY_HOSTS)


def is_foreign_email(email: str) -> bool:
    """True when the address belongs to a platform (job board, directory, news site)."""
    dom = (email or "").rsplit("@", 1)[-1].lower()
    return bool(dom) and is_directory_host(dom)


def name_tokens(company: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", (company or "").lower())
    return [w for w in words if w not in _NAME_NOISE and len(w) >= 3]


def _label(host: str) -> str:
    """Registrable label: getverbiflow.com -> getverbiflow; shop.acme.co.uk -> acme."""
    parts = [p for p in host.split(".") if p]
    if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in ("co", "com", "org", "net", "ac", "gov"):
        return parts[-3]
    return parts[-2] if len(parts) >= 2 else (parts[0] if parts else "")


def domain_matches(host: str, company: str) -> bool:
    """Does the domain plausibly belong to this company name?"""
    label = re.sub(r"[^a-z0-9]", "", _label(host.lower()))
    toks = name_tokens(company)
    if not label or not toks:
        return False
    compact = "".join(toks)
    if compact and (compact in label or (len(label) >= 4 and label in compact)):
        return True
    first = toks[0]
    return len(first) >= 4 and first in label


def _fetch(url: str, *, timeout: int = _TIMEOUT, max_bytes: int = 400_000) -> tuple[str, str]:
    try:
        req = Request(url, headers={"User-Agent": _UA, "Accept": "text/html,*/*"})
        opener = build_opener()
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(max_bytes)
            cs = resp.headers.get_content_charset() or "utf-8"
            try:
                return str(resp.geturl() or url), raw.decode(cs, errors="replace")
            except LookupError:
                return str(resp.geturl() or url), raw.decode("utf-8", errors="replace")
    except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
        log.debug("website_finder fetch failed %s: %s", url, exc)
        return "", ""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:  # noqa: D401
        return None


def redirect_target(url: str, *, timeout: int = _TIMEOUT) -> str:
    """Location header of a redirect, without following it."""
    try:
        req = Request(url, headers={"User-Agent": _UA})
        build_opener(_NoRedirect).open(req, timeout=timeout)
    except HTTPError as exc:
        if exc.code in (301, 302, 303, 307, 308):
            return urljoin(url, exc.headers.get("Location") or "")
    except (URLError, TimeoutError, OSError, ValueError) as exc:
        log.debug("redirect_target failed %s: %s", url, exc)
    return ""


def homepage(url: str) -> str:
    try:
        p = urlparse(url)
    except ValueError:
        return ""
    if p.scheme not in ("http", "https") or not p.netloc:
        return ""
    return f"https://{p.netloc.lower()}"


def outbound_links(html: str, base: str) -> list[str]:
    out: list[str] = []
    for m in re.finditer(r'(?i)href=["\'](https?://[^"\'#\s]+)["\']', html or ""):
        u = m.group(1)
        if _host(u) and _host(u) != _host(base) and not is_directory_host(u):
            out.append(u)
    return out


def pick_company_link(html: str, base: str, company: str) -> str:
    """The first outbound link whose domain matches the company name."""
    for u in outbound_links(html, base):
        if domain_matches(_host(u), company):
            return homepage(u)
    return ""


def site_names_company(html: str, company: str) -> bool:
    """The homepage mentions the company (title or body), so the match is not a namesake."""
    toks = name_tokens(company)
    if not toks:
        return False
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", html or "")
    text = re.sub(r"<[^>]+>", " ", text).lower()
    compact = re.sub(r"[^a-z0-9]", "", text)
    return "".join(toks) in compact or all(t in text for t in toks[:2])


def valid_company_site(url: str) -> bool:
    h = _host(url)
    return bool(h) and "." in h and not is_directory_host(h)


SearchFn = Callable[..., list[dict[str, Any]]]


def _default_search() -> Optional[SearchFn]:
    try:
        from agent.discovery.jobs.google_dorks import _search_ddgs

        return _search_ddgs
    except Exception:  # noqa: BLE001
        return None


def find_website(
    company: str,
    source_url: str = "",
    current: str = "",
    *,
    allow_search: bool = True,
    search: Optional[SearchFn] = None,
    fetch: Callable[[str], tuple[str, str]] = _fetch,
) -> tuple[str, str]:
    """(homepage, how) for the company, or ("", reason)."""
    if current and valid_company_site(current):
        return homepage(current), "saved"
    src_host = _host(source_url)

    # BetaList: /startups/<slug>/visit redirects to the startup's site
    if src_host == "betalist.com":
        m = re.match(r"^(https?://(?:www\.)?betalist\.com/startups/[^/?#]+)", source_url)
        if m:
            target = redirect_target(m.group(1) + "/visit")
            if target and valid_company_site(target):
                return homepage(target), "betalist_visit"

    # Listing / article page: an outbound link whose domain matches the name
    if source_url.startswith("http") and src_host and src_host != "producthunt.com":
        final, html = fetch(source_url)
        if html:
            link = pick_company_link(html, final or source_url, company)
            if link:
                return link, "listing_link"

    if not allow_search or not name_tokens(company):
        return "", "not_found"
    search = search or _default_search()
    if search is None:
        return "", "no_search"
    seen: set[str] = set()
    for query in (f'"{company}" official website', f"{company} startup"):
        try:
            rows = search(query, num=8, timelimit=None) or []
        except Exception as exc:  # noqa: BLE001
            log.debug("website search failed %s: %s", query, exc)
            rows = []
        # A site whose domain differs from the name (product on a parent company's
        # site) still counts when 2+ of its results are titled with the name
        compact = "".join(name_tokens(company))
        titled: dict[str, int] = {}
        for row in rows:
            url = str(row.get("href") or row.get("url") or row.get("link") or "")
            title = re.sub(r"[^a-z0-9]", "", str(row.get("title") or "").lower())
            if compact and compact in title:
                titled[_host(url)] = titled.get(_host(url), 0) + 1
        for row in rows:
            url = str(row.get("href") or row.get("url") or row.get("link") or "")
            h = _host(url)
            if not h or h in seen or not valid_company_site(url):
                continue
            if not (domain_matches(h, company) or titled.get(h, 0) >= 2):
                continue
            seen.add(h)
            home = homepage(url)
            final, html = fetch(home)
            if html and site_names_company(html, company):
                return homepage(final or home), "search"
    return "", "not_found"


def search_domain_emails(
    domain: str,
    company: str = "",
    *,
    search: Optional[SearchFn] = None,
) -> list[str]:
    """Emails on ``domain`` that a web search shows published somewhere."""
    domain = (domain or "").lower().removeprefix("www.")
    if not domain or is_directory_host(domain):
        return []
    search = search or _default_search()
    if search is None:
        return []
    rx = re.compile(r"[A-Za-z0-9._%+-]+@(?:[A-Za-z0-9-]+\.)*" + re.escape(domain) + r"\b", re.I)
    found: list[str] = []
    queries = [f'"@{domain}"']
    if company:
        queries.append(f'"{company}" contact email "{domain}"')
    for q in queries:
        try:
            rows = search(q, num=10, timelimit=None) or []
        except Exception as exc:  # noqa: BLE001
            log.debug("email search failed %s: %s", q, exc)
            continue
        for row in rows:
            blob = " ".join(str(row.get(k) or "") for k in ("title", "body", "snippet", "href"))
            for m in rx.finditer(blob):
                e = m.group(0).lower().rstrip(".")
                if e not in found:
                    found.append(e)
        if found:
            break
    return found
