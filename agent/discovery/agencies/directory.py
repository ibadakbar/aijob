"""Agencies to pitch white-label / overflow work to — from GoodFirms directory pages.

Clutch blocks automated access (Cloudflare), so this reads GoodFirms, which serves
public schema.org data:
- directory pages (Shopify, React.js, React Native): name, profile link, hourly rate
- each agency's profile: website, country, published sales email, team size

Kept: agencies charging **$50+/hour** (they can resell your hours at a margin — the
under-$50 shops compete with you instead), **2–249 staff**, based in a target market.
Weekly, at most MAX_PROFILES profile reads per run.
"""

from __future__ import annotations

import json
import re
import time
import urllib.request
from datetime import date
from typing import Any

from agent.activity_log import note, scrape_done, scrape_start
from agent.models.opportunity import OpportunityRecord, make_opportunity_id, now_discovered
from agent.quality.contact_ladder import apply_contact_ladder_to_record
from agent.quality.pipeline import apply_quality_gates
from agent.scoring.scores import score_client
from agent.storage.excel_store import ExcelStore

DIRECTORIES = {
    "Shopify": "https://www.goodfirms.co/ecommerce-development-companies/shopify",
    "React.js": "https://www.goodfirms.co/directory/languages/top-software-development-companies/reactjs",
    "React Native": "https://www.goodfirms.co/directory/platform/app-development/react-native",
}
PAGES_PER_DIRECTORY = 2
MAX_PROFILES = 30
REFRESH_DAYS = 7
GOOD_RATES = ("$50 - $99", "$100 - $149", "$150 - $199", "$200 - $300", "$300+")
GOOD_SIZES = ("2 - 9", "10 - 49", "50 - 249")
# ISO codes of the target markets (CLAUDE.md geographies + wider EU/EEA)
TARGET_CC = {
    "us", "ca", "gb", "uk", "ie", "au", "nz", "de", "nl", "se", "fi", "dk", "no", "be", "cz", "ch",
    "sg", "ae", "sa", "qa", "fr", "es", "pt", "it", "at", "pl", "ee", "lt", "lv", "lu", "is", "si", "sk",
}
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"
_LD = re.compile(r'<script type="application/ld\+json">(.*?)</script>', re.S)


def _get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": _UA})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", "replace")


def _ld_blocks(page: str) -> list[Any]:
    out = []
    for m in _LD.finditer(page):
        try:
            out.append(json.loads(m.group(1)))
        except ValueError:
            continue
    return out


def parse_directory(page: str) -> list[dict[str, str]]:
    """schema.org ItemList on a directory page -> [{name, profile, rate}]."""
    out = []
    for block in _ld_blocks(page):
        items = []
        for node in block if isinstance(block, list) else [block]:
            if isinstance(node, dict) and node.get("@type") == "ItemList":
                items += node.get("itemListElement") or []
            for g in (node.get("@graph") or []) if isinstance(node, dict) else []:
                if isinstance(g, dict) and g.get("@type") == "ItemList":
                    items += g.get("itemListElement") or []
        for it in items:
            item = (it or {}).get("item") or {}
            url = str(item.get("url") or "")
            if "goodfirms.co/company/" in url and item.get("name"):
                out.append({"name": str(item["name"]), "profile": url, "rate": str(item.get("priceRange") or "")})
    return out


def parse_profile(page: str) -> dict[str, Any]:
    """Website, countries, published email, rate and team size from a profile page."""
    info: dict[str, Any] = {"website": "", "countries": [], "email": "", "rate": "", "size": "", "description": ""}
    for block in _ld_blocks(page):
        nodes = block.get("@graph") if isinstance(block, dict) and block.get("@graph") else [block]
        for n in nodes if isinstance(nodes, list) else []:
            if not isinstance(n, dict) or n.get("@type") not in ("LocalBusiness", "ProfessionalService", "Organization"):
                continue
            if "goodfirms.co" in str(n.get("url") or ""):
                continue  # GoodFirms' own organisation block
            info["website"] = info["website"] or str(n.get("url") or "")
            info["description"] = info["description"] or str(n.get("description") or "")
            info["rate"] = info["rate"] or str(n.get("priceRange") or "")
            addrs = n.get("address") or []
            for a in addrs if isinstance(addrs, list) else [addrs]:
                cc = str((a or {}).get("addressCountry") or "").lower()
                if cc and cc not in info["countries"]:
                    info["countries"].append(cc)
            cps = n.get("contactPoint") or []
            for cp in cps if isinstance(cps, list) else [cps]:
                em = str((cp or {}).get("email") or "").strip()
                if em and not info["email"]:
                    info["email"] = em
    m = re.search(r"<b[^>]*>\s*([\d,]+\s*-\s*[\d,]+|[\d,]+\+)\s*</b>\s*(?:<[^>]+>\s*)*Employees", page)
    if m:
        info["size"] = re.sub(r"\s+", " ", m.group(1)).strip()
    return info


def eligible(listing: dict[str, str], info: dict[str, Any]) -> tuple[bool, str]:
    rate = info.get("rate") or listing.get("rate") or ""
    if rate not in GOOD_RATES:
        return False, f"rate {rate or '?'} (needs $50+/hr to resell your hours)"
    if info.get("size") and info["size"] not in GOOD_SIZES:
        return False, f"size {info['size']}"
    countries = info.get("countries") or []
    if not countries or countries[0] not in TARGET_CC:
        return False, f"based in {countries[0] if countries else '?'}"
    if not info.get("website"):
        return False, "no website"
    return True, ""


