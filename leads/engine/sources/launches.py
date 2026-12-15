"""Products that just launched — Show HN (Algolia API) and Product Hunt (public Atom feed).

A team that just shipped v1 usually needs more building right after launch, so these
are *client* leads (outreach with a specific offer), not job posts.

- Show HN: last LAUNCH_DAYS days, at least MIN_POINTS points, product site linked
  directly (GitHub/GitLab repos are skipped: open-source libraries, not buyers).
- Product Hunt: the feed has no website link (the redirect is bot-blocked), so the
  site is looked up with one free web search per product, capped at PH_LOOKUPS.
"""

from __future__ import annotations

import html
import json
import re
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlencode, urlparse

from ._lead_builder import build_post_lead
from .base import FetchResult, LeadSourceAdapter, SourceMeta

LAUNCH_DAYS = 14
MIN_POINTS = 3  # business filter below does the real selection
MAX_SHOW_HN = 30
PH_FEED = "https://www.producthunt.com/feed"
BETALIST_FEED = "https://feeds.feedburner.com/betalist"  # betalist.com's own /feed 404s
PH_LOOKUPS = 10
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"

_REPO_HOSTS = ("github.com", "gitlab.com", "bitbucket.org", "codeberg.org", "sr.ht", "huggingface.co")
_NOT_PRODUCT_HOSTS = _REPO_HOSTS + (
    "producthunt.com", "youtube.com", "youtu.be", "twitter.com", "x.com", "medium.com",
    "substack.com", "reddit.com", "news.ycombinator.com", "apps.apple.com", "play.google.com",
    "chromewebstore.google.com", "linkedin.com", "wikipedia.org",
)


def _get(url: str, timeout: int = 25) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": _UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def _host(url: str) -> str:
    return (urlparse(url or "").hostname or "").lower().removeprefix("www.")


def _product_host(url: str) -> bool:
    h = _host(url)
    return bool(h) and not any(h == x or h.endswith("." + x) for x in _NOT_PRODUCT_HOSTS)


_SHOW_HN = re.compile(r"(?i)^\s*show\s+hn\s*:\s*")
# Side projects / demos rather than products with a business behind them
_HOBBY = re.compile(
    r"(?i)\b(?:game|toy|weekend|for\s+fun|experiment|demo|boots?\s+linux|emulator|in\s+\d+\s+(?:lines|bytes|kb)|"
    r"esolang|puzzle|my\s+(?:blog|homepage)|explorer\s+of|visuali[sz]ation\s+of|interpreter|compiler|"
    r"written\s+in\s+(?:rust|zig|c|go|haskell|ocaml)|programming\s+language|open[\s-]?source|library|"
    r"cli|command[\s-]line|git\s+hook|sounds?|music\s+generator|in\s+the\s+browser|terminal|"
    r"neovim|vim|emacs|dotfiles|every\s+ipv4)\b"
)


# A product with customers (a possible buyer of dev work), not a side project
_BUSINESS = re.compile(
    r"(?i)\b(?:for\s+(?:\w+\s+){0,2}(?:teams?|businesses|companies|startups|founders|agencies|stores|shops|"
    r"merchants|brands|clinics|restaurants|creators|marketers|sales|recruiters|freelancers|landlords|schools|"
    r"lawyers|accountants|e-?commerce|shopify|saas)|saas|b2b|crm|platform|api|dashboard|analytics|"
    r"invoic\w*|billing|payments?|checkout|booking|scheduling|onboarding|customers?|pricing|workflow|"
    r"automat\w*|ai\s+agents?\s+for|marketplace|portal|helpdesk|support\s+tickets?)\b"
)
_HOBBY_HOSTS = (".github.io", ".pages.dev", ".vercel.app", ".netlify.app", ".glitch.me", ".itch.io",
                ".neocities.org", ".blogspot.com", ".wordpress.com", ".surge.sh", ".replit.app")


