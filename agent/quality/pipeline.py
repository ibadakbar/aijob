"""Compose freshness + Path A/B + contact ladder before Excel write."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from agent.models.opportunity import OpportunityRecord, norm_key
from agent.quality.contact_ladder import apply_contact_ladder_to_record
from agent.quality.freshness import (
    MAX_LISTING_AGE_DAYS,
    enrich_posted_date,
    index_from_excel_rows,
    is_repeat,
    is_too_old,
    merge_external_seen,
    register_kept,
)
from agent.quality.geo_gate import geo_drop_reason
from agent.quality.path_gate import path_gate
from agent.quality.screening import (
    DEFAULT_AGENCIES,
    FilterAudit,
    HistoryIndex,
    TitleFilter,
    add_note,
    agency_signal,
    annual_salary_max,
    apply_warm_contact,
    audit_path,
    classify_tier,
    profile_is_web_stack,
    stack_verdict,
    employment_types,
    required_years,
    title_text,
)
from job_scraper.engine.location import canonical_country
try:
    from agent.scoring.scores import score_opportunity
except ImportError:  # pragma: no cover — Streamlit stale module cache
    from agent.scoring.scores import score_client, score_job

    def score_opportunity(rec):  # type: ignore[misc]
        otype = (getattr(rec, "opportunity_type", "") or "").lower()
        if otype in ("job", "contract"):
            return score_job(rec)
        return score_client(rec)

try:
    from job_scraper.engine.scam import (
        extract_published_emails,
        scam_flags,
        should_drop_scam,
    )
except ImportError:  # pragma: no cover
    extract_published_emails = None  # type: ignore[assignment]
    scam_flags = None  # type: ignore[assignment]
    should_drop_scam = None  # type: ignore[assignment]


@dataclass
class GateResult:
    kept: list[OpportunityRecord] = field(default_factory=list)
    dropped: list[dict[str, str]] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)


def _language_drop(rec: OpportunityRecord) -> str:
    """'' to keep; else why the listing needs a language the user doesn't speak."""
    try:
        from agent.quality.language_gate import language_drop_reason

        spoken = ["English"]
        try:
            from agent.profile.loader import get_active_profile

            prof = get_active_profile()
            if not getattr(prof, "skip_other_languages", True):
                return ""
            spoken = list(getattr(prof, "languages", None) or ["English"])
        except Exception:  # noqa: BLE001
            pass
        text = " ".join(
            str(getattr(rec, a, "") or "")
            for a in ("role_or_title", "description", "evidence", "notes")
        )
        return language_drop_reason(text, spoken)
    except Exception:  # noqa: BLE001
        return ""


# Reserved test domains (RFC 2606/6761) — sample data, never a real listing.
_TEST_HOST = re.compile(
    r"(?i)^https?://(?:[^/]+\.)?[^/.:]+\.(?:test|example|invalid|localhost)(?:[:/]|$)"
)


def is_test_listing(rec: OpportunityRecord) -> bool:
    """True for built-in sample/fixture data that must never reach the user's sheet."""
    if str(getattr(rec, "source_name", "") or "").strip().lower() == "fixture":
        return True
    return bool(_TEST_HOST.match(str(rec.source_url or "").strip()))


