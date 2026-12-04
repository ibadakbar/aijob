from job_scraper.engine.pipeline import VOLUME_SOURCES
from agent.quality.pipeline import apply_quality_gates
from agent.models.opportunity import OpportunityRecord

print("VOLUME", VOLUME_SOURCES)
r = OpportunityRecord(
    id="t",
    opportunity_type="job",
    company="ScamCo",
    role_or_title="Easy money no experience",
    description="Pay crypto bitcoin telegram only work 10 minutes a day $5000",
    source_url="",
)
g = apply_quality_gates([r], existing_rows=[], enforce_path=False)
print("stats", g.stats)
print("dropped", g.dropped)

# email deobfuscation path
r2 = OpportunityRecord(
    id="t2",
    opportunity_type="job",
    company="Acme",
    role_or_title="Senior React Engineer",
    description="Remote worldwide. Email jobs [at] acme [dot] com to apply. Visa sponsorship available.",
    source_url="https://example.com/jobs/1",
    remote_type="remote",
    visa_sponsorship="yes",
    sponsorship_class="verified_in_listing",
    international_eligibility="remote-international",
    path="A",
)
g2 = apply_quality_gates([r2], existing_rows=[], enforce_path=False)
print("kept", len(g2.kept), "email", g2.kept[0].contact_email if g2.kept else None)
