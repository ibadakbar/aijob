"""Smoke-test new boards + scam + ATS expand (offline units + light live)."""
from __future__ import annotations

from job_scraper.engine.ats_expand import boards_from_urls, parse_ats_url
from job_scraper.engine.scam import (
    deobfuscate_text,
    extract_published_emails,
    scam_flags,
    should_drop_scam,
)
from job_scraper.engine.sources.hackernews_whoishiring import HackerNewsWhoIsHiringSource
from job_scraper.engine.sources.himalayas import HimalayasSource
from job_scraper.engine.sources.jobicy import JobicySource
from job_scraper.engine.sources.workingnomads import WorkingNomadsSource

assert parse_ats_url("https://boards.greenhouse.io/stripe/jobs/123") == ("greenhouse", "stripe")
assert parse_ats_url("https://jobs.lever.co/spotify/abc") == ("lever", "spotify")
assert parse_ats_url("https://jobs.ashbyhq.com/linear/xyz") == ("ashby", "linear")
boards = boards_from_urls(
    [
        "https://boards.greenhouse.io/acme/jobs/1",
        "https://jobs.lever.co/beta/2",
        "https://example.com/nope",
    ]
)
assert boards["greenhouse"][0]["token"] == "acme"
assert boards["lever"][0]["token"] == "beta"

assert "jobs@acme.com" in extract_published_emails("Email jobs [at] acme [dot] com please")
assert "@" in deobfuscate_text("hr (at) firm (dot) io")
flags = scam_flags(
    title="Easy money work from home",
    description="No experience needed $5000 a week pay crypto bitcoin telegram only",
    emails=[],
    has_apply_path=False,
)
assert should_drop_scam(flags), flags
print("unit ok", flags)

for name, cls in (
    ("himalayas", HimalayasSource),
    ("jobicy", JobicySource),
    ("workingnomads", WorkingNomadsSource),
    ("hn", HackerNewsWhoIsHiringSource),
):
    r = cls().fetch(max_jobs=8, role_filter=True)
    print(f"{name}: jobs={len(r.jobs)} errors={r.errors[:1]}")
    for j in r.jobs[:2]:
        print(f"  - {j.company} | {j.title[:60]} | {j.url[:70]}")
