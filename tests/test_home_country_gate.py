"""Current country (any chosen mode) vs abroad (remote / visa) choices from My Agent Setup."""

import dataclasses

from agent.dashboard.listing_filters import eligibility
from agent.models.opportunity import OpportunityRecord
from agent.profile.schema import UserProfile
from agent.quality.path_gate import path_gate

_FIELDS = {f.name for f in dataclasses.fields(OpportunityRecord)}


def _rec(i: int, **kw) -> OpportunityRecord:
    base = dict(id=f"h{i}", company="X", role_or_title="Accountant", opportunity_type="job",
                source_url=f"https://x.com/h{i}")
    base.update(kw)
    return OpportunityRecord(**{k: v for k, v in base.items() if k in _FIELDS})


def _prof(**kw) -> UserProfile:
    d = {"location": "London, United Kingdom", "mobility": "flexible", "home_country": "United Kingdom"}
    d.update(kw)
    return UserProfile.from_dict(d)


UK_ONSITE = dict(remote_type="onsite", location="Manchester, UK", country="United Kingdom",
                 description="Office based in Manchester.")
PK_ONSITE = dict(remote_type="onsite", location="Karachi, Pakistan", country="Pakistan",
                 description="Office in Karachi.")
DE_VISA = dict(remote_type="onsite", location="Berlin, Germany", country="Germany", visa_sponsorship="yes",
               description="We offer visa sponsorship and relocation support.")
WW_REMOTE = dict(remote_type="remote", location="Remote - Worldwide", country="Worldwide",
                 description="Work from anywhere in the world.")


def test_schema_normalizes_home_country_to_iso():
    p = _prof()
    assert p.home_country == "GB"
    assert p.home_iso() == "GB"
    assert UserProfile.from_dict({"location": "Karachi, Pakistan"}).home_iso() == "PK"


def test_home_country_onsite_kept_as_home_path():
    rec = _rec(1, **UK_ONSITE)
    keep, _, path = path_gate(rec, profile=_prof())
    assert keep and path == "HOME"
    assert eligibility(rec) == "My country (any mode)"


def test_home_mode_not_chosen_is_dropped():
    keep, why, _ = path_gate(_rec(2, **UK_ONSITE), profile=_prof(home_modes=["remote"]))
    assert not keep and "home_country_onsite_not_wanted" in why


def test_pakistan_local_not_kept_for_uk_user():
    keep, _, _ = path_gate(_rec(3, **PK_ONSITE), profile=_prof())
    assert not keep


def test_pakistan_user_keeps_pakistan_onsite():
    p = UserProfile.from_dict({"location": "Karachi, Pakistan", "mobility": "flexible", "home_country": "PK"})
    keep, _, path = path_gate(_rec(4, **PK_ONSITE), profile=p)
    assert keep and path == "PK"


def test_abroad_empty_keeps_only_home():
    p = _prof(abroad_modes=[])
    assert not path_gate(_rec(5, **WW_REMOTE), profile=p)[0]
    assert not path_gate(_rec(6, **DE_VISA), profile=p)[0]
    assert path_gate(_rec(7, **UK_ONSITE), profile=p)[0]


def test_abroad_remote_only_drops_visa_onsite():
    p = _prof(abroad_modes=["remote"])
    assert path_gate(_rec(8, **WW_REMOTE), profile=p)[0]
    keep, why, _ = path_gate(_rec(9, **DE_VISA), profile=p)
    assert not keep and why == "onsite_abroad_not_wanted"


def test_abroad_visa_keeps_sponsored_onsite():
    keep, _, path = path_gate(_rec(10, **DE_VISA), profile=_prof(abroad_modes=["visa"]))
    assert keep and path == "B"
