"""Lead source adapters."""

from .arbeitnow_leads import ArbeitnowLeadsSource
from .ats_leads import AshbyLeadsSource, GreenhouseLeadsSource, LeverLeadsSource
from .base import FetchResult, LeadSourceAdapter, SourceMeta, StubAdapter
from .fixture import FixtureSource
from .craigslist_gigs import CraigslistGigsSource
from .funding_news import FundingNewsSource
from .github_bounties import GitHubBountiesSource
from .launches import LaunchesSource
from .shopify_community import ShopifyCommunitySource
from .shopify_stores import ShopifyStoresSource
from .accelerators import AcceleratorsSource
from .first_hires import FirstHiresSource
from .tenders import TendersSource
from .hackernews_demand import HackerNewsDemandSource
from .hackernews_freelancer import HackerNewsFreelancerSource
from .remoteok_leads import RemoteOKLeadsSource
from .reddit_forhire import RedditForHireSource
from .remotive import RemotiveSource
from .stubs import STUB_SOURCES
from .web_posts import WebPostsSource
from .yc_companies import YCCompaniesSource

LIVE_SOURCES: dict[str, type[LeadSourceAdapter]] = {
    "remotive": RemotiveSource,
    "remoteok": RemoteOKLeadsSource,
    "hackernews": HackerNewsDemandSource,
    "hn": HackerNewsDemandSource,  # alias
    "hackernews_freelancer": HackerNewsFreelancerSource,
    "reddit_forhire": RedditForHireSource,
    "funding_news": FundingNewsSource,
    "launches": LaunchesSource,
    "shopify_community": ShopifyCommunitySource,
    "github_bounties": GitHubBountiesSource,
    "tenders": TendersSource,
    "shopify_stores": ShopifyStoresSource,
    "accelerators": AcceleratorsSource,
    "first_hires": FirstHiresSource,
    "craigslist_gigs": CraigslistGigsSource,
    "web_posts": WebPostsSource,
    "arbeitnow": ArbeitnowLeadsSource,
    "greenhouse": GreenhouseLeadsSource,
    "ashby": AshbyLeadsSource,
    "lever": LeverLeadsSource,
    "ycombinator": YCCompaniesSource,
    "yc": YCCompaniesSource,  # alias
    "fixture": FixtureSource,
}


def register_source(name: str, adapter_cls: type[LeadSourceAdapter]) -> None:
    """Register a lead source without editing the discovery pipeline.

    A job board, company career feed, or other source is usable as soon as its
    adapter subclass is registered under a unique name.
    """
    key = name.lower().strip()
    if not key:
        raise ValueError("source name is required")
    LIVE_SOURCES[key] = adapter_cls


def unregister_source(name: str) -> None:
    LIVE_SOURCES.pop(name.lower().strip(), None)


def list_sources() -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for name, cls in LIVE_SOURCES.items():
        meta = getattr(cls, "meta", None)
        rows.append(
            {
                "name": name,
                "implemented": True,
                "official_api": bool(getattr(meta, "official_api", False)),
                "notes": getattr(meta, "notes", ""),
            }
        )
    for name, stub in STUB_SOURCES.items():
        rows.append(
            {
                "name": name,
                "implemented": False,
                "official_api": False,
                "notes": stub.meta.notes,
            }
        )
    return rows


__all__ = [
    "LIVE_SOURCES",
    "STUB_SOURCES",
    "FetchResult",
    "LeadSourceAdapter",
    "SourceMeta",
    "StubAdapter",
    "RemotiveSource",
    "RemoteOKLeadsSource",
    "HackerNewsDemandSource",
    "ArbeitnowLeadsSource",
    "GreenhouseLeadsSource",
    "AshbyLeadsSource",
    "LeverLeadsSource",
    "YCCompaniesSource",
    "FixtureSource",
    "register_source",
    "unregister_source",
    "list_sources",
]