def _homepage(url: str) -> str:
    """'https://x.com/go?utm_source=goodfirms' -> 'https://x.com' (no tracking paths)."""
    from urllib.parse import urlparse

    p = urlparse(url)
    return f"{p.scheme or 'https'}://{p.netloc}" if p.netloc else url.rstrip("/")


def to_record(
    listing: dict[str, str], info: dict[str, Any], specialty: str, *, source: str = "GoodFirms"
) -> OpportunityRecord:
    website = _homepage(str(info.get("website") or ""))
    title = f"White-label / overflow {specialty} development partner"
    cc = (info.get("countries") or [""])[0].upper()
    rec = OpportunityRecord(
        id=make_opportunity_id("agency", listing["name"], title, website),
        opportunity_type="agency",
        company=listing["name"][:120],
        role_or_title=title,
        description=(
            f"{info.get('description') or ''}\n\n{specialty} agency, {info.get('size') or '?'} staff, "
            f"rate {info.get('rate') or listing.get('rate') or 'not listed'}/hr, based in {cc or '?'}. "
            f"Published sales email: {info.get('email') or 'none'}.\n"
            f"Source: {source} {specialty} directory ({listing['profile']})."
        )[:3000],
        required_skills=specialty,
        country=cc,
        location=cc,
        remote_type="remote",
        salary_or_budget=str(info.get("rate") or listing.get("rate") or ""),
        source_name="agency_directory" if source == "GoodFirms" else f"agency_{source.lower().replace(' ', '_')}",
        source_url=listing["profile"],
        company_website=website,
        intent_classification="POTENTIAL_FIT",
        evidence=(
            f"{source} profile: {specialty} agency"
            + (f" charging {info.get('rate') or listing.get('rate')}/hr" if (info.get("rate") or listing.get("rate")) else "")
            + f" with {info.get('size') or '?'} staff — can resell remote developer hours at a margin"
        ),
        discovered_date=now_discovered(),
        last_verified=date.today().isoformat(),
        status="new",
        next_action="partnership_pitch",
    )
    contacts = []
    if info.get("email"):
        contacts.append(
            {"type": "email", "value": info["email"], "verification_status": "PUBLIC_UNVERIFIED",
             "notes": f"published on the agency's {source} profile"}
        )
    apply_contact_ladder_to_record(rec, contacts=contacts)
    return score_client(rec)


def run_agency_directory(store: ExcelStore | None = None, *, force: bool = False) -> dict[str, Any]:
    """Weekly: agencies from GoodFirms Shopify / React / React Native directories."""
    from agent.profile.workspace import workspace_dir

    store = store or ExcelStore()
    stamp = workspace_dir() / "tmp" / ".last_agency_directory"
    try:
        if not force and time.time() - stamp.stat().st_mtime < REFRESH_DAYS * 86400:
            return {"ok": True, "skipped": "not_due"}
    except OSError:
        pass
    scrape_start("agency_directory", note="GoodFirms Shopify / React / React Native agencies ($50+/hr, target markets)")
    errors: list[str] = []
    listings: list[tuple[str, dict[str, str]]] = []
    seen: set[str] = set()
    for specialty, base in DIRECTORIES.items():
        for page in range(1, PAGES_PER_DIRECTORY + 1):
            try:
                rows = parse_directory(_get(base + (f"?page={page}" if page > 1 else "")))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{specialty} p{page}: {exc}")
                break
            for r in rows:
                if r["profile"] not in seen:
                    seen.add(r["profile"])
                    listings.append((specialty, r))
            time.sleep(1.0)
    # Only open profiles whose list rate already qualifies (saves requests)
    candidates = [(s, r) for s, r in listings if r.get("rate") in GOOD_RATES]
    records: list[OpportunityRecord] = []
    skipped: dict[str, int] = {}
    for specialty, r in candidates[:MAX_PROFILES]:
        time.sleep(1.0)
        try:
            info = parse_profile(_get(r["profile"]))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"profile {r['name']}: {exc}")
            continue
        ok, why = eligible(r, info)
        if not ok:
            key = why.split(" (")[0].split(" ")[0]
            skipped[key] = skipped.get(key, 0) + 1
            continue
        records.append(to_record(r, info, specialty))
    try:
        gated = apply_quality_gates(records, existing_rows=store.load_all_opportunities(), enforce_path=False)
        result = store.upsert_opportunities(gated.kept, history_summary="agency directory (GoodFirms)")
    except Exception as exc:  # noqa: BLE001
        scrape_done("agency_directory", error=str(exc))
        return {"ok": False, "error": str(exc)}
    scrape_done("agency_directory", hits=len(gated.kept), samples=gated.kept, errors=errors if not gated.kept else None)
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.write_text(str(int(time.time())), encoding="utf-8")
    note(
        f"Agency directory: {len(listings)} listed, {len(candidates)} at $50+/hr, "
        f"{len(records)} eligible, {len(gated.kept)} kept (skipped: {skipped})"
    )
    return {
        "ok": True,
        "listed": len(listings),
        "rate_ok": len(candidates),
        "eligible": len(records),
        "kept": len(gated.kept),
        "skipped": skipped,
        "errors": errors[:5],
        **result,
    }
