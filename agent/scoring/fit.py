"""1-5 fit score + action band for job listings (zero LLM).

Modelled on career-ops' prescore.mjs + lib/score-action.mjs (MIT): a cheap,
explainable score from signals already in the record and the active profile,
mapped to ONE action table so the dashboard grade, sort order and
"next action" never disagree.

Band table (the only score→action mapping):

    4.5 - 5.0  Strong apply   grade A
    4.0 - 4.4  Apply          grade B
    3.0 - 3.9  Maybe          grade C
    below 3.0  Skip           grade Low
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Optional

from agent.models.opportunity import OpportunityRecord

BANDS: list[tuple[float, str, str]] = [
    (4.5, "Strong apply", "A"),
    (4.0, "Apply", "B"),
    (3.0, "Maybe", "C"),
    (0.0, "Skip", "Low"),
]


def band_for(score: float) -> tuple[str, str]:
    for floor, label, grade in BANDS:
        if score >= floor:
            return label, grade
    return "Skip", "Low"


@dataclass
class Fit:
    score: float
    band: str
    grade: str
    signals: dict[str, float] = field(default_factory=dict)
    flags: list[str] = field(default_factory=list)

    def summary(self) -> str:
        sig = " ".join(f"{k}={v:.2f}" for k, v in self.signals.items())
        flags = f" flags={','.join(self.flags)}" if self.flags else ""
        return f"fit={self.score:.1f} ({self.band}) {sig}{flags}"


_STACK_TITLE = re.compile(
    r"\b(react(?:\.?js)?|next\.?js|typescript|javascript|node(?:\.?js)?|full[\s-]?stack|front[\s-]?end|mern|react\s+native|ui\s+(?:engineer|developer)|shopify)\b",
    re.I,
)
_GENERIC_TITLE = re.compile(r"\b(software|web)\s+(engineer|developer)\b|\bdeveloper\b|\bengineer\b", re.I)


def _days_old(posted: str) -> Optional[int]:
    m = re.match(r"(\d{4}-\d{2}-\d{2})", str(posted or ""))
    if not m:
        return None
    try:
        return (date.today() - datetime.strptime(m.group(1), "%Y-%m-%d").date()).days
    except ValueError:
        return None


def _profile() -> Any:
    try:
        from agent.profile.loader import get_active_profile

        return get_active_profile()
    except Exception:  # noqa: BLE001
        return None


def fit_score(rec: OpportunityRecord, prof: Any = None) -> Fit:
    from agent.quality.screening import classify_tier, required_years

    prof = prof if prof is not None else _profile()
    title = rec.role_or_title or ""
    text = f"{title} {rec.required_skills or ''} {rec.description or ''}"
    low_title = title.casefold()

    # 1. Title match: a target title phrase > stack word > generic role word
    targets = [t.casefold() for t in (getattr(prof, "target_titles", None) or []) if t]
    if any(t and t in low_title for t in targets) and _STACK_TITLE.search(title):
        title_s = 1.0
    elif _STACK_TITLE.search(title):
        title_s = 0.85
    elif any(t and t in low_title for t in targets):
        title_s = 0.7
    elif _GENERIC_TITLE.search(title):
        title_s = 0.45
    else:
        title_s = 0.15

    # 2. Skill overlap with the profile (6 distinct hits = full marks)
    skills = [s for s in (getattr(prof, "skills", None) or []) if s]
    hits = 0
    for s in skills:
        pat = re.escape(s).replace(r"\.", r"\.?")
        if re.search(rf"(?<![A-Za-z0-9]){pat}(?![A-Za-z0-9])", text, re.I):
            hits += 1
    skill_s = min(1.0, hits / 6.0) if skills else 0.5

    # 3. Can the candidate actually take it? (path from the gate)
    path = (rec.path or "").upper()
    visa = (rec.visa_sponsorship or "").lower() in ("yes", "true", "1")
    elig_s = {"A": 0.95, "B": 0.95, "PK": 0.85, "C": 0.5}.get(path, 0.35)
    if path == "A" and visa:
        elig_s = 1.0

    # 4. Seniority fit
    tier = classify_tier(title)
    wanted = {t.lower() for t in (getattr(prof, "experience_levels", None) or [])}
    if not wanted:
        senior_s = 0.8
    elif tier in wanted:
        senior_s = 1.0
    elif tier == "mid":
        senior_s = 0.8
    else:
        senior_s = 0.2

    # 5. Years asked vs years held
    have = float(getattr(prof, "years_of_experience", 0) or 0)
    need = required_years(rec.description or "")
    if need is None or not have:
        years_s = 0.8
    elif need <= have:
        years_s = 1.0
    elif need <= have + 2:
        years_s = 0.55
    else:
        years_s = 0.2

    # 6. Freshness
    age = _days_old(rec.posted_date)
    if age is None:
        fresh_s = 0.6
    elif age <= 3:
        fresh_s = 1.0
    elif age <= 7:
        fresh_s = 0.85
    elif age <= 14:
        fresh_s = 0.7
    elif age <= 30:
        fresh_s = 0.5
    else:
        fresh_s = 0.2

    raw = (
        0.27 * title_s
        + 0.23 * skill_s
        + 0.25 * elig_s
        + 0.10 * senior_s
        + 0.05 * years_s
        + 0.10 * fresh_s
    )
    score = 1.0 + 4.0 * raw

    # Legitimacy / quality adjustments (career-ops Block G signals)
    flags: list[str] = []
    notes = f"{rec.notes or ''} {rec.evidence or ''}".lower()
    if "repost=" in notes:
        score -= 0.3
        flags.append("repost")
    if "agency" in notes and ("agency:" in notes or "agency_phrase:" in notes):
        score -= 0.2
        flags.append("agency")
    if "scam_warn=" in notes:
        score -= 0.4
        flags.append("scam_warn")
    if "mixed_stack=" in notes:
        score -= 0.3
        flags.append("mixed_stack")
    if "uk_sponsor_register=yes" in notes:
        score += 0.1  # employer holds a UK sponsor licence (GOV.UK register)
        flags.append("uk_sponsor")
    if "nl_sponsor_register=yes" in notes:
        score += 0.1  # employer is an IND recognised sponsor (Netherlands)
        flags.append("nl_sponsor")
    if "above_band" in notes:
        flags.append("years_above_band")
    if len(rec.description or "") < 200:
        score -= 0.2
        flags.append("thin_jd")
    if (rec.company or "").strip().lower() in ("", "unknown", "n/a", "confidential"):
        score -= 0.2
        flags.append("no_company")
    from agent.scoring.scores import has_reachable_contact

    if has_reachable_contact(rec):
        score += 0.15
        flags.append("contact")

    score = round(max(1.0, min(5.0, score)), 1)
    band, grade = band_for(score)
    return Fit(
        score=score,
        band=band,
        grade=grade,
        signals={
            "title": title_s,
            "skills": skill_s,
            "elig": elig_s,
            "level": senior_s,
            "years": years_s,
            "fresh": fresh_s,
        },
        flags=flags,
    )


def apply_fit(rec: OpportunityRecord, prof: Any = None) -> OpportunityRecord:
    """Write the fit result onto the record (score 0-100 = fit*20, grade, next action)."""
    fit = fit_score(rec, prof)
    rec.opportunity_score = round(fit.score * 20, 1)
    rec.grade = fit.grade
    rec.next_action = f"{fit.band} (fit {fit.score:.1f}/5)"
    rec.skill_score = round(fit.signals.get("skills", 0) * 100, 1)
    return rec