def apply_quality_gates(
    records: list[OpportunityRecord],
    *,
    existing_rows: list[OpportunityRecord] | None = None,
    kill_days: int = 14,
    max_age_days: int = MAX_LISTING_AGE_DAYS,
    enforce_path: bool = True,
    check_mx: bool = False,
    allow_excel_refresh: bool = True,
) -> GateResult:
    """Filter + enrich records. Call before upsert_opportunities."""
    index = index_from_excel_rows(existing_rows or [])
    excel_urls = set(index.get("urls") or set())
    excel_pairs = set(index.get("pairs") or set())
    merge_external_seen(index)

    result = GateResult()
    counts = {
        "input": len(records),
        "kept": 0,
        "drop_repeat": 0,
        "drop_stale": 0,
        "drop_geo": 0,
        "drop_language": 0,
        "drop_title": 0,
        "drop_seniority": 0,
        "drop_years": 0,
        "drop_stack_missing": 0,
        "drop_employment_type": 0,
        "drop_salary": 0,
        "drop_agency": 0,
        "drop_path": 0,
        "drop_scam": 0,
        "drop_test_data": 0,
        "drop_inferred_email": 0,
        "drop_no_signal": 0,
        "flag_repost": 0,
        "flag_agency": 0,
        "warm_contact": 0,
    }
    screen = _Screen.load()
    history = HistoryIndex(existing_rows or [])
    uk_register = _UkRegister()
    nl_register = _NlRegister()

    for rec in records:
        url = (rec.source_url or "").rstrip("/")
        if is_test_listing(rec):
            counts["drop_test_data"] += 1
            result.dropped.append(
                {"company": rec.company, "title": rec.role_or_title, "reason": "test_data", "url": url}
            )
            continue
        pair = (norm_key(rec.company), norm_key(rec.role_or_title))
        in_excel = (url and url in excel_urls) or (pair in excel_pairs and pair != ("", ""))

        # One country label per listing ("AD" → Multiple, "US" → United States)
        canon = canonical_country(rec.country or "", rec.location or "")
        if canon:
            rec.country = canon

        # Infer posted date (LinkedIn snowflake / "4mo") before age + dedupe checks
        enrich_posted_date(rec)

        # Scam heuristics (2+ flags → drop; 1 flag → warn in evidence)
        if scam_flags is not None and should_drop_scam is not None:
            emails = []
            if extract_published_emails is not None:
                emails = extract_published_emails(
                    rec.description or "",
                    rec.evidence or "",
                    getattr(rec, "contact_email", "") or "",
                )
            flags = scam_flags(
                title=rec.role_or_title or "",
                description=rec.description or "",
                emails=emails,
                has_apply_path=bool(url),
            )
            if should_drop_scam(flags):
                counts["drop_scam"] += 1
                result.dropped.append(
                    {
                        "company": rec.company,
                        "title": rec.role_or_title,
                        "reason": f"scam:{','.join(flags)}",
                        "url": url,
                    }
                )
                continue
            if flags:
                note = f"scam_warn={','.join(flags)}"
                if rec.evidence:
                    if "scam_warn=" not in rec.evidence:
                        rec.evidence = f"{rec.evidence} | {note}"[:800]
                else:
                    rec.evidence = note

        # Hard geo block — no India / India-primary listings
        geo_why = geo_drop_reason(rec)
        if geo_why:
            counts["drop_geo"] += 1
            result.dropped.append(
                {"company": rec.company, "title": rec.role_or_title, "reason": geo_why, "url": url}
            )
            continue

        # Profile screening for jobs: title, level, years, type, salary, agency
        is_job = (rec.opportunity_type or "").lower() in ("job", "contract")
        if is_job and screen.enabled:
            why = screen.check(rec)
            if why:
                bucket = "drop_" + why.split(":")[0].replace("title_negative", "title").replace(
                    "title_no_positive_match", "title"
                )
                counts[bucket if bucket in counts else "drop_title"] += 1
                result.dropped.append(
                    {"company": rec.company, "title": rec.role_or_title, "reason": why, "url": url}
                )
                continue

        # Needs a local language the user doesn't speak (posting in Italian, "fluent German required")
        lang_why = _language_drop(rec)
        if lang_why:
            counts["drop_language"] += 1
            result.dropped.append(
                {"company": rec.company, "title": rec.role_or_title, "reason": lang_why, "url": url}
            )
            continue

        # Hard 3-month ceiling — even for Excel refresh (do not keep stale rows alive)
        stale, stale_why = is_too_old(rec, max_age_days=max_age_days)
        if stale:
            counts["drop_stale"] += 1
            result.dropped.append(
                {"company": rec.company, "title": rec.role_or_title, "reason": stale_why, "url": url}
            )
            continue

        # Contact ladder first (strip inferred emails)
        verdict = apply_contact_ladder_to_record(rec, check_mx=check_mx)
        if verdict.drop:
            counts["drop_inferred_email"] += 1
            result.dropped.append(
                {"company": rec.company, "title": rec.role_or_title, "reason": verdict.drop_reason}
            )
            continue

        if enforce_path:
            keep, reason, _path = path_gate(rec)
            if not keep:
                counts["drop_path"] += 1
                result.dropped.append(
                    {"company": rec.company, "title": rec.role_or_title, "reason": reason, "url": url}
                )
                continue

        if not in_excel or not allow_excel_refresh:
            drop, why = is_repeat(rec, index, kill_days=kill_days, max_age_days=max_age_days)
            # is_repeat treats excel urls as seen — override when refreshing Excel rows
            if drop and in_excel and allow_excel_refresh and why in (
                "seen_url",
                "seen_company_title",
                "seen_fingerprint",
            ):
                drop = False
            if drop and why.startswith("stale_"):
                counts["drop_stale"] += 1
                result.dropped.append(
                    {"company": rec.company, "title": rec.role_or_title, "reason": why, "url": url}
                )
                continue
            if drop and not in_excel:
                counts["drop_repeat"] += 1
                result.dropped.append(
                    {"company": rec.company, "title": rec.role_or_title, "reason": why, "url": url}
                )
                continue

        if is_job:
            # Same company + role under another URL within 90 days = repost / ghost risk
            n = history.repost_count(rec) if not in_excel else 0
            if n:
                add_note(rec, f"repost={n} other listing(s) in 90d")
                counts["flag_repost"] += 1
            if screen.agency_note:
                counts["flag_agency"] += 1
        # A saved contact at the same company beats a cold search
        warm = history.warm_contact(rec)
        if warm is not None and warm.id != rec.id and apply_warm_contact(rec, warm):
            counts["warm_contact"] += 1

        # UK licensed-sponsor register: evidence the employer CAN sponsor (never
        # admits a row on its own; the listing must still say so for onsite)
        if is_job and _is_uk(rec) and uk_register.on(rec.company):
            add_note(rec, "uk_sponsor_register=yes")
            counts["uk_register"] = counts.get("uk_register", 0) + 1
        # Netherlands IND recognised-sponsor register (same rule: evidence, not admission)
        if is_job and _is_nl(rec) and nl_register.on(rec.company):
            add_note(rec, "nl_sponsor_register=yes")
            counts["nl_register"] = counts.get("nl_register", 0) + 1

        # Rescore with hireability rules
        score_opportunity(rec)

        # Kill scrapey "maybe" with no contact and weak intent (clients/founders)
        otype = (rec.opportunity_type or "").lower()
        if otype in ("client", "founder", "freelance") and (rec.intent_classification or "") in (
            "",
            "POTENTIAL_FIT",
        ):
            if not rec.contact_email and not rec.linkedin_url and not rec.source_url:
                counts["drop_no_signal"] += 1
                result.dropped.append(
                    {
                        "company": rec.company,
                        "title": rec.role_or_title,
                        "reason": "no_demand_no_contact",
                    }
                )
                continue

        register_kept(rec, index)
        result.kept.append(rec)
        counts["kept"] += 1

    result.stats = counts
    screen.save_audit()
    if records:
        try:
            from agent.quality.source_yield import record_gate_run

            record_gate_run(records, result)
        except Exception:  # noqa: BLE001
            pass
    return result


