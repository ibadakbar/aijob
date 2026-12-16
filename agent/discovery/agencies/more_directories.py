"""More agencies to pitch white-label / overflow work to.

- **Shopify Partners directory** (shopify.com/partners/directory): official Shopify
  service partners. Each profile shows website, primary location and team size.
- **Sortlist** (sortlist.com): agency marketplace; country pages embed the agency
  list (name, website, team size, office) as page data.
- **Clutch** blocks bots (Cloudflare), so its agency profiles are found through free
  web search only, and the agency's own website through one more search.

(DesignRush and EU-Startups block bots too and are not used.)

Kept: 2–249 staff, based in a target market (never India), with a website.
Weekly, a capped number of page reads per run.
"""

from __future__ import annotations

import html as _html
import json
import re
import time
from typing import Any
from urllib.parse import urlparse

from agent.activity_log import note, scrape_done, scrape_start
from agent.discovery.agencies.directory import _homepage, to_record
from agent.models.opportunity import OpportunityRecord
from agent.quality.pipeline import apply_quality_gates
from agent.storage.excel_store import ExcelStore

REFRESH_DAYS = 7
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"

SHOPIFY_BASE = "https://www.shopify.com"
SHOPIFY_CATEGORIES = (
    "/partners/directory/services",
    "/partners/directory/services/store_building",
    "/partners/directory/services/custom_app_development",
    "/partners/directory/services/migrations",
    "/partners/directory/services/integrations",
)
MAX_SHOPIFY_PROFILES = 25

SORTLIST_PAGES = {
    "Web development": (
        "https://www.sortlist.com/web-development/united-states-us",
        "https://www.sortlist.com/web-development/canada-ca",
        "https://www.sortlist.com/web-development/australia-au",
        "https://www.sortlist.com/web-development/ireland-ie",
        "https://www.sortlist.com/web-development/united-arab-emirates-ae",
        "https://www.sortlist.com/web-development/singapore-sg",
    ),
    "E-commerce": (
        "https://www.sortlist.com/ecommerce/united-states-us",
        "https://www.sortlist.com/ecommerce/australia-au",
    ),
}

MAX_SORTLIST = 40

CLUTCH_SEARCHES = (
    'site:clutch.co/profile shopify development agency "United States"',
    'site:clutch.co/profile shopify agency "United Kingdom"',
    'site:clutch.co/profile react next.js development agency',
    'site:clutch.co/profile web development agency Australia',
)
CLUTCH_PER_RUN = 2
MAX_CLUTCH_WEBSITES = 8

_NOT_AGENCY_HOSTS = ("clutch.co", "linkedin.", "facebook.", "instagram.", "goodfirms.", "sortlist.", "upwork.", "designrush.")


def _get(url: str) -> str:
    import requests

    r = requests.get(url, headers={"User-Agent": _UA}, timeout=30)
    r.raise_for_status()
    return r.text


def _country(text: str) -> str:
    """ISO-2 of a target market named in ``text`` ('' if none or India)."""
    from job_scraper.engine.markets import find_target_country

    if re.search(r"(?i)\bindia\b", text or ""):
        return ""
    return (find_target_country(text or "") or "").upper()


def size_ok(size: str) -> bool:
    """'11–50 people' / '2-10' / 8 / '1,000+' -> kept when the low end is 2..249."""
    nums = [int(n.replace(",", "")) for n in re.findall(r"\d[\d,]*", str(size or ""))]
    if not nums:
        return True  # unknown size: let it through
    return 2 <= nums[0] <= 249


# ---------------------------------------------------------------- Shopify Partners
def parse_shopify_listing(page: str) -> list[str]:
    return list(dict.fromkeys(re.findall(r"/partners/directory/partner/[a-z0-9-]+", page)))


def _text_lines(page: str) -> list[str]:
    t = re.sub(r"(?is)<script.*?</script>|<style.*?</style>", "", page)
    t = _html.unescape(re.sub(r"<[^>]+>", "\n", t))
    return [ln.strip() for ln in t.splitlines() if ln.strip()]


def _after(lines: list[str], label: str) -> str:
    for i, ln in enumerate(lines):
        if ln.casefold() == label.casefold() and i + 1 < len(lines):
            return lines[i + 1]
    return ""


