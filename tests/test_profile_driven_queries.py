"""AI listings, LinkedIn depth and agency searches use the user's profile, never a fixed stack."""

from agent.profile.schema import UserProfile
from agent.profile.terms import or_query, role_terms, skill_terms

ACCOUNTANT = UserProfile.from_dict(
    {"looking_for": "Accountant", "target_titles": ["Accountant", "Management Accountant"],
     "skills": ["Xero", "IFRS"], "markets": ["United Kingdom"]}
)
PYTHON_DEV = UserProfile.from_dict(
    {"target_titles": ["Python Developer", "Backend Engineer"], "skills": ["Django", "FastAPI"]}
)
NURSE_LOOKING_ONLY = UserProfile.from_dict({"looking_for": "Staff Nurse OR ICU Nurse"})
EMPTY = UserProfile.from_dict({})


def _no_react(texts):
    joined = " ".join(texts).casefold()
    assert "react" not in joined and "next.js" not in joined, joined[:300]


def test_terms_from_titles_then_looking_for():
    assert role_terms(ACCOUNTANT) == ["Accountant", "Management Accountant"]
    assert role_terms(NURSE_LOOKING_ONLY) == ["Staff Nurse", "ICU Nurse"]
    assert role_terms(EMPTY) == []
    assert skill_terms(PYTHON_DEV) == ["Django", "FastAPI"]
    assert or_query(["Staff Nurse", "ICU"]) == '("Staff Nurse" OR ICU)'


def test_ai_listing_queries_follow_profile():
    from agent.discovery.jobs.ai_listings import _fixed_queries, profile_queries

    acct = profile_queries(ACCOUNTANT)
    assert acct and all("Accountant" in q for q in acct)
    _no_react(acct)
    # Developer-only boards are not used for an accountant
    assert not any("dice.com" in q or "news.ycombinator" in q for q in acct)
    dev = profile_queries(PYTHON_DEV)
    _no_react(dev)
    assert any("Python Developer" in q for q in dev)
    assert _fixed_queries(5, EMPTY) == []


def test_linkedin_queries_follow_profile():
    from agent.discovery.jobs.linkedin_depth import pick_linkedin_queries

    qs = pick_linkedin_queries(profile=NURSE_LOOKING_ONLY, max_queries=6)
    assert qs
    _no_react([q.query for q in qs])
    assert all('"Staff Nurse"' in q.query for q in qs)
    assert {q.path for q in qs} == {"A", "B"}
    assert pick_linkedin_queries(profile=EMPTY) == []


def test_agency_prompt_follows_profile():
    from agent.discovery.agencies.collect import agency_prompt

    p = agency_prompt(PYTHON_DEV)
    _no_react([p])
    assert "Django" in p and "Python Developer" in p
    assert agency_prompt(EMPTY) == ""