def split_show_hn(title: str) -> tuple[str, str]:
    """'Show HN: Acme – invoices for freelancers' -> ('Acme', 'invoices for freelancers')."""
    t = _SHOW_HN.sub("", html.unescape(title or "")).strip()
    parts = re.split(r"\s+[-–—:|]\s+|,\s+(?=an?\s)", t, maxsplit=1)
    name = parts[0].strip()
    tagline = parts[1].strip() if len(parts) > 1 else ""
    if len(name.split()) > 5:  # "I built a tool that…" — no product name up front
        return "", t
    return name, tagline


def show_hn_to_lead(hit: dict[str, Any]):
    url = str(hit.get("url") or "").strip()
    if not url.startswith("http") or not _product_host(url):
        return None
    if int(hit.get("points") or 0) < MIN_POINTS:
        return None
    title_text = str(hit.get("title") or "")
    if _HOBBY.search(title_text) or not _BUSINESS.search(title_text):
        return None
    if _host(url).endswith(_HOBBY_HOSTS):
        return None
    name, tagline = split_show_hn(str(hit.get("title") or ""))
    if not name:
        name = _host(url).split(".")[0].title()
    created = str(hit.get("created_at") or "")[:10] or None
    hn_url = f"https://news.ycombinator.com/item?id={hit.get('objectID')}"
    lead = build_post_lead(
        source="launches_show_hn",
        company=name,
        title=f"Just launched on Show HN — {tagline or name}"[:200],
        body=(
            f"{html.unescape(str(hit.get('title') or ''))}\nWebsite: {url}\n"
            f"HN discussion: {hn_url} ({hit.get('points')} points, {hit.get('num_comments') or 0} comments)"
        ),
        url=hn_url,
        published=created,
        evidence_summary="Show HN launch: a team that just shipped v1 (building usually continues right after launch)",
        raw={"website": url, "via": "show_hn", "points": hit.get("points"), "author": hit.get("author")},
        risks="Launch post, not a job post: reach out with a specific, small offer; they may not be hiring",
    )
    if lead is not None:
        lead.lead_type = "client"  # type: ignore[assignment]
        lead.next_action = "Try the product, note 1–2 concrete improvements, then email the founder (site/HN profile)."
    return lead


def parse_ph_feed(xml: str) -> list[dict[str, str]]:
    out = []
    for block in xml.split("<entry>")[1:]:
        def tag(name: str) -> str:
            m = re.search(rf"<{name}[^>]*>(.*?)</{name}>", block, re.S)
            return html.unescape(m.group(1)).strip() if m else ""

        link = re.search(r'<link[^>]+href="([^"]+)"', block)
        content = re.sub(r"<[^>]+>", " ", tag("content"))
        content = re.sub(r"\s+", " ", content.replace("Discussion", "").replace("Link", "")).strip(" |")
        out.append(
            {
                "name": tag("title"),
                "tagline": content,
                "published": tag("published"),
                "link": link.group(1) if link else "",
                "maker": tag("name"),
            }
        )
    return out


def parse_betalist(xml: str) -> list[dict[str, str]]:
    """BetaList Atom: 'Name – tagline' titles; pre-launch / just-launched startups."""
    out = []
    for item in parse_ph_feed(xml):
        name, _, tagline = item["name"].partition(" – ")
        if not tagline:
            name, _, tagline = item["name"].partition(" - ")
        link = re.sub(r"\?utm_[^\s]*$", "", item.get("link") or "")
        out.append({**item, "name": name.strip(), "tagline": tagline.strip() or item.get("tagline", "")[:160], "link": link})
    return out


def _recent(iso: str, days: int) -> bool:
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return True
    return dt >= datetime.now(timezone.utc) - timedelta(days=days)


def find_website(name: str, tagline: str, search: Any) -> str:
    """One free web search for the product's own site (first non-directory host)."""
    if search is None:
        return ""
    try:
        rows = search(f'"{name}" {tagline[:60]}', num=6) or []
    except Exception:  # noqa: BLE001
        return ""
    key = re.sub(r"[^a-z0-9]", "", name.lower())[:12]
    for r in rows:
        href = str(r.get("href") or r.get("url") or r.get("link") or "")
        if href.startswith("http") and _product_host(href):
            host = re.sub(r"[^a-z0-9]", "", _host(href))
            if not key or key[:5] in host:
                return f"https://{_host(href)}"
    return ""