class _Screen:
    """Profile screening, built once per gate run."""

    def __init__(self, prof: Any) -> None:
        self.prof = prof
        self.enabled = prof is not None and bool(
            getattr(prof, "target_titles", None) or getattr(prof, "skills", None)
        )
        self.titles = TitleFilter.from_profile(prof) if self.enabled else None
        self.levels = {x.lower() for x in (getattr(prof, "experience_levels", None) or [])}
        self.years = float(getattr(prof, "years_of_experience", 0) or 0)
        self.etypes = {x.lower() for x in (getattr(prof, "employment_types", None) or [])}
        self.min_salary = dict(getattr(prof, "min_salary_by_currency", None) or {})
        cfg = _screening_config()
        self.agency_mode = str(cfg.get("agency_mode") or "flag")
        self.years_slack = int(cfg.get("years_drop_above", 3))
        # Generic titles must show the web stack in the JD (off for non-web profiles)
        self.stack_check = bool(cfg.get("stack_check", True)) and self.enabled and profile_is_web_stack(prof)
        self.agencies = list(cfg.get("agencies") or []) + list(DEFAULT_AGENCIES)
        self.audit = FilterAudit()
        self.agency_note = ""

    @classmethod
    def load(cls) -> "_Screen":
        try:
            from agent.profile.loader import get_active_profile

            return cls(get_active_profile())
        except Exception:  # noqa: BLE001
            return cls(None)

    def check(self, rec: OpportunityRecord) -> str:
        """'' to keep; else a drop reason. May add notes/flags to ``rec``."""
        self.agency_note = ""
        title = title_text(rec)
        keep, why, hits = self.titles.verdict(title) if self.titles else (True, "", [])
        if not keep:
            self.audit.drop(why, rec.role_or_title or "")
            return why
        self.audit.keep(hits)
        if why.startswith("title_mixed_stack:"):
            add_note(rec, "mixed_stack=" + why.split(":", 1)[1])

        if self.stack_check:
            stack = stack_verdict(rec)
            if stack == "missing":
                self.audit.drop("stack_missing", rec.role_or_title or "")
                return "stack_missing:JD names no React/Next.js/TypeScript/Node stack"
            if stack == "unverified":
                add_note(rec, "stack_unverified")

        tier = classify_tier(rec.role_or_title or "")
        if self.levels and tier != "mid" and tier not in self.levels:
            self.audit.drop(f"seniority:{tier}", rec.role_or_title or "")
            return f"seniority:{tier} not in {sorted(self.levels)}"

        need = required_years(rec.description or "")
        if need is not None and self.years:
            if need >= self.years + self.years_slack:
                self.audit.drop("years", rec.role_or_title or "")
                return f"years:JD asks {need}+ yrs, profile has {self.years:g}"
            if need > self.years:
                add_note(rec, f"above_band: JD asks {need}+ yrs")

        if self.etypes:
            found = employment_types(rec)
            if found and not (found & self.etypes):
                self.audit.drop("employment_type", rec.role_or_title or "")
                return f"employment_type:{','.join(sorted(found))}"

        if self.min_salary:
            top, cur = annual_salary_max(rec)
            floor = self.min_salary.get(cur) if cur else None
            if top is not None and floor and top < floor:
                self.audit.drop("salary", rec.role_or_title or "")
                return f"salary:{top:,.0f} {cur} < {floor:,.0f}"

        agency = agency_signal(rec, self.agencies)
        if agency:
            if self.agency_mode == "skip":
                self.audit.drop("agency", rec.role_or_title or "")
                return f"agency:{agency}"
            add_note(rec, agency)
            self.agency_note = agency
        return ""

    def save_audit(self) -> None:
        if not self.enabled:
            return
        try:
            self.audit.save(audit_path())
        except OSError:
            pass


