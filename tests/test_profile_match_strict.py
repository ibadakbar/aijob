"""Title match must not keep weak-only assistant/analyst noise."""

from agent.profile.match import text_matches_profile
from agent.profile.schema import UserProfile


def _ifra() -> UserProfile:
    return UserProfile(
        looking_for=(
            "Research Assistant OR Policy Analyst OR International Relations OR "
            "International Development OR Program Assistant"
        ),
        target_titles=[
            "Research Assistant",
            "Policy Research Assistant",
            "Program Assistant",
            "Research Associate",
        ],
        skills=["Research", "Policy Analysis", "International Relations"],
    )


def test_drops_weak_noise():
    p = _ifra()
    assert not text_matches_profile(
        title="Remote WFH Response Associate, Roadside Assistance (CSR)", profile=p
    )
    assert not text_matches_profile(title="Data Analyst", profile=p)
    assert not text_matches_profile(
        title="Worldwide logistics support program manager", profile=p
    )
    assert not text_matches_profile(
        title="Assistant Manager, Paediatrics & Child Health -MC", profile=p
    )


def test_keeps_real_ir_titles():
    p = _ifra()
    assert text_matches_profile(
        title="Research Assistant - International Development", profile=p
    )
    assert text_matches_profile(title="Policy Analyst", profile=p)
    assert text_matches_profile(title="Program Assistant NGO", profile=p)
    assert text_matches_profile(title="Research Associate", profile=p)
