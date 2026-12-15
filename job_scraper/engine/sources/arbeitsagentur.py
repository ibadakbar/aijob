"""Bundesagentur für Arbeit — Germany's federal job board (public Jobsuche API).

Search: GET rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs  (header
X-API-Key: jobboerse-jobsuche — the public key the official app uses).
Details: GET …/pc/v4/jobdetails/<base64(referenznummer)> → full description.

Only **English-titled** developer jobs from the last 14 days are read, and listings that
require German (fließend / verhandlungssicher / C1 …) are dropped — German is not on the
candidate's language list. Germany is onsite/hybrid mostly, so the normal Path B gate
still needs sponsorship / relocation wording in the listing.
"""

from __future__ import annotations

import base64
import re
from typing import Any

from ..model import NormalizedJob
from ..normalize import detect_workplace, strip_html, title_matches_roles
from ..sponsorship import classify_sponsorship
from .base import FetchResult, SourceAdapter, SourceMeta

BASE = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service"
HEADERS = {
    "User-Agent": "Jobsuche/2.9.2 (de.arbeitsagentur.jobboerse; build:1077; iOS 15.1.0) Alamofire/5.4.4",
    "X-API-Key": "jobboerse-jobsuche",
}
DEFAULT_QUERIES = ("React Developer", "Full Stack Developer", "Frontend Developer", "Software Engineer TypeScript", "Next.js")
PUBLISHED_DAYS = 14
MAX_DETAILS = 30
JOB_PAGE = "https://www.arbeitsagentur.de/jobsuche/jobdetail/{ref}"

_GERMAN_TITLE = re.compile(
    r"(?i)\b(entwickler|mitarbeiter|leiter|berater|ingenieur|fachinformatiker|werkstudent|ausbildung|"
    r"praktik|sachbearbeiter|referent|anwendungsbetreuer|informatiker|kaufmann|stellv)\w*|\(m/w/d\)|\(w/m/d\)"
)
_GERMAN_REQUIRED = re.compile(
    r"(?i)(fließend\w*|sehr\s+gute?|verhandlungssicher\w*|ausgezeichnete?|exzellente?)\s+deutsch|"
    r"deutsch\w*\s*(?:kenntnisse\s*)?\(?\s*(?:c1|c2|b2|muttersprach)|"
    r"(?:fluent|native|business[-\s]level|proficient)\s+(?:in\s+)?german|german\s*\(?\s*(?:c1|c2|b2)\b|"
    r"german\s+(?:is\s+)?(?:required|mandatory|a\s+must)"
)


def _get_json(path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    import requests

    r = requests.get(BASE + path, params=params, headers=HEADERS, timeout=30)
    r.raise_for_status()
    return r.json()


def english_title(title: str) -> bool:
    return bool(title) and not _GERMAN_TITLE.search(title)


def needs_german(text: str) -> bool:
    return bool(_GERMAN_REQUIRED.search(text or ""))


def _location(item: dict[str, Any]) -> str:
    for loc in item.get("stellenlokationen") or []:
        adr = (loc or {}).get("adresse") or {}
        if adr.get("ort"):
            return f"{adr['ort']}, Germany"
    return "Germany"


class ArbeitsagenturSource(SourceAdapter):
    meta = SourceMeta(
        name="arbeitsagentur",
        official_api=True,
        notes="Bundesagentur für Arbeit Jobsuche API — English-titled developer jobs in Germany, German-required dropped.",
    )

    def fetch(
        self,
        *,
        role_filter: bool = True,
        max_jobs: int = 40,
        queries: list[str] | None = None,
        **_: Any,
    ) -> FetchResult:
        jobs: list[NormalizedJob] = []
        errors: list[str] = []
        seen: set[str] = set()
        candidates: list[dict[str, Any]] = []
        for q in queries or DEFAULT_QUERIES:
            try:
                data = _get_json(
                    "/pc/v6/jobs",
                    {"was": q, "angebotsart": 1, "veroeffentlichtseit": PUBLISHED_DAYS, "size": 50, "page": 1},
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"arbeitsagentur {q!r}: {exc}")
                continue
            for it in data.get("ergebnisliste") or []:
                ref = str(it.get("referenznummer") or it.get("refnr") or "")
                title = str(it.get("stellenangebotsTitel") or it.get("titel") or "").strip()
                if not ref or ref in seen or not english_title(title):
                    continue
                if role_filter and not title_matches_roles(title):
                    continue
                seen.add(ref)
                candidates.append(it)

        dropped_german = 0
        for it in candidates[:MAX_DETAILS]:
            if len(jobs) >= max_jobs:
                break
            ref = str(it.get("referenznummer") or it.get("refnr"))
            title = str(it.get("stellenangebotsTitel") or "").strip()
            try:
                d = _get_json(f"/pc/v4/jobdetails/{base64.b64encode(ref.encode()).decode()}")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"arbeitsagentur details {ref}: {exc}")
                continue
            desc = strip_html(str(d.get("stellenangebotsBeschreibung") or ""))
            if needs_german(desc):
                dropped_german += 1
                continue
            loc = _location(it)
            url = str(d.get("allianzpartnerUrl") or d.get("externeUrl") or "") or JOB_PAGE.format(ref=ref)
            if url and not url.startswith("http"):
                url = "https://" + url
            jobs.append(
                NormalizedJob(
                    title=title,
                    company=str(it.get("firma") or d.get("firma") or "Employer (Bundesagentur)").strip(),
                    url=url,
                    source="arbeitsagentur",
                    location=loc,
                    country="DE",
                    workplace=detect_workplace(loc, desc),
                    published_date=str(it.get("datumErsteVeroeffentlichung") or "")[:10] or None,
                    description=desc + f"\n\nBundesagentur für Arbeit listing {ref}: {JOB_PAGE.format(ref=ref)}",
                    sponsorship=classify_sponsorship(desc, source_url=url),
                    status="open",
                    source_job_id=ref,
                    raw={"board": "arbeitsagentur", "ref": ref},
                )
            )
        return FetchResult(
            jobs=jobs,
            errors=errors,
            meta={"candidates": len(candidates), "dropped_german_required": dropped_german},
        )
