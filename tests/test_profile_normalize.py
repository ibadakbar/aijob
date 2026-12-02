"""Looking-for normalization for dashboard / multi-user hunt."""

from agent.profile.normalize import (
    is_essay_looking_for,
    normalize_looking_for,
    prepare_profile_for_hunt,
)
from agent.profile.schema import UserProfile


def test_essay_detected():
    essay = (
        "Seeking opportunities in International Relations, Research, "
        "Policy Analysis, and International Development to contribute to "
        "meaningful solutions for global challenges."
    )
    assert is_essay_looking_for(essay)


def test_normalize_essay_uses_titles():
    essay = (
        "Seeking opportunities in International Relations, Research, "
        "Policy Analysis, and International Development to contribute."
    )
    out = normalize_looking_for(
        essay,
        titles=["Research Assistant", "Program Assistant"],
        headline="International Relations Graduate | Research & Policy Analysis",
    )
    assert "Seeking" not in out
    assert "OR" in out or "Research" in out
    assert len(out) < 200


def test_short_query_kept():
    q = "Research Assistant OR Policy Analyst"
    assert normalize_looking_for(q) == q


def test_prepare_profile_mutates():
    p = UserProfile(
        looking_for="Passionate about global affairs and committed to peace",
        target_titles=["Research Assistant", "Policy Analyst"],
        headline="IR Graduate | Policy Analysis",
    )
    summary = prepare_profile_for_hunt(p)
    assert summary["looking_for_normalized"] or summary["looking_for_after"]
    assert "Passionate" not in (p.looking_for or "")
