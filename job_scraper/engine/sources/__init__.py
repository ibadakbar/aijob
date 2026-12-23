"""Source adapters. Import registry of live + stub adapters."""

from .arbeitnow import ArbeitnowSource
from .arbeitsagentur import ArbeitsagenturSource
from .getonboard import GetOnBoardSource
from .google_jobs import GoogleJobsSource
from .hn_jobs import HackerNewsJobsSource
from .jobbank_ca import JobBankCanadaSource
from .rss_boards import RssBoardsSource
from .ashby import AshbySource
from .base import SourceAdapter
from .country_boards import JustJoinSource, MyCareersFutureSource, NoFluffJobsSource, RelocateMeSource, TheHubSource
from .greenhouse import GreenhouseSource
from .hackernews_whoishiring import HackerNewsWhoIsHiringSource
from .himalayas import HimalayasSource
from .hiringcafe import HiringCafeSource
from .jobicy import JobicySource
from .jobspy_boards import JobSpyBoardsSource
from .landingjobs import LandingJobsSource
from .lever import LeverSource
from .personio import PersonioSource
from .recruitee import RecruiteeSource
from .pinpoint import PinpointSource
from .homerun import HomerunSource
from .remoteok import RemoteOKSource
from .smartrecruiters import SmartRecruitersSource
from .stubs import EURES_STUB, RELOCATE_ME_STUB, WELLFOUND_STUB
from .teamtailor import TeamtailorSource
from .weworkremotely import WeWorkRemotelySource
from .workable import WorkableSource
from .workingnomads import WorkingNomadsSource

LIVE_SOURCES = {
    "arbeitnow": ArbeitnowSource,
    "greenhouse": GreenhouseSource,
    "ashby": AshbySource,
    "lever": LeverSource,
    "workable": WorkableSource,
    "personio": PersonioSource,
    "teamtailor": TeamtailorSource,
    "smartrecruiters": SmartRecruitersSource,
    "recruitee": RecruiteeSource,
    "pinpoint": PinpointSource,
    "homerun": HomerunSource,
    "landingjobs": LandingJobsSource,
    "jobspy": JobSpyBoardsSource,
    "remoteok": RemoteOKSource,
    "weworkremotely": WeWorkRemotelySource,
    "hiringcafe": HiringCafeSource,
    "himalayas": HimalayasSource,
    "jobicy": JobicySource,
    "workingnomads": WorkingNomadsSource,
    "hackernews_whoishiring": HackerNewsWhoIsHiringSource,
    "hn_jobs": HackerNewsJobsSource,
    "arbeitsagentur": ArbeitsagenturSource,
    "jobbank_ca": JobBankCanadaSource,
    "rss_boards": RssBoardsSource,
    "google_jobs": GoogleJobsSource,
    "getonboard": GetOnBoardSource,
    "mycareersfuture": MyCareersFutureSource,
    "thehub": TheHubSource,
    "justjoin": JustJoinSource,
    "nofluffjobs": NoFluffJobsSource,
    "relocate.me": RelocateMeSource,
}

STUB_SOURCES = {
    "wellfound": WELLFOUND_STUB,
    "eures": EURES_STUB,
}

__all__ = [
    "SourceAdapter",
    "LIVE_SOURCES",
    "STUB_SOURCES",
    "ArbeitnowSource",
    "GreenhouseSource",
    "AshbySource",
    "LeverSource",
    "WorkableSource",
    "PersonioSource",
    "TeamtailorSource",
    "SmartRecruitersSource",
    "RecruiteeSource",
    "PinpointSource",
    "HomerunSource",
    "LandingJobsSource",
    "JobSpyBoardsSource",
    "RemoteOKSource",
    "WeWorkRemotelySource",
    "HiringCafeSource",
    "HimalayasSource",
    "JobicySource",
    "WorkingNomadsSource",
    "HackerNewsWhoIsHiringSource",
]
