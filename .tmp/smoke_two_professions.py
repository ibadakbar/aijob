"""Smoke: two nicknames / professions get separate profiles, packs, and Excel paths."""
from __future__ import annotations

from agent.dashboard.discover import run_inline_discovery
from agent.profile.loader import ensure_profile, save_profile, store_for_slug
from agent.profile.normalize import prepare_profile_for_hunt
from agent.profile.packs import packs_from_profile
from agent.profile.schema import UserProfile
from agent.profile.workspace import workbook_path


def _seed(slug: str, *, name: str, looking: str, titles: list[str], skills: list[str]) -> UserProfile:
    ensure_profile(slug)
    p = UserProfile(
        name=name,
        looking_for=looking,
        target_titles=titles,
        skills=skills,
        keywords=skills[:6],
        markets=["Germany", "United Kingdom", "Remote (Worldwide)"],
        exclude_markets=["India"],
        work_modes=["remote", "hybrid", "onsite"],
        mobility="flexible",
        require_visa_sponsorship=False,
        allow_relocation=True,
    )
    prepare_profile_for_hunt(p)
    save_profile(p, slug=slug)
    store_for_slug(slug).ensure_workbook()
    return p


def main() -> None:
    acct = _seed(
        "smoke_accountant",
        name="Ada Accountant",
        looking="Accountant OR Finance Manager OR CMA",
        titles=["Accountant", "Finance Manager", "CMA"],
        skills=["accounting", "IFRS", "Excel", "SAP"],
    )
    civil = _seed(
        "smoke_civil",
        name="Carl Civil",
        looking="Civil Engineer OR Site Engineer OR Structural Engineer",
        titles=["Civil Engineer", "Site Engineer", "Structural Engineer"],
        skills=["AutoCAD", "structural", "concrete", "project management"],
    )

    pa = packs_from_profile(acct)
    pc = packs_from_profile(civil)
    qa = (pa[0].freehire_q if pa else "").casefold()
    qc = (pc[0].freehire_q if pc else "").casefold()
    assert "accountant" in qa or "finance" in qa, qa
    assert "civil" in qc or "structural" in qc or "site engineer" in qc, qc
    assert qa != qc
    assert workbook_path("smoke_accountant") != workbook_path("smoke_civil")

    print("packs_ok accountant=", pa[0].freehire_q[:80])
    print("packs_ok civil=", pc[0].freehire_q[:80])

    # Light inline hunt (one slug each) — Freehire path inside runner
    da = run_inline_discovery(engine="jobs", slug="smoke_accountant")
    dc = run_inline_discovery(engine="jobs", slug="smoke_civil")
    na = len(store_for_slug("smoke_accountant").load_all_opportunities())
    nc = len(store_for_slug("smoke_civil").load_all_opportunities())
    print(
        "hunt accountant added=",
        da.get("added"),
        "rows=",
        na,
        "civil added=",
        dc.get("added"),
        "rows=",
        nc,
    )
    assert da.get("slug") == "smoke_accountant"
    assert dc.get("slug") == "smoke_civil"
    # Separate workbooks must not be the same file
    assert str(workbook_path("smoke_accountant")) != str(workbook_path("smoke_civil"))
    print("SMOKE_OK")


if __name__ == "__main__":
    main()
