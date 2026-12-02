"""Audit why listings are 0 and simulate Ifra profile gates."""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from agent.profile.loader import get_active_profile, save_profile
from agent.profile.match import (
    plan_engines,
    profile_is_software,
    relevance_tokens,
    text_matches_profile,
)
from agent.profile.packs import packs_from_profile
from agent.profile.schema import UserProfile
from agent.profile.workspace import get_active_slug
from agent.quality.path_gate import path_gate
from agent.quality.pipeline import apply_quality_gates
from agent.storage.excel_store import ExcelStore


def dump_excel(path: Path) -> None:
    store = ExcelStore(path)
    recs = store.load_all_opportunities()
    print(f"\n=== Excel {path} count={len(recs)} ===")
    for r in recs[:40]:
        print(
            int(r.opportunity_score or 0),
            (r.status or "?"),
            (r.path or ""),
            (r.company or "")[:18],
            "|",
            (r.role_or_title or "")[:55],
        )
    print("statuses", Counter((r.status or "") for r in recs))
    print("types", Counter((r.opportunity_type or "") for r in recs))


def build_ifra() -> UserProfile:
    return UserProfile(
        name="Ifra Siddiqui",
        email="iffymas2001@gmail.com",
        phone="+923342196767",
        linkedin="https://www.linkedin.com/in/ifra-siddiqui-if/",
        github="",
        portfolio="",
        location="Karachi, Pakistan",
        headline=(
            "International Relations Graduate | Research & Policy Analysis | "
            "Global Affairs | International Development"
        ),
        industry="International Affairs",
        looking_for=(
            "Seeking opportunities in International Relations, Research, "
            "Policy Analysis, and International Development to contribute to "
            "meaningful solutions for global challenges."
        ),
        target_titles=[
            "Research Assistant",
            "Junior Research Associate",
            "Research Associate",
            "Research Analyst – Social Sciences",
            "Policy Research Assistant",
            "International Relations Assistant",
            "Program Assistant",
            "Project Assistant",
            "NGO Program Assistant",
            "International Development Assistant",
            "Human Rights Assistant",
            "Social Development Officer",
            "Community Development Assistant",
            "Advocacy Assistant",
            "Communications Assistant",
            "Editorial Assistant",
            "Education Program Assistant",
            "Humanitarian Program Assistant",
            "Youth Development Officer",
            "CSR Assistant",
            "Social Impact Associate",
        ],
        skills=[
            "Research",
            "Qualitative Research",
            "Quantitative Research",
            "Social Sciences",
            "International Relations",
            "Policy Analysis",
            "Report Writing",
            "Academic Writing",
            "Article Writing",
            "Data Collection",
            "Data Analysis",
            "Literature Review",
            "Critical Thinking",
            "Communication",
            "Public Relations",
            "International Development",
            "Global Affairs",
            "Human Rights",
            "Community Development",
            "Project Coordination",
            "Program Support",
            "Advocacy",
            "Microsoft Word",
            "Microsoft Excel",
            "Presentation Skills",
        ],
        keywords=[
            "Research Assistant",
            "Research Internship",
            "Research Projects",
            "Published Articles",
            "NGOs",
            "Nonprofit Organizations",
            "International Organizations",
            "Think Tanks",
            "Development Sector",
            "Public Policy",
            "Social Impact",
            "Sustainable Development",
            "Humanitarian Work",
            "Gender Studies",
            "Education Development",
            "Community Engagement",
            "Global Challenges",
        ],
        exclude_keywords=[
            "Unpaid",
            "Commission Only",
            "Sales",
            "Telemarketing",
            "Call Center",
            "Door-to-Door Sales",
            "Unrelated Technical Jobs",
        ],
        markets=[
            "Germany",
            "Netherlands",
            "United Kingdom",
            "Ireland",
            "Switzerland",
            "Sweden",
            "Norway",
            "Denmark",
            "Finland",
            "France",
            "Belgium",
            "Luxembourg",
            "Austria",
            "Poland",
            "Czech Republic",
            "Estonia",
            "Portugal",
            "Spain",
            "Italy",
            "United States",
            "Canada",
            "Australia",
            "New Zealand",
            "United Arab Emirates",
            "Saudi Arabia",
            "Qatar",
            "Bahrain",
            "Kuwait",
            "Singapore",
            "Japan",
            "South Korea",
            "Hong Kong",
            "Malaysia",
            "Remote (Worldwide)",
            "Europe (Remote)",
            "EMEA (Remote)",
            "North America (Remote)",
        ],
        exclude_markets=["India"],
        work_modes=["remote", "hybrid", "onsite"],
        mobility="flexible",
        require_visa_sponsorship=True,
        allow_relocation=True,
    )


def main() -> None:
    print("active slug:", get_active_slug())
    cur = get_active_profile(refresh=True)
    print("CURRENT name:", cur.name)
    print("CURRENT looking_for:", (cur.looking_for or "")[:120])
    print("CURRENT require_visa:", cur.require_visa_sponsorship)
    print("CURRENT mobility:", cur.mobility)
    print("is_software:", profile_is_software(cur))
    print("plan:", plan_engines(cur))

    dump_excel(Path("data/workspaces/default/opportunities.xlsx"))

    ifra = build_ifra()
    print("\n=== IFRA SIMULATION (not saved yet) ===")
    print("is_software:", profile_is_software(ifra))
    print("plan:", plan_engines(ifra))
    print("relevance tokens sample:", sorted(list(relevance_tokens(ifra)))[:25])
    packs = packs_from_profile(ifra)
    print("packs:", [p.id for p in packs])
    for p in packs[:4]:
        print(" ", p.id, "->", (p.freehire_q or "")[:100])

    # Title match samples
    samples = [
        "Research Assistant - International Development",
        "Policy Analyst",
        "Program Assistant NGO",
        "Frontend Developer React",
        "Research Associate Social Sciences",
        "Sales Associate",
        "Communications Assistant",
        "Humanitarian Affairs Officer",
        "CFO",
        "Intern - Unpaid Research",
    ]
    print("\nTitle match under Ifra:")
    for t in samples:
        ok = text_matches_profile(title=t, profile=ifra)
        print(" ", "KEEP" if ok else "DROP", "|", t)

    # Visa gate impact: flexible + require_visa=True vs False
    from agent.models.opportunity import OpportunityRecord

    fake = OpportunityRecord(
        company="Example NGO",
        role_or_title="Research Assistant",
        location="Berlin, Germany",
        country="DE",
        remote_type="hybrid",
        description="Policy research for international development. No sponsorship mentioned.",
        source_url="https://example.com/job/1",
        opportunity_type="job",
    )
    ifra_visa = build_ifra()
    ifra_visa.require_visa_sponsorship = True
    ifra_novisa = build_ifra()
    ifra_novisa.require_visa_sponsorship = False

    k1, r1, p1 = path_gate(fake, profile=ifra_visa)
    k2, r2, p2 = path_gate(fake, profile=ifra_novisa)
    print("\nPath gate Research Assistant Berlin hybrid, no sponsorship text:")
    print("  require_visa=True  ->", k1, r1, p1)
    print("  require_visa=False ->", k2, r2, p2)

    # Looking-for too long / freehire
    looking_pack = next((p for p in packs if p.id == "profile_looking_for"), None)
    print("\nLooking-for pack query length:", len(looking_pack.freehire_q) if looking_pack else None)
    print("Looking-for pack query:", looking_pack.freehire_q if looking_pack else None)

    # Exclude keyword trap: Unpaid / Sales
    print("\nExclude keywords:", ifra.exclude_keywords)


if __name__ == "__main__":
    main()