def parse_shopify_profile(page: str) -> dict[str, Any]:
    m = re.search(r'visit-partner-website[^>]*?href="(https?://[^"]+)"', page) or re.search(
        r'href="(https?://[^"]+)"[^>]*aria-label="Visit website', page
    )
    lines = _text_lines(page)
    name = ""
    mt = re.search(r"<title>(.*?)</title>", page, re.S)
    if mt:
        name = _html.unescape(mt.group(1)).split("|")[0].split(" - ")[0].strip()
    desc = ""
    for ln in lines:
        if len(ln) > 80:
            desc = ln
            break
    loc = _after(lines, "Primary location")
    return {
        "name": name,
        "website": m.group(1) if m else "",
        "location": loc,
        "size": _after(lines, "Estimated team size"),
        "description": desc[:600],
        "countries": [c.lower() for c in [_country(loc)] if c],
        "email": "",
        "rate": "",
    }


def _shopify(errors: list[str]) -> list[OpportunityRecord]:
    slugs: list[str] = []
    for path in SHOPIFY_CATEGORIES:
        try:
            for s in parse_shopify_listing(_get(SHOPIFY_BASE + path)):
                if s not in slugs:
                    slugs.append(s)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"shopify partners {path}: {exc}")
        time.sleep(1.0)
    out = []
    for slug in slugs[:MAX_SHOPIFY_PROFILES]:
        time.sleep(1.0)
        try:
            info = parse_shopify_profile(_get(SHOPIFY_BASE + slug))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"shopify partner {slug}: {exc}")
            continue
        if not (info["website"] and info["countries"] and size_ok(info["size"]) and info["name"]):
            continue
        listing = {"name": info["name"], "profile": SHOPIFY_BASE + slug, "rate": ""}
        out.append(to_record(listing, info, "Shopify", source="Shopify Partners"))
    return out


# ---------------------------------------------------------------- Sortlist
def parse_sortlist(page: str) -> list[dict[str, Any]]:
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    if not m:
        return []
    try:
        data = json.loads(m.group(1))
    except ValueError:
        return []
    cards = (
        (((data.get("props") or {}).get("pageProps") or {}).get("data") or {}).get("organicAgencies") or {}
    ).get("cards") or []
    out = []
    for c in cards:
        a = (c or {}).get("agency") or {}
        office = a.get("mainOffice") or {}
        loc = ""
        if isinstance(office, dict):
            loc = str(office.get("address") or "")
            locality = office.get("locality")
            if isinstance(locality, dict):
                loc = str(locality.get("address") or loc)
        desc = re.sub(r"<[^>]+>", " ", _html.unescape(str(a.get("description") or "")))
        out.append(
            {
                "name": str(a.get("name") or "").strip(),
                "slug": str(a.get("slug") or ""),
                "website": str(a.get("website") or ""),
                "size": str(a.get("teamSize") or ""),
                "location": loc,
                "description": re.sub(r"\s+", " ", f"{a.get('tagline') or ''}. {desc}").strip()[:600],
            }
        )
    return out


def _size_low(size: str) -> int:
    nums = re.findall(r"\d[\d,]*", str(size or ""))
    return int(nums[0].replace(",", "")) if nums else 999


def _sortlist(errors: list[str]) -> list[OpportunityRecord]:
    picked: list[tuple[dict[str, Any], str, str]] = []
    for specialty, pages in SORTLIST_PAGES.items():
        for url in pages:
            time.sleep(1.0)
            try:
                rows = parse_sortlist(_get(url))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"sortlist {url}: {exc}")
                continue
            # The page's country is a fallback when the office address names none
            page_cc = _country(url.rsplit("/", 1)[-1].replace("-", " "))
            for r in rows:
                cc = _country(r["location"]) or (page_cc if not r["location"] else "")
                if not (r["name"] and r["website"] and cc and size_ok(r["size"])):
                    continue
                picked.append((r, cc, specialty))
    # Small studios (2-49 staff) first: they subcontract; big firms rarely do
    picked.sort(key=lambda t: (0 if 2 <= _size_low(t[0]["size"]) <= 49 else 1, _size_low(t[0]["size"])))
    out = []
    for r, cc, specialty in picked[:MAX_SORTLIST]:
        info = {**r, "countries": [cc.lower()], "email": "", "rate": ""}
        listing = {"name": r["name"], "profile": f"https://www.sortlist.com/agency/{r['slug']}", "rate": ""}
        out.append(to_record(listing, info, specialty, source="Sortlist"))
    return out


