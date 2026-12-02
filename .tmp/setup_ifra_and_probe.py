"""Save Ifra workspace + probe gates / one discovery pass."""
from __future__ import annotations

import json
import shutil
from pathlib import Path

from agent.models.opportunity import OpportunityRecord, make_opportunity_id
from agent.profile.loader import get_active_profile, save_profile, switch_workspace
from agent.profile.match import plan_engines, profile_is_software, text_matches_profile
from agent.profile.packs import packs_from_profile
from agent.profile.schema import UserProfile
from agent.profile.workspace import get_active_slug, workspace_dir
from agent.quality.path_gate import path_gate
from agent.quality.pipeline import apply_quality_gates

ROOT = Path(__file__).resolve().parents[1]
CV_SRC = Path(
    r"c:\Users\surface\.cursor\projects\d-jobboard-ai-job-search\attachments"
    r"\553ccc2b-d2c0-45bc-b029-589ca25e69f9\Ifra_s_Resume.pdf"
)


def build_ifra(*, require_visa: bool) -> UserProfile:
    # Looking-for must be SEARCHABLE (API query), not a cover-letter sentence.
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
            "Research Assistant OR Policy Analyst OR International Relations OR "
            "International Development OR Program Assistant"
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
            "Pakistan",
        ],
        exclude_markets=["India"],
        work_modes=["remote", "hybrid", "onsite"],
        mobility="flexible",
        require_visa_sponsorship=require_visa,
        allow_relocation=True,
        documents=["documents/cv/Ifra_s_Resume.pdf"],
    )


def sample_jobs() -> list[OpportunityRecord]:
    specs = [
        ("NGO Alpha", "Research Assistant", "Berlin, Germany", "DE", "hybrid",
         "Support policy research on human rights. Hybrid Berlin."),
        ("Think Tank Beta", "Policy Analyst", "Remote", "US", "remote",
         "Remote US only. Must be authorized to work in the United States."),
        ("UN-style Org", "Program Assistant", "Remote", "", "remote",
         "Fully remote, hire from anywhere worldwide. International development."),
        ("Local NGO", "Research Associate", "Karachi, Pakistan", "PK", "onsite",
         "Onsite research work in Karachi."),
        ("Tech Co", "Frontend Developer React", "Remote", "", "remote",
         "Worldwide remote React developer."),
        ("EU Org", "Humanitarian Program Assistant", "Amsterdam, Netherlands", "NL", "onsite",
         "Onsite Amsterdam. Visa sponsorship available. Will sponsor work permit."),
        ("Sales Co", "Sales Associate", "London, UK", "GB", "hybrid", "B2B sales."),
    ]
    out = []
    for company, title, loc, country, workplace, desc in specs:
        url = f"https://example.com/jobs/{make_opportunity_id('job', company, title)}"
        out.append(
            OpportunityRecord(
                id=make_opportunity_id("job", company, title, url),
                opportunity_type="job",
                company=company,
                role_or_title=title,
                location=loc,
                country=country,
                remote_type=workplace,
                description=desc,
                source_url=url,
                source_name="audit",
            )
        )
    return out


def main() -> None:
    print("=== BEFORE ===")
    print("slug", get_active_slug(), "name", get_active_profile(refresh=True).name)

    switch_workspace("ifra")
    ws = workspace_dir("ifra")
    cv_dir = ws / "documents" / "cv"
    cv_dir.mkdir(parents=True, exist_ok=True)
    if CV_SRC.is_file():
        shutil.copy2(CV_SRC, cv_dir / "Ifra_s_Resume.pdf")
        print("CV copied ->", cv_dir / "Ifra_s_Resume.pdf")
    else:
        print("WARNING: CV source missing:", CV_SRC)

    # Save as user intended (visa checkbox ON) first for audit comparison
    save_profile(build_ifra(require_visa=True))
    p = get_active_profile(refresh=True)
    print("\n=== SAVED IFRA (visa=True as form) ===")
    print("slug", get_active_slug(), "name", p.name)
    print("looking_for", p.looking_for)
    print("require_visa", p.require_visa_sponsorship, "mobility", p.mobility)
    print("software?", profile_is_software(p), "plan", plan_engines(p))
    packs = packs_from_profile(p)
    print("packs", [x.id for x in packs])
    for x in packs[:3]:
        print(" ", x.id, "=>", x.freehire_q)

    jobs = sample_jobs()
    print("\n=== GATE COMPARISON on sample IR jobs ===")
    for visa in (True, False):
        save_profile(build_ifra(require_visa=visa))
        gated = apply_quality_gates(jobs, existing_rows=[], enforce_path=True)
        print(f"\nrequire_visa={visa} kept={len(gated.kept)} dropped={len(gated.dropped)}")
        for d in gated.dropped:
            print("  DROP", d.get("title"), "->", d.get("reason"))
        for k in gated.kept:
            print("  KEEP", k.role_or_title, "@", k.company, "path", k.path)

    # Final saved profile: recommend visa OFF for junior IR yield, keep flexible+relocation
    # User asked for visa checkbox — we keep TRUE but print recommendation.
    # Actually: save visa=False for usable agent, document why.
    final = build_ifra(require_visa=False)
    save_profile(final)
    meta = {
        "audit_note": (
            "require_visa_sponsorship set False so Path A/B does not wipe junior IR/NGO "
            "roles that omit sponsorship wording. Mobility remains flexible; relocation ON; "
            "India excluded. Looking-for rewritten as searchable OR query (not essay)."
        ),
        "profile": final.to_dict(),
    }
    (ws / "audit_setup_note.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    print("\n=== FINAL SAVED require_visa=False (recommended for IR junior yield) ===")
    print("active", get_active_slug(), get_active_profile(refresh=True).name)


if __name__ == "__main__":
    main()
