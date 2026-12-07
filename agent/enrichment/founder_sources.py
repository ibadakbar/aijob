"""Extra free places where founders / clients publish a real email.

All published by the person themselves; nothing is guessed:
  1. Impressum / imprint / privacy / terms pages (EU law requires an email on an
     Impressum) — handled by the page ranking in contact_chain.
  2. GitHub: public profile email, and the author email on their own public
     commits (the same one shown by adding ``.patch`` to a commit link).
  3. Personal sites linked from Hacker News "about", Reddit profile, Product Hunt
     maker pages, Indie Hackers profiles and X bios (X usually needs a login, so it
     only works when the page loads without one).
  4. Newsletter / podcast pages (Substack, Beehiiv, Buttondown, …): their /about
     page usually shows a reply-to email.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any
from urllib.parse import urlparse

from agent.models.opportunity import OpportunityRecord

_GH_USER = re.compile(r"https?://(?:www\.)?github\.com/([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))(?:/([A-Za-z0-9._-]+))?", re.I)
_GH_RESERVED = {
    "about", "features", "pricing", "orgs", "topics", "collections", "trending", "sponsors",
    "marketplace", "login", "join", "settings", "explore", "issues", "pulls", "apps", "site",
    "enterprise", "security", "customer-stories", "readme", "events", "search", "notifications",
}
_HN_ITEM = re.compile(r"news\.ycombinator\.com/item\?id=(\d+)", re.I)
_HN_USER = re.compile(r"news\.ycombinator\.com/user\?id=([A-Za-z0-9_-]+)", re.I)
_REDDIT_USER = re.compile(r"reddit\.com/u(?:ser)?/([A-Za-z0-9_-]{3,20})", re.I)
_PROFILE_HOSTS = ("producthunt.com", "indiehackers.com", "x.com", "twitter.com", "bsky.app", "peerlist.io", "polywork.com")
NEWSLETTER_HOSTS = (
    "substack.com", "beehiiv.com", "buttondown.email", "buttondown.com", "convertkit.com",
    "kit.com", "ghost.io", "mailchimp.com", "transistor.fm", "anchor.fm", "podbean.com",
    "buzzsprout.com", "simplecast.com", "libsyn.com", "captivate.fm", "medium.com",
)
_SOCIAL_SKIP = (
    "linkedin.com", "facebook.com", "instagram.com", "youtube.com", "tiktok.com",
    "google.com", "apple.com", "ycombinator.com", "reddit.com", "github.com", "x.com",
    "twitter.com", "t.co", "producthunt.com", "indiehackers.com", "w3.org", "schema.org",
    "gstatic.com", "googleapis.com", "cloudflare", "gravatar.com", "imgur.com",
)


def _cc():
    from agent.enrichment import contact_chain as cc

    return cc


def _json(url: str, *, timeout: int, headers: dict[str, str] | None = None) -> Any:
    """GET JSON (free public APIs). Returns None on any failure."""
    from urllib.request import Request, urlopen

    h = {"User-Agent": _cc()._UA, "Accept": "application/json"}
    h.update(headers or {})
    try:
        with urlopen(Request(url, headers=h), timeout=timeout) as resp:
            return json.loads(resp.read(400_000).decode("utf-8", errors="replace"))
    except Exception:  # noqa: BLE001
        return None


def _blob(rec: OpportunityRecord) -> str:
    return " ".join(
        str(getattr(rec, a, "") or "")
        for a in ("source_url", "company_website", "linkedin_url", "description", "evidence", "notes", "company")
    )


def _urls_in(text: str) -> list[str]:
    out: list[str] = []
    for m in re.finditer(r"https?://[^\s<>\"')\]]+", text or ""):
        u = m.group(0).rstrip(".,;:'\"")
        if u not in out:
            out.append(u)
    return out


def _personal_links(text: str) -> list[str]:
    """External sites in a bio / about text (not social networks)."""
    out: list[str] = []
    for u in _urls_in(text):
        host = (urlparse(u).hostname or "").lower()
        if not host or any(s in host for s in _SOCIAL_SKIP):
            continue
        if u not in out:
            out.append(u)
    return out


# ------------------------------------------------------------------ GitHub
def _gh_headers() -> dict[str, str]:
    tok = os.environ.get("GITHUB_TOKEN", "").strip()
    return {"Authorization": f"Bearer {tok}"} if tok else {}


def github_users(rec: OpportunityRecord) -> list[tuple[str, str]]:
    """(user, repo-or-'') pairs linked from the listing."""
    out: list[tuple[str, str]] = []
    for m in _GH_USER.finditer(_blob(rec)):
        user, repo = m.group(1), (m.group(2) or "")
        if user.casefold() in _GH_RESERVED:
            continue
        repo = repo.removesuffix(".git")
        if (user, repo) not in out:
            out.append((user, repo))
    return out[:2]


def _commit_email(commit: dict[str, Any]) -> str:
    author = (commit.get("commit") or {}).get("author") or {}
    return str(author.get("email") or "")


def github_emails(rec: OpportunityRecord, *, timeout: int = 12) -> list[tuple[str, str]]:
    """(email, where) from public GitHub profile and the user's own commits."""
    cc = _cc()
    found: list[tuple[str, str]] = []
    h = _gh_headers()
    for user, repo in github_users(rec):
        prof = _json(f"https://api.github.com/users/{user}", timeout=timeout, headers=h) or {}
        e = cc._clean_email(str(prof.get("email") or ""))
        if e:
            found.append((e, f"https://github.com/{user}"))
        blog = str(prof.get("blog") or "").strip()
        if blog:
            found.append(("", blog if blog.startswith("http") else f"https://{blog}"))
        bio = str(prof.get("bio") or "")
        for e2 in cc._emails_from_text(bio):
            found.append((e2, f"https://github.com/{user}"))
        if any(x[0] for x in found):
            continue
        # Their own commits (same data as commit.patch "From:" line)
        repos = [repo] if repo else []
        if not repos:
            listing = _json(
                f"https://api.github.com/users/{user}/repos?sort=pushed&per_page=5&type=owner",
                timeout=timeout, headers=h,
            ) or []
            repos = [r.get("name") for r in listing if isinstance(r, dict) and not r.get("fork")][:3]
        for rname in repos:
            commits = _json(
                f"https://api.github.com/repos/{user}/{rname}/commits?author={user}&per_page=5",
                timeout=timeout, headers=h,
            ) or []
            for c in commits if isinstance(commits, list) else []:
                e = cc._clean_email(_commit_email(c))
                if e and "noreply" not in e:
                    found.append((e, f"https://github.com/{user}/{rname}/commit/{c.get('sha', '')}.patch"))
                    break
            if any(x[0] for x in found):
                break
    return found


