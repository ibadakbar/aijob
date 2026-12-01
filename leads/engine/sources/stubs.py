"""Documented stubs for sources that need auth, ToS review, or paid APIs."""

from .base import SourceMeta, StubAdapter

STUB_SOURCES = {
    "upwork": StubAdapter(
        SourceMeta(
            name="upwork",
            official_api=False,
            implemented=False,
            notes=(
                "Upwork requires authenticated API / ToS-compliant access — not scraped. "
                "Public alternatives enabled: hackernews + remoteok + remotive (client demand). "
                "Enable Upwork only with official API credentials and user approval."
            ),
        )
    ),
    "fiverr": StubAdapter(
        SourceMeta(
            name="fiverr",
            official_api=False,
            implemented=False,
            notes=(
                "Fiverr buyer requests are behind login — not scraped. "
                "Use hackernews / remoteok / remotive + company contact-chain instead."
            ),
        )
    ),
    "freelancer": StubAdapter(
        SourceMeta(
            name="freelancer",
            official_api=False,
            implemented=False,
            notes=(
                "Freelancer.com project search is not a verified public feed — not scraped. "
                "Use hackernews / remoteok / remotive for public freelance demand."
            ),
        )
    ),
    "contra": StubAdapter(
        SourceMeta(
            name="contra",
            official_api=False,
            implemented=False,
            notes="No verified public feed for automated search; agent may use WebSearch for public posts only.",
        )
    ),
    "wellfound": StubAdapter(
        SourceMeta(
            name="wellfound",
            official_api=False,
            implemented=False,
            notes="Same stub posture as job_scraper visa stubs — no permitted scrape.",
        )
    ),
    "linkedin_posts": StubAdapter(
        SourceMeta(
            name="linkedin_posts",
            official_api=False,
            implemented=False,
            notes=(
                "Do not scrape LinkedIn. Agent may use WebSearch snippets of public posts "
                "and record original URLs; never bypass login or CAPTCHA."
            ),
        )
    ),
}