def _is_uk(rec: OpportunityRecord) -> bool:
    c = (rec.country or "").strip().lower()
    if c in ("gb", "uk", "united kingdom", "england", "scotland", "wales"):
        return True
    return not c and bool(re.search(r"\b(united kingdom|london|manchester|edinburgh|uk)\b", rec.location or "", re.I))


def _is_nl(rec: OpportunityRecord) -> bool:
    c = (rec.country or "").strip().lower()
    if c in ("nl", "netherlands", "the netherlands", "holland"):
        return True
    return not c and bool(
        re.search(r"\b(netherlands|amsterdam|rotterdam|utrecht|eindhoven|the hague|den haag)\b", rec.location or "", re.I)
    )


class _NlRegister:
    """Loads the IND recognised-sponsor register on first NL row (cached weekly)."""

    def __init__(self) -> None:
        self._names: Any = None

    def on(self, company: str) -> bool:
        if self._names is None:
            try:
                from job_scraper.engine.nl_sponsors import ensure_register, load_sponsor_names

                ensure_register()
                self._names = load_sponsor_names()
            except Exception:  # noqa: BLE001
                self._names = frozenset()
        if not self._names:
            return False
        from job_scraper.engine.nl_sponsors import company_on_nl_register

        return company_on_nl_register(company, self._names)


class _UkRegister:
    """Loads the GOV.UK sponsor register on first UK row (download cached weekly)."""

    def __init__(self) -> None:
        self._names: Any = None

    def on(self, company: str) -> bool:
        if self._names is None:
            try:
                from job_scraper.engine.uk_sponsors import ensure_register, load_sponsor_names

                ensure_register()
                self._names = load_sponsor_names()
            except Exception:  # noqa: BLE001
                self._names = frozenset()
        if not self._names:
            return False
        from job_scraper.engine.uk_sponsors import company_on_uk_register

        return company_on_uk_register(company, self._names)


def _screening_config() -> dict[str, Any]:
    try:
        import yaml
        from pathlib import Path

        p = Path(__file__).resolve().parents[1] / "config" / "default.yaml"
        cfg = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001
        cfg = {}
    return dict((cfg.get("quality") or {}).get("screening") or {})