def ph_item_to_lead(item: dict[str, str], website: str = "", *, board: str = "Product Hunt"):
    if not item.get("name") or not item.get("link"):
        return None
    source = "launches_betalist" if board == "BetaList" else "launches_product_hunt"
    lead = build_post_lead(
        source=source,
        company=item["name"],
        title=f"Just launched on {board} — {item.get('tagline') or item['name']}"[:200],
        body=f"{item['name']}: {item.get('tagline')}\nMaker: {item.get('maker') or '?'}\n{board}: {item['link']}"
        + (f"\nWebsite: {website}" if website else ""),
        url=item["link"],
        published=(item.get("published") or "")[:10] or None,
        evidence_summary=f"{board} launch: a new product team (building usually continues right after launch)",
        raw={"website": website, "via": source.replace("launches_", ""), "maker": item.get("maker")},
        risks="Launch listing, not a job post: reach out with a specific, small offer; they may not be hiring",
    )
    if lead is not None:
        lead.lead_type = "client"  # type: ignore[assignment]
        lead.next_action = "Try the product, note 1–2 concrete improvements, then contact the maker via their site."
    return lead


class LaunchesSource(LeadSourceAdapter):
    meta = SourceMeta(
        name="launches",
        official_api=True,
        notes="Show HN (HN Algolia API) + Product Hunt public feed — products launched in the last 14 days.",
    )

    def fetch(self, criteria: Any, **kwargs: Any) -> FetchResult:
        leads, errors, seen = [], [], set()
        since = int(time.time()) - LAUNCH_DAYS * 86400
        try:
            for page in range(3):
                q = urlencode(
                    {
                        "tags": "show_hn",
                        "numericFilters": f"created_at_i>{since},points>={MIN_POINTS}",
                        "hitsPerPage": 200,
                        "page": page,
                    }
                )
                data = json.loads(_get(f"https://hn.algolia.com/api/v1/search_by_date?{q}"))
                for hit in data.get("hits") or []:
                    lead = show_hn_to_lead(hit)
                    if lead and lead.id not in seen and len(leads) < MAX_SHOW_HN:
                        seen.add(lead.id)
                        leads.append(lead)
                if page + 1 >= int(data.get("nbPages") or 1):
                    break
        except Exception as exc:  # noqa: BLE001
            errors.append(f"launches show_hn: {exc}")

        search = kwargs.get("search")
        if search is None and kwargs.get("lookup_websites", True):
            try:
                from agent.discovery.jobs.google_dorks import _search_ddgs as search
            except Exception:  # noqa: BLE001
                search = None
        lookups = 0
        try:
            items = [i for i in parse_ph_feed(_get(PH_FEED)) if _recent(i.get("published") or "", LAUNCH_DAYS)]
            for it in items:
                website = ""
                if lookups < PH_LOOKUPS and search is not None:
                    lookups += 1
                    website = find_website(it["name"], it.get("tagline") or "", search)
                    time.sleep(1.5)
                lead = ph_item_to_lead(it, website)
                if lead and lead.id not in seen:
                    seen.add(lead.id)
                    leads.append(lead)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"launches product_hunt: {exc}")
        try:
            items = [i for i in parse_betalist(_get(BETALIST_FEED)) if _recent(i.get("published") or "", LAUNCH_DAYS)]
            for it in items:
                website = ""
                if lookups < PH_LOOKUPS * 2 and search is not None:
                    lookups += 1
                    website = find_website(it["name"], it.get("tagline") or "", search)
                    time.sleep(1.5)
                lead = ph_item_to_lead(it, website, board="BetaList")
                if lead and lead.id not in seen:
                    seen.add(lead.id)
                    leads.append(lead)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"launches betalist: {exc}")
        return FetchResult(leads=leads, errors=errors, meta={"days": LAUNCH_DAYS, "count": len(leads), "today": date.today().isoformat()})
