"""Public-sector tenders for software / web / app work — UK and EU (free official APIs).

- UK Contracts Finder (OCDS search, mostly smaller contracts) and UK Find a Tender
  (OCDS, larger): GET, no key. Buyer contact email is published in the notice.
- EU TED (api.ted.europa.eu v3, POST search with an expert query, no key).

Kept: open tenders published in the last DAYS days whose CPV code is IT services /
software (72…, 48…) or whose title says website / web app / software development,
with a value at or under MAX_GBP / MAX_EUR (small enough for a freelancer or a small
team; unknown values kept). TED: only countries where English bids are common
(most EU tenders must be answered in the local language).

Real budgets and deadlines, but bids need paperwork: these are "contract" leads.
"""

from __future__ import annotations

import json
import re
import urllib.request
from datetime import date, timedelta
from typing import Any
from urllib.parse import urlencode

from ._lead_builder import build_post_lead
from .base import FetchResult, LeadSourceAdapter, SourceMeta

DAYS = 14
MAX_GBP = 250_000
MAX_EUR = 500_000
CF_URL = "https://www.contractsfinder.service.gov.uk/Published/Notices/OCDS/Search"
FTS_URL = "https://www.find-tender.service.gov.uk/api/1.0/ocdsReleasePackages"
TED_URL = "https://api.ted.europa.eu/v3/notices/search"
TED_CPV = ("72000000", "72200000", "72212000", "72212200", "72413000", "72400000", "48000000", "72230000")
TED_COUNTRIES = {"IRL", "MLT", "NLD", "SWE", "DNK", "FIN", "EST", "LUX", "NOR", "ISL", "CYP"}
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"

_SOFTWARE_CPV = re.compile(r"^(72|48)")
_SOFTWARE_WORDS = re.compile(
    r"(?i)\b(website|web\s*site|web\s*(?:app|application|portal|platform|development)|"
    r"software\s+development|app\s+development|mobile\s+app|digital\s+(?:platform|service|portal)|"
    r"front[-\s]?end|react|cms|e-?commerce|online\s+(?:portal|platform|booking))\b"
)
_NOT_DEV = re.compile(
    r"(?i)\b(licen[cs]es?|hardware|hosting\s+only|telephony|printers?|managed\s+print|network\s+cabling|"
    r"cctv|laptops?|desktops?|servers?\s+supply|microsoft\s+365\s+licen|photocopy\w*|multi-?function|"
    r"real\s+estate|grounds?\s+maintenance|cleaning|catering|construction|vehicles?|fuel)\b"
)


# TED English titles read "<Country> – <CPV main description> – <subject>"
_TED_IT = re.compile(
    r"(?i)\b(it\s+services|software|web|digital|app(?:lication)?s?|programming|portal|platform|"
    r"system\s+(?:development|implementation)|e-?commerce)\b"
)


def _get_json(url: str, timeout: int = 120) -> dict[str, Any]:
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _post_json(url: str, body: dict[str, Any], timeout: int = 60) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"User-Agent": _UA, "Accept": "application/json", "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", "replace"))


def _cpvs(tender: dict[str, Any]) -> list[str]:
    out = [str((tender.get("classification") or {}).get("id") or "")]
    for item in tender.get("items") or []:
        out.append(str((item.get("classification") or {}).get("id") or ""))
        out += [str(c.get("id") or "") for c in item.get("additionalClassifications") or []]
    return [c for c in out if c]


def is_software_tender(title: str, description: str, cpvs: list[str]) -> bool:
    """Main CPV code (first) is IT/software, or the *title* names web/software work.
    Lot-level codes are ignored: big mixed notices list IT somewhere in their lots."""
    if _NOT_DEV.search(title):
        return False
    main = cpvs[0] if cpvs else ""
    return bool(_SOFTWARE_CPV.match(main)) or bool(_SOFTWARE_WORDS.search(title))


def notice_url(rel: dict[str, Any], source: str, notice_base: str) -> str:
    """Public notice page. Contracts Finder release ids are '<notice uuid>-<n>'."""
    rid = str(rel.get("id") or "")
    if source == "tenders_uk_cf":
        return notice_base + re.sub(r"-\d+$", "", rid)
    # Find a Tender release ids look like '012345-2026' (the notice number) + suffix
    m = re.match(r"(\d{6}-\d{4})", rid)
    if m:
        return notice_base + m.group(1)
    return str(rel.get("uri") or notice_base)


def ocds_release_to_lead(rel: dict[str, Any], *, source: str, notice_base: str):
    t = rel.get("tender") or {}
    title = str(t.get("title") or "").strip()
    desc = str(t.get("description") or "").strip()
    if not title or str(t.get("status") or "active") not in ("active", "planning", ""):
        return None
    if not is_software_tender(title, desc, _cpvs(t)):
        return None
    value = t.get("value") or {}
    amount = value.get("amount")
    if isinstance(amount, (int, float)) and amount > MAX_GBP:
        return None
    buyer = next((p for p in rel.get("parties") or [] if "buyer" in (p.get("roles") or [])), {}) or rel.get("buyer") or {}
    contact = buyer.get("contactPoint") or {}
    deadline = str((t.get("tenderPeriod") or {}).get("endDate") or "")[:10]
    if deadline and deadline < date.today().isoformat():
        return None
    url = notice_url(rel, source, notice_base)
    budget = f"{value.get('currency') or 'GBP'} {amount:,.0f}" if isinstance(amount, (int, float)) else ""
    body = (
        f"{desc[:3000]}\n\nBuyer: {buyer.get('name') or '?'}"
        f"\nDeadline: {deadline or '?'}  Value: {budget or 'not stated'}"
        + (f"\nContact: {contact.get('name') or ''} {contact.get('email') or ''}".rstrip() if contact else "")
    )
    lead = build_post_lead(
        source=source,
        company=str(buyer.get("name") or "UK public buyer")[:80],
        title=f"Tender: {title}"[:200],
        body=body,
        url=url,
        published=str(rel.get("date") or "")[:10] or None,
        budget=budget,
        evidence_summary=f"Open UK public tender for software/web work (deadline {deadline or '?'})",
        raw={"deadline": deadline, "value": amount, "buyer_email": contact.get("email") or "", "via": source},
        risks="Public tender: needs a formal bid by the deadline; check supplier eligibility (some need UK registration)",
    )
    if lead is not None:
        lead.lead_type = "contract"  # type: ignore[assignment]
        lead.next_action = f"Read the notice + documents; email the buyer with clarifying questions; bid before {deadline or 'the deadline'}."
    return lead