# ---------------------------------------------------------------- Clutch (via search)
def clutch_name(title: str) -> str:
    """'Acme Digital - Reviews & Profile | Clutch.co' -> 'Acme Digital'."""
    name = re.split(r"\s+[-|–—]\s+|\s*\|\s*", title or "")[0].strip()
    return "" if re.search(r"(?i)\b(?:top|best|\d+)\b.*\b(?:companies|agencies|developers)\b", name) else name


def _clutch(errors: list[str], day: int) -> list[OpportunityRecord]:
    try:
        from agent.discovery.jobs.google_dorks import _search_ddgs
    except Exception as exc:  # noqa: BLE001
        errors.append(f"clutch search unavailable: {exc}")
        return []
    start = (day * CLUTCH_PER_RUN) % len(CLUTCH_SEARCHES)
    queries = (CLUTCH_SEARCHES[start:] + CLUTCH_SEARCHES[:start])[:CLUTCH_PER_RUN]
    found: list[tuple[str, str, str]] = []
    for q in queries:
        try:
            rows = _search_ddgs(q, num=10) or []
        except Exception as exc:  # noqa: BLE001
            errors.append(f"clutch {q!r}: {exc}")
            continue
        for r in rows:
            href = str(r.get("href") or r.get("link") or "")
            if "clutch.co/profile/" not in href:
                continue
            name = clutch_name(str(r.get("title") or ""))
            if name and name not in [f[0] for f in found]:
                found.append((name, href, str(r.get("body") or "")))
        time.sleep(2.0)
    out = []
    for name, profile, snippet in found[:MAX_CLUTCH_WEBSITES]:
        cc = _country(snippet)
        if not cc:
            continue
        time.sleep(2.0)
        website = ""
        try:
            for r in _search_ddgs(f'"{name}" agency', num=6) or []:
                href = str(r.get("href") or r.get("link") or "")
                host = (urlparse(href).hostname or "").lower()
                key = re.sub(r"[^a-z0-9]", "", name.lower())[:5]
                if href.startswith("http") and not any(h in host for h in _NOT_AGENCY_HOSTS) and key in host.replace("-", ""):
                    website = _homepage(href)
                    break
        except Exception as exc:  # noqa: BLE001
            errors.append(f"clutch website {name}: {exc}")
        if not website:
            continue
        info = {"website": website, "countries": [cc.lower()], "size": "", "description": snippet[:600], "email": "", "rate": ""}
        out.append(to_record({"name": name, "profile": profile, "rate": ""}, info, "Web/Shopify", source="Clutch"))
    return out


def run_more_agency_directories(store: ExcelStore | None = None, *, force: bool = False) -> dict[str, Any]:
    """Weekly: Shopify Partners + Sortlist + Clutch (via search) agencies."""
    from datetime import date

    from agent.profile.workspace import workspace_dir

    store = store or ExcelStore()
    stamp = workspace_dir() / "tmp" / ".last_more_agency_directories"
    try:
        if not force and time.time() - stamp.stat().st_mtime < REFRESH_DAYS * 86400:
            return {"ok": True, "skipped": "not_due"}
    except OSError:
        pass
    scrape_start("agency_directories", note="Shopify Partners + Sortlist + Clutch agencies (2-249 staff, target markets)")
    errors: list[str] = []
    counts: dict[str, int] = {}
    records: list[OpportunityRecord] = []
    for label, fn in (("shopify_partners", _shopify), ("sortlist", _sortlist)):
        got = fn(errors)
        counts[label] = len(got)
        records += got
    got = _clutch(errors, date.today().toordinal())
    counts["clutch"] = len(got)
    records += got
    # One agency listed on several directories -> one row
    seen: set[str] = set()
    unique = []
    for r in records:
        key = (urlparse(r.company_website).hostname or r.company).lower().removeprefix("www.")
        if key not in seen:
            seen.add(key)
            unique.append(r)
    try:
        gated = apply_quality_gates(unique, existing_rows=store.load_all_opportunities(), enforce_path=False)
        result = store.upsert_opportunities(gated.kept, history_summary="agency directories (Shopify Partners, Sortlist, Clutch)")
    except Exception as exc:  # noqa: BLE001
        scrape_done("agency_directories", error=str(exc))
        return {"ok": False, "error": str(exc)}
    scrape_done("agency_directories", hits=len(gated.kept), samples=gated.kept, errors=errors if not gated.kept else None)
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.write_text(str(int(time.time())), encoding="utf-8")
    note(f"Agency directories: {counts}, {len(unique)} unique, {len(gated.kept)} kept")
    return {"ok": True, "counts": counts, "unique": len(unique), "kept": len(gated.kept), "errors": errors[:6], **result}