# ------------------------------------------------------ profiles / about pages
def hn_author(rec: OpportunityRecord, *, timeout: int = 12) -> str:
    blob = _blob(rec)
    m = _HN_USER.search(blob)
    if m:
        return m.group(1)
    comp = str(rec.company or "")
    if comp.endswith("(HN)"):
        return comp[: -len("(HN)")].strip()
    m = _HN_ITEM.search(blob)
    if m:
        item = _json(f"https://hacker-news.firebaseio.com/v0/item/{m.group(1)}.json", timeout=timeout) or {}
        return str(item.get("by") or "")
    return ""


def hn_about(user: str, *, timeout: int = 12) -> str:
    if not user or user.casefold() == "hn poster":
        return ""
    data = _json(f"https://hacker-news.firebaseio.com/v0/user/{user}.json", timeout=timeout) or {}
    from html import unescape

    raw = str(data.get("about") or "")
    hrefs = " ".join(re.findall(r'href="([^"]+)"', raw))
    about = unescape(re.sub(r"<[^>]+>", " ", raw))
    # also decode "name [at] domain [dot] com" written in the bio
    return f"{about} {unescape(hrefs)} {_cc()._deobfuscate(raw)}"


def reddit_author(rec: OpportunityRecord) -> str:
    m = _REDDIT_USER.search(_blob(rec))
    if m:
        return m.group(1)
    comp = str(rec.company or "")
    if comp.startswith("u/") and comp.endswith("(Reddit)"):
        return comp[2: -len("(Reddit)")].strip()
    return ""