def ted_notice_to_lead(n: dict[str, Any]):
    countries = set(n.get("buyer-country") or [])
    if not countries & TED_COUNTRIES:
        return None
    titles = n.get("notice-title") or {}
    title = str(titles.get("eng") or next(iter(titles.values()), "") or "").strip()
    names = n.get("buyer-name") or {}
    buyer = next((v[0] if isinstance(v, list) else v for v in names.values()), "") if names else ""
    values = [float(v) for v in n.get("estimated-value-lot") or [] if str(v).replace(".", "", 1).isdigit()]
    total = sum(values) if values else None
    if total is not None and total > MAX_EUR:
        return None
    deadlines = sorted(str(d)[:10] for d in n.get("deadline-receipt-tender-date-lot") or [])
    deadline = deadlines[0] if deadlines else ""
    if deadline and deadline < date.today().isoformat():
        return None
    if _NOT_DEV.search(title) or not _TED_IT.search(title):
        return None
    pub = str(n.get("publication-number") or "")
    url = f"https://ted.europa.eu/en/notice/-/detail/{pub}"
    lead = build_post_lead(
        source="tenders_eu_ted",
        company=str(buyer or "EU public buyer")[:80],
        title=f"Tender: {title}"[:200],
        body=f"{title}\nBuyer: {buyer} ({', '.join(sorted(countries))})\nDeadline: {deadline or '?'}  "
        f"Estimated value: {'EUR {:,.0f}'.format(total) if total else 'not stated'}\nTED notice {pub}: {url}",
        url=url,
        budget=f"EUR {total:,.0f}" if total else "",
        evidence_summary=f"Open EU tender (TED) for IT/software services in {', '.join(sorted(countries))}",
        raw={"deadline": deadline, "value": total, "countries": sorted(countries), "via": "ted"},
        risks="EU tender: check the bid language and eligibility in the notice; formal bid needed before the deadline",
    )
    if lead is not None:
        lead.lead_type = "contract"  # type: ignore[assignment]
        lead.next_action = "Open the TED notice, check language/eligibility, then decide whether to bid (alone or with a partner)."
    return lead


class TendersSource(LeadSourceAdapter):
    meta = SourceMeta(
        name="tenders",
        official_api=True,
        notes="UK Contracts Finder + Find a Tender (OCDS) and EU TED: open software/web tenders, small values.",
    )

    def fetch(self, criteria: Any, **kwargs: Any) -> FetchResult:
        leads, errors, seen = [], [], set()
        since = (date.today() - timedelta(days=DAYS)).isoformat()

        def add(lead):
            if lead and lead.id not in seen:
                seen.add(lead.id)
                leads.append(lead)

        # UK Contracts Finder (paged by "links.next" when present)
        url = f"{CF_URL}?{urlencode({'publishedFrom': since, 'stages': 'tender', 'limit': 100})}"
        for _ in range(4):
            try:
                data = _get_json(url, timeout=150)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"tenders contracts_finder: {exc}")
                break
            for rel in data.get("releases") or []:
                add(ocds_release_to_lead(rel, source="tenders_uk_cf",
                                         notice_base="https://www.contractsfinder.service.gov.uk/notice/"))
            nxt = (data.get("links") or {}).get("next")
            if not nxt:
                break
            url = nxt
        # UK Find a Tender
        url = f"{FTS_URL}?{urlencode({'stages': 'tender', 'updatedFrom': since + 'T00:00:00', 'limit': 100})}"
        for _ in range(5):
            try:
                data = _get_json(url, timeout=120)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"tenders find_a_tender: {exc}")
                break
            for rel in data.get("releases") or []:
                add(ocds_release_to_lead(rel, source="tenders_uk_fts",
                                         notice_base="https://www.find-tender.service.gov.uk/Notice/"))
            nxt = (data.get("links") or {}).get("next")
            if not nxt:
                break
            url = nxt
        # EU TED
        try:
            q = (
                f"classification-cpv IN ({' '.join(TED_CPV)}) AND "
                f"publication-date>={since.replace('-', '')} AND buyer-country IN ({' '.join(sorted(TED_COUNTRIES))})"
            )
            data = _post_json(
                TED_URL,
                {
                    "query": q,
                    "fields": ["notice-title", "buyer-name", "buyer-country", "deadline-receipt-tender-date-lot",
                               "estimated-value-lot", "publication-number"],
                    "limit": 100,
                },
            )
            for n in data.get("notices") or []:
                add(ted_notice_to_lead(n))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"tenders ted: {exc}")
        return FetchResult(leads=leads, errors=errors, meta={"since": since, "count": len(leads)})
