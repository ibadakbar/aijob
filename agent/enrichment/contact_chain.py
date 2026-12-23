"""Public contact-chain enricher.

Chain (published only — never invent emails/phones):
  listing / company URL → homepage → /contact /about /team /careers pages
  → extract literal email, phone, WhatsApp from HTML
  → if a contact name is known, prefer mailto near that name

Does not log into LinkedIn, guess name@company.com, or scrape private pages.
"""

from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from html import unescape
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

from agent.activity_log import found_contact, reading
from agent.enrichment.website_finder import (
    find_website,
    host_in,
    is_directory_host,
    is_foreign_email,
    pick_company_link,
    search_domain_emails,
    valid_company_site,
)
from agent.models.opportunity import OpportunityRecord, now_iso
from agent.quality.contact_ladder import (
    extract_published_phone,
    extract_published_whatsapp,
    is_valid_email_format,
    normalize_whatsapp,
)
from agent.scoring.scores import score_opportunity
from agent.storage.excel_store import ExcelStore

log = logging.getLogger("opportunity_agent")

_UA = (
    "Mozilla/5.0 (compatible; OpportunityAgent/1.0; +https://localhost; "
    "public-contact-enrichment)"
)
_TIMEOUT = 12
_MAX_BYTES = 400_000
_CONTACT_PATHS = (
    "/contact",
    "/contact-us",
    "/contacts",
    "/about",
    "/about-us",
    "/team",
    "/our-team",
    "/people",
    "/company",
    "/careers",
    "/jobs",
    "/hire",
    "/hiring",
    "/impressum",
    "/legal",
    "/support",
)
_SKIP_HOST_PARTS = (
    "linkedin.com",
    "facebook.com",
    "twitter.com",
    "x.com",
    "instagram.com",
    "youtube.com",
    "google.com",
    "github.com",
    "glassdoor.",
    "indeed.",
    "lever.co",
    "greenhouse.io",
    "ashbyhq.com",
    "workable.com",
    "freehire.me",
    "remotive.com",
    "weworkremotely.com",
    "jobleads.",
    "whatjobs.",
    "upwork.com",
    "freelancer.com",
    "fiverr.com",
    "zeerk.com",
    "peopleperhour.com",
    "contra.com",
    "craigslist.",
    "reddit.com",
    "indiehackers.com",
    "producthunt.com",
    "guru.com",
    "remoteok.com",
    "remoteok.io",
    "arbeitnow.com",
    "betalist.com",
    "gstatic.com",
    "googleapis.com",
    "sifted.eu",
    "wamda.com",
    # news sites (funding articles) — their own contact pages are not the startup's
    "techcrunch.com",
    "crunchbase.com",
    "tech.eu",
    "eu-startups.com",
)

_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])"
    r"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,24})"
    r"(?![A-Za-z0-9._%+-])"
)
_FAKE_LOCAL = {
    "example",
    "email",
    "name",
    "user",
    "test",
    "noreply",
    "no-reply",
    "donotreply",
    "do-not-reply",
    "privacy",
    "webmaster",
    "legal",
    "press",
    "unsubscribe",
    "reasonableaccommodations",
    "accommodations",
    "eeo",
    "compliance",
}
# Inboxes for privacy / legal / security / abuse requests: never a sales or hiring contact
_NOT_FOR_OUTREACH = re.compile(
    r"(privacy|gdpr|dpo\b|^dpo|datenschutz|dataprotection|data-protection|legal|abuse|security|"
    r"supportability|unsubscribe|bounce|mailer-daemon|postmaster|compliance|whistle|dmca|copyright)"
)
_FAKE_DOMAINS = {
    "example.com",
    "example.org",
    "sentry.io",
    "wixpress.com",
    "googleapis.com",
    "schema.org",
    "email.com",
    "domain.com",
    "company.com",
}


_TRIED_PATH = Path(__file__).resolve().parents[2] / "logs" / "enrichment_tried.json"
_RETRY_DAYS = 14