def reddit_about(user: str, *, timeout: int = 12) -> str:
    if not user or user.casefold() in {"reddit user", "[deleted]"}:
        return ""
    data = _json(f"https://www.reddit.com/user/{user}/about.json", timeout=timeout) or {}
    sub = ((data.get("data") or {}).get("subreddit") or {}) if isinstance(data, dict) else {}
    return " ".join(str(sub.get(k) or "") for k in ("public_description", "description", "title"))


def profile_pages(rec: OpportunityRecord) -> list[str]:
    """Product Hunt / Indie Hackers / X (etc.) profile links in the listing."""
    out: list[str] = []
    for u in _urls_in(_blob(rec)):
        host = (urlparse(u).hostname or "").lower()
        if any(h in host for h in _PROFILE_HOSTS):
            path = urlparse(u).path.strip("/")
            # profile, not a post: producthunt.com/@x, indiehackers.com/x, x.com/x
            if path and ("/" not in path or path.startswith("@")):
                out.append(u)
    return out[:3]


def newsletter_about_urls(urls: list[str]) -> list[str]:
    out: list[str] = []
    for u in urls:
        host = (urlparse(u).hostname or "").lower()
        if any(h in host for h in NEWSLETTER_HOSTS):
            base = f"{urlparse(u).scheme}://{host}"
            for path in ("/about", "/about-me", "/contact"):
                if base + path not in out:
                    out.append(base + path)
    return out


def gather(rec: OpportunityRecord, *, timeout: int = 12, max_fetch: int = 4) -> dict[str, Any]:
    """Collect founder emails and personal-site seeds from all free sources.

    Returns {"emails": [(email, where)], "seeds": [url], "texts": [str], "urls": [str]}.
    """
    cc = _cc()
    emails: list[tuple[str, str]] = []
    seeds: list[str] = []
    texts: list[str] = []
    used: list[str] = []

    for e, where in github_emails(rec, timeout=timeout):
        if e:
            emails.append((e, where))
        elif where:
            seeds.append(where)  # their blog / site from GitHub
        used.append(where)

    for about, src in (
        (hn_about(hn_author(rec, timeout=timeout), timeout=timeout), "news.ycombinator.com"),
        (reddit_about(reddit_author(rec), timeout=timeout), "reddit.com"),
    ):
        if not about.strip():
            continue
        texts.append(about)
        used.append(src)
        for e in cc._emails_from_text(about):
            emails.append((e, src))
        seeds.extend(_personal_links(about))

    fetched = 0
    for page in profile_pages(rec):
        if fetched >= max_fetch:
            break
        final, html = cc._fetch(page, timeout=timeout, company=rec.company or "", page="founder-profile")
        fetched += 1
        if not html:
            continue
        used.append(final or page)
        hrefs = " ".join(re.findall(r'href=["\'](https?://[^"\']+)["\']', html))
        seeds.extend(_personal_links(hrefs))
        for e in cc._emails_from_text(cc._strip_html(html)):
            emails.append((e, final or page))

    # Newsletter / podcast about pages (from the listing and from bios)
    for page in newsletter_about_urls(_urls_in(_blob(rec)) + seeds):
        if fetched >= max_fetch + 3:
            break
        final, html = cc._fetch(page, timeout=timeout, company=rec.company or "", page="newsletter-about")
        fetched += 1
        if not html:
            continue
        used.append(final or page)
        text = cc._strip_html(html)
        texts.append(text)
        for e in cc._emails_from_text(text):
            emails.append((e, final or page))

    dedup_seeds: list[str] = []
    for s in seeds:
        if cc._host_ok(s) and s not in dedup_seeds:
            dedup_seeds.append(s)
    seen: set[str] = set()
    uniq: list[tuple[str, str]] = []
    for e, w in emails:
        if e and e not in seen:
            seen.add(e)
            uniq.append((e, w))
    return {"emails": uniq, "seeds": dedup_seeds[:3], "texts": texts, "urls": used}
