"""Work-mode rule: remote (international hire) or visa/relocation; home country any mode."""

import dataclasses

import pytest

from agent.models.opportunity import OpportunityRecord
from agent.profile.schema import UserProfile
from agent.quality.path_gate import path_gate

_FIELDS = {f.name for f in dataclasses.fields(OpportunityRecord)}
PK_PROFILE = UserProfile.from_dict(
    {"location": "Karachi, Pakistan", "mobility": "flexible", "work_modes": ["remote"]}
)


def _rec(i: int, **kw) -> OpportunityRecord:
    base = dict(id=f"t{i}", company="X", role_or_title="React Developer", opportunity_type="job",
                source_url=f"https://x.com/{i}")
    base.update(kw)
    return OpportunityRecord(**{k: v for k, v in base.items() if k in _FIELDS})


@pytest.mark.parametrize(
    "kw, keep, path",
    [
        (dict(remote_type="remote", location="Remote - Worldwide", country="Worldwide",
              description="Work from anywhere in the world."), True, "A"),
        (dict(remote_type="remote", location="Remote, United States", country="United States",
              description="Must be located in the US."), False, None),
        (dict(remote_type="onsite", location="Berlin, Germany", country="Germany", visa_sponsorship="yes",
              description="We offer visa sponsorship and relocation support."), True, "B"),
        (dict(remote_type="onsite", location="Berlin, Germany", country="Germany",
              description="Office in Berlin."), False, None),
        (dict(remote_type="hybrid", location="London, UK", country="United Kingdom",
              description="3 days in office."), False, None),
        (dict(remote_type="onsite", location="Karachi, Pakistan", country="Pakistan",
              description="Office in Karachi."), True, "PK"),
        (dict(remote_type="hybrid", location="Lahore, Pakistan", country="Pakistan",
              description="Hybrid."), True, "PK"),
    ],
)
def test_remote_or_visa_or_home_any_mode(kw, keep, path):
    ok, _why, got = path_gate(_rec(1, **kw), profile=PK_PROFILE)
    assert ok is keep
    assert got == path


def test_local_only_profile_keeps_local_rule():
    prof = UserProfile.from_dict(
        {"location": "Karachi, Pakistan", "mobility": "local_only", "work_modes": ["onsite", "remote"]}
    )
    ok, _why, got = path_gate(
        _rec(2, remote_type="onsite", location="Karachi, Pakistan", country="Pakistan"), profile=prof
    )
    assert ok and got == "LOCAL"