def _load_tried() -> dict[str, str]:
    try:
        return json.loads(_TRIED_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _save_tried(tried: dict[str, str]) -> None:
    try:
        _TRIED_PATH.parent.mkdir(parents=True, exist_ok=True)
        _TRIED_PATH.write_text(json.dumps(tried, indent=0), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _recently_tried(tried: dict[str, str], rid: str) -> bool:
    ts = tried.get(rid)
    if not ts:
        return False
    try:
        return datetime.fromisoformat(ts) > datetime.now() - timedelta(days=_RETRY_DAYS)
    except ValueError:
        return False


def _decode_cfemail(hexstr: str) -> str:
    """Decode Cloudflare email protection (data-cfemail / /cdn-cgi/l/email-protection#...)."""
    try:
        raw = bytes.fromhex(hexstr)
        key = raw[0]
        return bytes(b ^ key for b in raw[1:]).decode("utf-8", errors="ignore")
    except (ValueError, IndexError):
        return ""


def _deobfuscate(raw: str) -> str:
    """Return extra plain text with hidden published emails decoded.

    Only decodes what the page literally publishes (Cloudflare-protected addresses and
    'name [at] domain [dot] com' style text). Never guesses.
    """
    extras: list[str] = []
    for m in re.finditer(r'(?i)data-cfemail=["\']([0-9a-f]{6,})["\']', raw or ""):
        e = _decode_cfemail(m.group(1))
        if e:
            extras.append(e)
    for m in re.finditer(r"(?i)/cdn-cgi/l/email-protection#([0-9a-f]{6,})", raw or ""):
        e = _decode_cfemail(m.group(1))
        if e:
            extras.append(e)
    text = re.sub(r"(?is)<[^>]+>", " ", raw or "")
    text = unescape(text)
    for m in re.finditer(
        r"([A-Za-z0-9._%+\-]+)\s*(?:\[\s*at\s*\]|\(\s*at\s*\)|\{\s*at\s*\})\s*"
        r"([A-Za-z0-9\-]+(?:(?:\s*(?:\[\s*dot\s*\]|\(\s*dot\s*\)|\{\s*dot\s*\})\s*|\.)[A-Za-z0-9\-]+)+)",
        text,
        re.I,
    ):
        dom = re.sub(r"\s*(?:\[\s*dot\s*\]|\(\s*dot\s*\)|\{\s*dot\s*\})\s*", ".", m.group(2), flags=re.I)
        dom = re.sub(r"\s+", "", dom)
        extras.append(f"{m.group(1)}@{dom}")
    return " ".join(extras)


_ROLE = (
    r"(?:Co-?\s?)?Founder(?:\s*(?:&|and|/)\s*(?:CEO|CTO|Chief Executive Officer))?|CEO|CTO|"
    r"Chief Executive Officer|Chief Technology Officer|Managing Director|Owner|"
    r"Head of (?:Engineering|Product|Technology)|VP,? (?:of )?Engineering"
)
_NAME = r"[A-Z][a-z]+(?:[-'’][A-Z][a-z]+)?(?:\s+(?:[A-Z][a-z]+|[A-Z][a-z]?[-'’][A-Z][a-z]+)(?:[-'’][A-Z][a-z]+)?){1,2}"
_PERSON_AFTER = re.compile(rf"(?<![A-Za-z])({_NAME})\s*(?:[,|–—:-]\s*|\s)(?:our\s+|the\s+)?({_ROLE})\b")
_PERSON_BEFORE = re.compile(rf"\b({_ROLE})\s*(?:[,|–—:-]|\s)\s*({_NAME})(?![a-z])")
_NOT_NAME = re.compile(
    r"(?i)\b(our|team|meet|about|contact|read|more|privacy|policy|terms|cookie|learn|join|careers?|"
    r"get|start|book|demo|home|blog|news|press|company|services?|products?|pricing|story|message|letter|"
    r"from|the|and|with|for|by|founded|founding|sign|log|view|all)\b"
)
_ROLE_RANK = (("founder", 0), ("ceo", 0), ("chief executive", 0), ("cto", 1), ("chief technology", 1),
              ("owner", 1), ("managing director", 2), ("head of", 3), ("vp", 3))


def find_person(text: str) -> tuple[str, str]:
    """('Jane Doe', 'Co-Founder & CEO') published on a team/about page, else ('', '')."""
    best: tuple[int, str, str] | None = None
    for pat, name_first in ((_PERSON_AFTER, True), (_PERSON_BEFORE, False)):
        for m in pat.finditer(text or ""):
            name, role = (m.group(1), m.group(2)) if name_first else (m.group(2), m.group(1))
            name = re.sub(r"\s+", " ", name).strip()
            if _NOT_NAME.search(name) or len(name) > 40:
                continue
            low = role.casefold()
            rank = next((r for k, r in _ROLE_RANK if k in low), 5)
            if best is None or rank < best[0]:
                best = (rank, name, re.sub(r"\s+", " ", role).strip())
    return (best[1], best[2]) if best else ("", "")


def _ld_people(raw: str) -> list[str]:
    """schema.org Person entries (name + jobTitle) as plain 'Name, Title' text."""
    out = []
    for m in re.finditer(r'(?is)<script[^>]*application/ld\+json[^>]*>(.*?)</script>', raw or ""):
        try:
            data = json.loads(m.group(1))
        except ValueError:
            continue
        stack = [data]
        while stack:
            node = stack.pop()
            if isinstance(node, list):
                stack.extend(node)
            elif isinstance(node, dict):
                if node.get("@type") == "Person" and node.get("name") and node.get("jobTitle"):
                    out.append(f"{node['name']}, {node['jobTitle']}")
                stack.extend(v for v in node.values() if isinstance(v, (dict, list)))
    return out


def _strip_html(html: str) -> str:
    raw = html or ""
    # Pull mailto/tel/wa links out of attributes BEFORE tag strip (otherwise lost)
    extras: list[str] = []
    for m in re.finditer(r"(?i)mailto:([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,24})", raw):
        extras.append(m.group(1))
    for m in re.finditer(r"(?i)tel:([+\d][\d\-().\s]{6,})", raw):
        extras.append(m.group(1))
    for m in re.finditer(
        r"(?i)(?:https?://)?(?:wa\.me/|api\.whatsapp\.com/send\?phone=)(\+?[\d]+)",
        raw,
    ):
        extras.append(m.group(0))
    text = re.sub(r"(?is)<script[^>]*>.*?</script>", " ", raw)
    text = re.sub(r"(?is)<style[^>]*>.*?</style>", " ", text)
    text = re.sub(r"(?is)<!--.*?-->", " ", text)
    text = re.sub(r"(?is)<[^>]+>", " ", text)
    text = unescape(text)
    hidden = _deobfuscate(raw)
    if hidden:
        extras.append(hidden)
    extras.extend(f". {p} ." for p in _ld_people(raw))
    if extras:
        text = text + " " + " ".join(extras)
    return re.sub(r"\s+", " ", text).strip()


def _fetch(url: str, *, timeout: int = _TIMEOUT, company: str = "", page: str = "") -> tuple[str, str]:
    """Return (final_url, html_text) or ("", "")."""
    url = (url or "").strip()
    if not url.startswith(("http://", "https://")):
        return "", ""
    reading(url, company=company, page=page)
    try:
        req = Request(url, headers={"User-Agent": _UA, "Accept": "text/html,*/*"})
        with urlopen(req, timeout=timeout) as resp:
            final = str(resp.geturl() or url)
            raw = resp.read(_MAX_BYTES)
            charset = "utf-8"
            ctype = (resp.headers.get_content_charset() or "").strip()
            if ctype:
                charset = ctype
            try:
                html = raw.decode(charset, errors="replace")
            except LookupError:
                html = raw.decode("utf-8", errors="replace")
            return final, html
    except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
        log.debug("fetch failed %s: %s", url, exc)
        return "", ""


def _host_ok(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    if not host:
        return False
    return not host_in(host, _SKIP_HOST_PARTS)


def _homepage(url: str) -> str:
    try:
        p = urlparse(url)
        if not p.scheme or not p.netloc:
            return ""
        return f"{p.scheme}://{p.netloc}/"
    except ValueError:
        return ""


def _same_host(a: str, b: str) -> bool:
    try:
        return (urlparse(a).hostname or "").lower() == (urlparse(b).hostname or "").lower()
    except ValueError:
        return False


def _clean_email(email: str) -> str:
    e = (email or "").strip().lower().rstrip(".,;:)")
    # JSON-escaped markup glued to the address: "\u003ehelp@x.com" -> "help@x.com"
    e = re.sub(r"^(?:\\?u00[0-9a-f]{2})+", "", e)
    if not e or not is_valid_email_format(e):
        return ""
    local, _, domain = e.partition("@")
    if local.split("+")[0] in _FAKE_LOCAL or _NOT_FOR_OUTREACH.search(local):
        return ""
    if domain in _FAKE_DOMAINS or domain.endswith(".example"):
        return ""
    if domain.endswith((".png", ".jpg", ".gif", ".svg", ".webp", ".css", ".js")):
        return ""
    from job_scraper.engine.email_quality import is_junk_email

    if is_junk_email(e):
        return ""  # error-tracker DSN, bounce address, hash-like local part, ...
    return e


def _emails_from_text(text: str) -> list[str]:
    out: list[str] = []
    for m in _EMAIL_RE.finditer(text or ""):
        e = _clean_email(m.group(1))
        if e and e not in out:
            out.append(e)
    return out


def _prefer_email_near_name(text: str, name: str, emails: list[str]) -> str:
    """If contact name appears near a mailto/email on a team page, prefer that."""
    if not name or not emails:
        return emails[0] if emails else ""
    parts = [p for p in re.split(r"\s+", name.strip()) if len(p) >= 2]
    if not parts:
        return emails[0]
    # Window search around name
    for m in re.finditer(re.escape(parts[0]), text, re.I):
        start = max(0, m.start() - 120)
        end = min(len(text), m.end() + 200)
        window = text[start:end]
        if len(parts) > 1 and parts[-1].casefold() not in window.casefold():
            continue
        near = _emails_from_text(window)
        for e in near:
            if e in emails:
                return e
    # Name local-part match only if email literally on page (already in emails)
    first = parts[0].casefold()
    for e in emails:
        local = e.split("@", 1)[0].casefold()
        if first in local:
            return e
    return emails[0]


def _candidate_urls(rec: OpportunityRecord) -> list[str]:
    seeds: list[str] = []
    for raw in (
        rec.company_website,
        rec.source_url,
    ):
        u = (raw or "").strip()
        if u.startswith("http") and _host_ok(u):
            seeds.append(u)
    # URLs embedded in description/evidence
    blob = f"{rec.description or ''} {rec.evidence or ''}"
    for m in re.finditer(r"https?://[^\s<>\"']+", blob):
        u = m.group(0).rstrip(").,;]'\"")
        if _host_ok(u):
            seeds.append(u)
    # Dedupe preserving order
    out: list[str] = []
    seen: set[str] = set()
    for u in seeds:
        key = u.rstrip("/").casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(u)
    return out


_LINK_PRIORITY = (
    ("contact", 0),
    ("get-in-touch", 0),
    ("getintouch", 0),
    ("kontakt", 0),
    ("impressum", 0),
    ("imprint", 0),
    ("mentions-legales", 1),
    ("legal-notice", 1),
    ("legal", 2),
    ("privacy", 3),
    ("datenschutz", 3),
    ("terms", 5),
    ("team", 2),
    ("people", 2),
    ("about", 3),
    ("company", 3),
    ("career", 4),
    ("hire", 4),
    ("support", 5),
    ("job", 5),
)
# Fallback guesses, best first (only used after the site's own links)
_LEGAL_PATH = re.compile(
    r"(?i)(privacy|datenschutz|terms|legal|cookie|gdpr|dsgvo|agb|conditions|policy|disclaimer)"
)

_GUESS_PATHS = (
    "/contact", "/impressum", "/imprint", "/about", "/team", "/contact-us", "/about-us",
    "/legal", "/privacy", "/privacy-policy", "/datenschutz", "/terms", "/company",
)


def _contact_page_urls(home: str, html: str, *, limit: int = 6) -> list[str]:
    """Pages most likely to publish a contact. The site's own links come first."""
    ranked: list[tuple[int, int, str]] = []
    order = 0
    for m in re.finditer(r'(?is)<a\b[^>]*?href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', html or ""):
        href = m.group(1).strip()
        label = re.sub(r"(?is)<[^>]+>", " ", m.group(2)).casefold()
        if href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        full = urljoin(home, href).split("#")[0]
        if not _same_host(home, full):
            continue
        path = (urlparse(full).path or "").casefold()
        if any(x in path for x in ("/login", "/signin", "/signup", "/auth", "/blog", "/news")):
            continue
        hay = path + " " + label
        best = None
        for key, prio in _LINK_PRIORITY:
            if key in hay:
                best = prio if best is None else min(best, prio)
        if best is None:
            continue
        order += 1
        ranked.append((best, order, full))
    ranked.sort()
    found = [u for _p, _o, u in ranked]
    for path in _GUESS_PATHS:
        found.append(urljoin(home, path))
    out: list[str] = []
    seen: set[str] = set()
    for u in found:
        key = u.rstrip("/").casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(u)
        if len(out) >= limit:
            break
    return out


def clear_foreign_contacts(rec: OpportunityRecord) -> list[str]:
    """Drop a platform's own email / a directory or CDN host saved as the company's."""
    fixed: list[str] = []
    if rec.contact_email and is_foreign_email(rec.contact_email):
        fixed.append(f"email {rec.contact_email}")
        rec.contact_email = ""
        rec.email_status = ""
    if rec.company_website and not valid_company_site(rec.company_website):
        fixed.append(f"website {rec.company_website}")
        rec.company_website = ""
    return fixed


def enrich_record_contact_chain(
    rec: OpportunityRecord,
    *,
    max_pages: int = 6,
    timeout: int = _TIMEOUT,
    allow_search: bool = False,
) -> dict[str, Any]:
    """Mutate ``rec`` with published contacts found via public page chain.

    ``allow_search``: when the company's site is unknown, or the site shows no
    email, look it up with a web search (domain must match the name; only
    addresses on the company's own domain are kept).
    """
    cleared = clear_foreign_contacts(rec)
    before = {
        "email": rec.contact_email or "",
        "phone": getattr(rec, "contact_phone", "") or "",
        "whatsapp": getattr(rec, "contact_whatsapp", "") or "",
        "linkedin": rec.linkedin_url or "",
    }
    # Skip if already has strong contact
    if rec.contact_email and (before["phone"] or before["whatsapp"]):
        return {"ok": True, "skipped": True, "reason": "already_has_contacts", "pages": 0}

    # The company's own site first: a directory / news page lists other people's contacts
    site_how = ""
    if not rec.company_website and (rec.company or "").strip():
        site, site_how = find_website(
            rec.company or "", rec.source_url or "", allow_search=allow_search
        )
        if site:
            rec.company_website = site
        else:
            site_how = ""

    seeds = _candidate_urls(rec)
    # Founder / client's own published emails: GitHub, HN/Reddit bios, Product Hunt,
    # Indie Hackers, newsletter about pages (see founder_sources.py)
    try:
        from agent.enrichment.founder_sources import gather as _gather_founder

        founder = _gather_founder(rec, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        log.debug("founder sources failed: %s", exc)
        founder = {"emails": [], "seeds": [], "texts": [], "urls": []}
    for s in founder.get("seeds") or []:
        if s not in seeds:
            seeds.append(s)
    if not seeds and not founder.get("emails"):
        return {"ok": True, "skipped": True, "reason": "no_public_url", "pages": 0,
                "changed": bool(cleared)}

    pages_fetched = 0
    all_text: list[str] = []
    phone_texts: list[str] = []  # the company's own pages, minus privacy / legal / terms
    chain_urls: list[str] = []
    home = ""

    # If seed is a directory (YC etc.), pull the real company website first
    expanded: list[str] = []
    company = rec.company or ""
    for seed in seeds[:3]:
        host = (urlparse(seed).hostname or "").lower()
        if "ycombinator.com" in host:
            _f, html = _fetch(seed, timeout=timeout, company=company, page="yc")
            if html:
                pages_fetched += 1
                chain_urls.append(_f or seed)
                all_text.append(_strip_html(html))
                named_link = pick_company_link(html, seed, company)
                if named_link:
                    expanded.append(named_link)
                    if not rec.company_website:
                        rec.company_website = named_link
                    continue
                for m in re.finditer(
                    r'(?i)href=["\'](https?://(?!(?:www\.)?ycombinator\.com|bookface-static)[^"\']+)["\']',
                    html,
                ):
                    cand = m.group(1).split("?")[0].rstrip("/")
                    low = cand.casefold()
                    if any(
                        x in low
                        for x in (
                            "linkedin.com",
                            "twitter.com",
                            "facebook.com",
                            "github.com",
                            ".ico",
                            ".png",
                            ".svg",
                            ".jpg",
                            "googleapis.com",
                            "cloudflare",
                        )
                    ):
                        continue
                    if not _host_ok(cand) or is_directory_host(cand):
                        continue
                    home_c = _homepage(cand)
                    if not home_c:
                        continue
                    expanded.append(home_c)
                    if not rec.company_website:
                        rec.company_website = home_c.rstrip("/")
                    break
            continue
        expanded.append(seed)
    if not expanded:
        expanded = [s for s in seeds if _host_ok(s)][:2]

    for seed in expanded[:2]:
        final, html = _fetch(seed, timeout=timeout, company=company, page="home")
        if not html:
            continue
        pages_fetched += 1
        chain_urls.append(final or seed)
        all_text.append(_strip_html(html))
        phone_texts.append(all_text[-1])
        home = _homepage(final or seed)
        if home and not rec.company_website:
            rec.company_website = home.rstrip("/")
        # Follow contact/about/team on same host
        for page in _contact_page_urls(home or seed, html, limit=max_pages):
            if pages_fetched >= max_pages:
                break
            if page.rstrip("/").casefold() in {u.rstrip("/").casefold() for u in chain_urls}:
                continue
            f2, h2 = _fetch(page, timeout=timeout, company=company, page="contact-chain")
            if not h2:
                continue
            pages_fetched += 1
            chain_urls.append(f2 or page)
            all_text.append(_strip_html(h2))
            if not _LEGAL_PATH.search(urlparse(f2 or page).path or ""):
                phone_texts.append(all_text[-1])
            time.sleep(0.35)  # polite
        if pages_fetched >= 2:
            break

    all_text.extend(founder.get("texts") or [])
    phone_texts.extend(founder.get("texts") or [])
    chain_urls.extend(u for u in (founder.get("urls") or []) if u)
    if not all_text and not founder.get("emails"):
        return {"ok": True, "skipped": False, "reason": "fetch_empty", "pages": 0,
                "changed": bool(cleared or site_how)}

    blob = "\n".join(all_text)
    emails = _emails_from_text(blob)
    for fe, _where in founder.get("emails") or []:
        if fe not in emails:
            emails.append(fe)
    # A job board's / directory's / news site's own address is never the client's
    emails = [e for e in emails if not is_foreign_email(e)]
    # Site shows no address: look for one published elsewhere on the company's own domain
    searched = False
    if not emails and allow_search and rec.company_website:
        site_dom = (urlparse(rec.company_website).hostname or "").lower().removeprefix("www.")
        emails = [e for e in (_clean_email(x) for x in search_domain_emails(site_dom, rec.company or "")) if e]
        searched = bool(emails)
        if searched:
            chain_urls.append(f"web search @{site_dom}")
    # Privacy / terms pages quote regulators' and processors' numbers: never the client's phone
    phone = extract_published_phone("\n".join(t for t in phone_texts if t)) if phone_texts else ""
    wa = extract_published_whatsapp(blob)
    if not wa and phone and re.search(r"(?i)whats?\s*app", blob):
        wa = normalize_whatsapp(phone)

    # Named decision-maker from team/about pages (published name + title only)
    person_found = False
    if not (rec.contact_name or "").strip():
        pname, prole = find_person(blob)
        if pname:
            rec.contact_name = pname
            if not (rec.contact_position or "").strip():
                rec.contact_position = prole
            person_found = True

    # Drop addresses whose domain has no mail server (they would bounce)
    if emails:
        from agent.quality.contact_ladder import mx_present

        checked: dict[str, bool | None] = {}
        kept_emails = []
        for e in emails:
            dom = e.split("@", 1)[1].lower()
            if dom not in checked:
                checked[dom] = mx_present(dom)
            if checked[dom] is not False:
                kept_emails.append(e)
        emails = kept_emails

    email = ""
    named = False
    if emails and (rec.contact_name or "").strip():
        picked = _prefer_email_near_name(blob, rec.contact_name or "", emails)
        first = (rec.contact_name or "").split()[0].casefold() if rec.contact_name else ""
        if picked and first and first in picked.split("@", 1)[0].casefold():
            email = picked
            named = True
    if not named:
        # Prefer a real person (firstname@ / first.last@) over a shared inbox, then hiring boxes
        generic = {"info", "contact", "hello", "support", "sales", "office", "admin", "team", "mail", "help"}
        hiring = {"careers", "jobs", "hiring", "join", "talent", "people", "founders", "hr", "recruiting"}
        person = [e for e in emails if e.split("@", 1)[0].lower().split("+")[0] not in generic | hiring]
        hire = [e for e in emails if e.split("@", 1)[0].lower().split("+")[0] in hiring]
        gen = [e for e in emails if e.split("@", 1)[0].lower().split("+")[0] in generic]
        # keep addresses on the company's own domain ahead of third-party ones
        site = (urlparse(home).hostname or "").lower().removeprefix("www.") if home else ""
        def _own(lst):
            own = [e for e in lst if site and e.split("@", 1)[1].endswith(site)]
            return own or lst
        for bucket in (_own(person), _own(hire), _own(gen)):
            if bucket:
                email = bucket[0]
                break

    changed = person_found or bool(cleared) or bool(site_how)
    if email and not rec.contact_email:
        rec.contact_email = email
        rec.email_status = "PUBLIC_UNVERIFIED"
        changed = True
    if phone and not getattr(rec, "contact_phone", ""):
        rec.contact_phone = phone
        changed = True
    if wa and not getattr(rec, "contact_whatsapp", ""):
        rec.contact_whatsapp = wa
        changed = True

    # LinkedIn /in/ published on pages
    if not rec.linkedin_url:
        m = re.search(r"https?://(?:www\.)?linkedin\.com/in/[A-Za-z0-9\-_%]+/?", blob, re.I)
        if m:
            rec.linkedin_url = m.group(0).rstrip("/")
            changed = True

    if changed:
        found_contact(
            company=company,
            email=rec.contact_email or "",
            phone=getattr(rec, "contact_phone", "") or "",
            whatsapp=getattr(rec, "contact_whatsapp", "") or "",
        )
        note = "contact_chain=" + ",".join(chain_urls[:4])
        if site_how:
            note += f"; website_via={site_how}"
        if cleared:
            note += "; cleared=" + ",".join(cleared)
        if rec.evidence:
            if "contact_chain=" not in rec.evidence:
                rec.evidence = f"{rec.evidence} | {note}"[:800]
        else:
            rec.evidence = note[:800]
        rec.last_verified = date.today().isoformat()
        score_opportunity(rec)

    return {
        "ok": True,
        "skipped": False,
        "changed": changed,
        "pages": pages_fetched,
        "urls": chain_urls[:8],
        "email": rec.contact_email or "",
        "phone": getattr(rec, "contact_phone", "") or "",
        "whatsapp": getattr(rec, "contact_whatsapp", "") or "",
        "before": before,
    }


_CLIENT_TYPES = ("client", "founder", "agency", "company")


def run_contact_chain_enrichment(
    store: ExcelStore | None = None,
    *,
    limit: int = 25,
    only_missing: bool = True,
    workers: int = 6,
    types: tuple[str, ...] = ("client", "job", "contract", "founder", "agency", "recruiter", "company"),
    linkedin_lookups: int = 8,
    client_limit: int = 30,
    search_budget: int = 15,
) -> dict[str, Any]:
    """Enrich Excel rows missing email/phone via public page chain.

    ``client_limit`` rows of each run are reserved for client-side leads (they
    are the ones messaged by email); ``search_budget`` of those may use a web
    search to find the company's site or an address on its domain.
    """
    store = store or ExcelStore()
    store.ensure_workbook()
    rows = store.load_all_opportunities()
    tried = _load_tried()
    ranked: list[tuple[int, OpportunityRecord]] = []
    for r in rows:
        otype = (r.opportunity_type or "").lower()
        if otype not in types:
            continue
        if (r.status or "").lower() in ("expired", "closed", "rejected", "withdrawn"):
            continue
        has_email = bool(r.contact_email) and not is_foreign_email(r.contact_email)
        has_phone = bool(getattr(r, "contact_phone", ""))
        has_wa = bool(getattr(r, "contact_whatsapp", ""))
        if only_missing and has_email:
            continue
        if _recently_tried(tried, r.id):
            continue
        seeds = _candidate_urls(r)
        client_side = otype in _CLIENT_TYPES
        if not seeds and not (client_side and (r.company or "").strip()):
            continue
        score = 0
        if r.company_website and _host_ok(r.company_website):
            score += 3
        if r.contact_name:
            score += 1
        if not has_email:
            score += 2
        # Best jobs first: a contact on a Strong apply row is worth the most
        score += {"A": 4, "B": 2}.get((r.grade or "").strip(), 0)
        ranked.append((score, r))
    ranked.sort(key=lambda x: x[0], reverse=True)
    clients = [r for _s, r in ranked if (r.opportunity_type or "").lower() in _CLIENT_TYPES]
    reserved = clients[: max(0, min(client_limit, limit))]
    taken = {id(r) for r in reserved}
    candidates = reserved + [r for _s, r in ranked if id(r) not in taken][: max(0, limit - len(reserved))]
    may_search = {id(r) for r in reserved[: max(0, search_budget)]}

    enriched = 0
    changed_rows: list[OpportunityRecord] = []
    details: list[dict[str, Any]] = []
    # Different companies are different hosts, so crawl several at once (about 6x faster).
    # Each record is only touched by its own worker; results are merged here, single-threaded.
    def _work(rec: OpportunityRecord) -> tuple[OpportunityRecord, dict[str, Any] | None, str]:
        try:
            return rec, enrich_record_contact_chain(rec, allow_search=id(rec) in may_search), ""
        except Exception as exc:  # noqa: BLE001
            return rec, None, str(exc)

    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
        outcomes = list(pool.map(_work, candidates))
    for rec, result, err in outcomes:
        if result is None:
            log.warning("contact_chain failed for %s: %s", rec.id, err)
            details.append({"id": rec.id, "ok": False, "error": err})
            continue
        details.append({"id": rec.id, "company": rec.company, **result})
        tried[rec.id] = datetime.now().isoformat(timespec="seconds")
        if result.get("changed"):
            enriched += 1
            changed_rows.append(rec)

    # Hiring person's LinkedIn for the strongest job rows (public search, few per run)
    li_found = 0
    li_budget = linkedin_lookups
    if li_budget > 0:
        from agent.enrichment.linkedin_people import add_linkedin_person
        from agent.net_health import breaker

        for rec in candidates:
            if li_budget <= 0 or not breaker.allow("linkedin_people"):
                break
            if (rec.opportunity_type or "").lower() not in ("job", "contract") or rec.linkedin_url:
                continue
            if (rec.grade or "") not in ("A", "B"):
                continue
            li_budget -= 1
            try:
                if add_linkedin_person(rec):
                    li_found += 1
                    if rec not in changed_rows:
                        changed_rows.append(rec)
                        enriched += 1
                breaker.ok("linkedin_people")
            except Exception as exc:  # noqa: BLE001
                breaker.fail("linkedin_people", exc)

    _save_tried(tried)
    upsert: dict[str, Any] = {}
    if changed_rows:
        upsert = store.upsert_opportunities(
            changed_rows,
            history_summary=f"contact_chain enrichment {now_iso()}",
            backup=True,
        )
        store.record_source_run(
            "contact_chain",
            success=True,
            new_records=0,
            duplicates=int(upsert.get("updated") or 0),
        )

    return {
        "ok": True,
        "candidates": len(candidates),
        "enriched": enriched,
        "linkedin_found": li_found,
        "upsert": upsert,
        "samples": details[:15],
    }


def repair_foreign_contacts(store: ExcelStore | None = None, *, apply: bool = False) -> dict[str, Any]:
    """Clear platform emails (x@remoteok.com) and directory / CDN hosts saved as a
    company's website, on every row; cleared client rows are retried next cycle.

    Dry run unless ``apply``; writing backs the workbook up first.
    """
    store = store or ExcelStore()
    store.ensure_workbook()
    updates: dict[str, dict[str, Any]] = {}
    by_domain: dict[str, int] = {}
    examples: list[str] = []
    for r in store.load_all_opportunities():
        fields: dict[str, Any] = {}
        bad_inbox = bool(r.contact_email) and "@" in r.contact_email and not _clean_email(r.contact_email)
        if r.contact_email and (is_foreign_email(r.contact_email) or bad_inbox):
            dom = r.contact_email.rsplit("@", 1)[-1].lower() if not bad_inbox else "not-for-outreach inbox"
            by_domain[dom] = by_domain.get(dom, 0) + 1
            fields["Contact Email"] = ""
            fields["Email Status"] = ""
        if r.company_website and not valid_company_site(r.company_website):
            host = (urlparse(r.company_website).hostname or r.company_website).lower()
            by_domain[f"site:{host}"] = by_domain.get(f"site:{host}", 0) + 1
            fields["Company Website"] = ""
        if fields:
            fields["Notes"] = "contact_repair: cleared platform email/website"
            updates[r.id] = fields
            if len(examples) < 10:
                examples.append(f"{r.company}: {r.contact_email or ''} {r.company_website or ''}".strip())
    written = 0
    if apply and updates:
        written = store.bulk_update_fields(updates, history_summary="clear platform emails / websites")
        tried = _load_tried()
        for rid in updates:
            tried.pop(rid, None)  # look these up again on the next enrichment cycle
        _save_tried(tried)
    return {
        "applied": apply,
        "rows": len(updates),
        "written": written,
        "by_domain": dict(sorted(by_domain.items(), key=lambda kv: -kv[1])),
        "examples": examples,
    }
