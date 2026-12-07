"""Profession-agnostic user profile — single source of truth for hunting."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


MOBILITY_REMOTE_INTERNATIONAL = "remote_international"
MOBILITY_FLEXIBLE = "flexible"
MOBILITY_LOCAL_ONLY = "local_only"

VALID_MOBILITY = {
    MOBILITY_REMOTE_INTERNATIONAL,
    MOBILITY_FLEXIBLE,
    MOBILITY_LOCAL_ONLY,
}


@dataclass
class UserProfile:
    """Universal job-seeker profile (any profession)."""

    name: str = ""
    email: str = ""
    phone: str = ""
    linkedin: str = ""
    github: str = ""
    portfolio: str = ""
    location: str = ""
    headline: str = ""
    industry: str = ""

    # What they want (drives search packs)
    looking_for: str = ""
    target_titles: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    exclude_keywords: list[str] = field(default_factory=list)

    markets: list[str] = field(default_factory=list)
    exclude_markets: list[str] = field(default_factory=lambda: ["India"])

    # Work modes (multi)
    work_modes: list[str] = field(default_factory=lambda: ["remote"])  # remote|hybrid|onsite
    mobility: str = MOBILITY_FLEXIBLE
    require_visa_sponsorship: bool = False
    allow_relocation: bool = True

    documents: list[str] = field(default_factory=list)  # relative paths under uploads/

    # Screening (drive the quality gates; all optional)
    experience_levels: list[str] = field(default_factory=list)  # intern|entry|mid|senior|lead
    years_of_experience: float = 0.0  # compared with "N+ years" stated in a JD
    authorized_in: list[str] = field(default_factory=list)  # countries where no visa is needed
    title_exclude: list[str] = field(default_factory=list)  # title words that drop a job
    min_salary_by_currency: dict[str, float] = field(default_factory=dict)  # {"USD": 40000}
    employment_types: list[str] = field(default_factory=list)  # full_time|part_time|contract|internship
    languages: list[str] = field(default_factory=lambda: ["English"])
    skip_other_languages: bool = True
    schema_version: int = 1

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> UserProfile:
        if not isinstance(data, dict):
            return cls()
        known = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        raw = {k: v for k, v in data.items() if k in known}
        # Normalize lists
        for key in (
            "target_titles",
            "skills",
            "keywords",
            "exclude_keywords",
            "markets",
            "exclude_markets",
            "work_modes",
            "documents",
            "experience_levels",
            "authorized_in",
            "title_exclude",
            "employment_types",
            "languages",
        ):
            if key in raw and isinstance(raw[key], str):
                raw[key] = [x.strip() for x in raw[key].split(",") if x.strip()]
            elif key in raw and not isinstance(raw[key], list):
                raw[key] = list(raw[key] or [])
        mobility = str(raw.get("mobility") or MOBILITY_FLEXIBLE).strip()
        if mobility not in VALID_MOBILITY:
            mobility = MOBILITY_FLEXIBLE
        raw["mobility"] = mobility
        modes = [str(m).lower().strip() for m in (raw.get("work_modes") or ["remote"])]
        modes = [m for m in modes if m in ("remote", "hybrid", "onsite")] or ["remote"]
        raw["work_modes"] = modes
        try:
            raw["years_of_experience"] = float(raw.get("years_of_experience") or 0)
        except (TypeError, ValueError):
            raw["years_of_experience"] = 0.0
        sal = raw.get("min_salary_by_currency")
        if not isinstance(sal, dict):
            raw["min_salary_by_currency"] = {}
        else:
            clean: dict[str, float] = {}
            for k, v in sal.items():
                try:
                    clean[str(k).upper()] = float(v)
                except (TypeError, ValueError):
                    continue
            raw["min_salary_by_currency"] = clean
        return cls(**raw)

    def search_terms(self) -> list[str]:
        """Ordered unique terms for query packs / matching."""
        out: list[str] = []
        seen: set[str] = set()
        for chunk in (
            self.target_titles,
            [self.looking_for] if self.looking_for else [],
            self.skills,
            self.keywords,
        ):
            for t in chunk:
                s = str(t or "").strip()
                if not s:
                    continue
                key = s.casefold()
                if key in seen:
                    continue
                seen.add(key)
                out.append(s)
        return out

    def match_keywords(self) -> list[str]:
        return [t.casefold() for t in self.search_terms()]

    def allows_workplace(self, workplace: str) -> bool:
        w = (workplace or "").strip().lower()
        if w in ("", "unknown"):
            return True
        if w not in ("remote", "hybrid", "onsite"):
            return True
        return w in {m.lower() for m in self.work_modes}


def empty_profile() -> UserProfile:
    return UserProfile()


def migrate_from_legacy_yaml_and_candidate(
    yaml_profile: dict[str, Any] | None = None,
    candidate: dict[str, Any] | None = None,
) -> UserProfile:
    """Optional one-shot merge from legacy YAML/dict (no hardcoded person)."""
    y = yaml_profile or {}
    c = candidate or {}
    skills = [str(s) for s in (y.get("skills") or [])]
    markets = [str(m) for m in (y.get("markets") or [])]
    exclude = [str(m) for m in (y.get("exclude_markets") or ["India"])]
    name = str(c.get("name") or "")
    return UserProfile(
        name=name,
        email=str(c.get("email") or ""),
        phone=str(c.get("phone") or ""),
        linkedin=str(c.get("linkedin") or ""),
        github=str(c.get("github") or ""),
        portfolio=str(c.get("portfolio") or ""),
        location=str(c.get("location") or ""),
        headline=str(c.get("headline") or ""),
        looking_for="",
        target_titles=[],
        skills=skills,
        markets=markets or [],
        exclude_markets=exclude,
        work_modes=["remote"],
        mobility=MOBILITY_FLEXIBLE,
        require_visa_sponsorship=False,
        allow_relocation=True,
    )
