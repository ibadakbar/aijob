"""Skills are searched together with the role, never on their own as a 'title'."""

from agent.profile.packs import packs_from_profile
from agent.profile.schema import UserProfile


def _packs(**kw):
    return {p.id: p for p in packs_from_profile(UserProfile.from_dict(kw))}


def test_skills_pack_requires_the_role():
    packs = _packs(looking_for="Accountant", skills=["Excel", "QuickBooks", "IFRS"])
    q = packs["profile_skills"].jobspy_query
    assert q.startswith("(Accountant)") and "QuickBooks" in q


def test_no_search_is_skills_only():
    packs = _packs(looking_for="Full Stack Developer", skills=["React", "Shopify", "Node.js"])
    for pid in ("profile_titles", "emergency_profile_wide"):
        q = packs[pid].jobspy_query
        assert "Shopify" not in q and "Full Stack Developer" in q, (pid, q)


def test_freehire_alternatives_stay_within_five():
    packs = _packs(target_titles=["A Dev", "B Dev", "C Dev"], skills=["s1", "s2", "s3", "s4"], looking_for="A Dev")
    assert packs["profile_skills"].freehire_q.count(" OR ") <= 3
