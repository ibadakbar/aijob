from agent.dashboard.listing_filters import (
    apply_filters,
    contact_kinds,
    eligibility,
    options,
    role_families,
    source_group,
    technologies,
)
from agent.models.opportunity import OpportunityRecord


def _r(i, **kw):
    base = dict(id=str(i), role_or_title="Dev", company="C", opportunity_type="job")
    base.update(kw)
    return OpportunityRecord(**base)


ROWS = [
    _r(1, source_name="jobspy", source_url="https://www.linkedin.com/jobs/view/1", remote_type="remote", country="DE"),
    _r(2, source_name="hiring_posts", source_url="https://www.linkedin.com/posts/x_hiring-1", remote_type="onsite",
       country="QA", contact_email="a@b.com"),
    _r(3, source_name="hiring_posts", source_url="https://t.me/gulfjobs/5", remote_type="", contact_phone="+97455"),
    _r(4, source_name="freehire", source_url="https://freehire.me/j/1", remote_type="hybrid", opportunity_type="client"),
]


def test_source_groups():
    assert [source_group(r) for r in ROWS] == ["LinkedIn", "LinkedIn posts", "Telegram", "Freehire"]


def test_filters_combine():
    assert [r.id for r in apply_filters(ROWS, {"mode": ["remote"]})] == ["1"]
    assert [r.id for r in apply_filters(ROWS, {"source": ["LinkedIn", "LinkedIn posts"], "mode": ["onsite"]})] == ["2"]
    assert [r.id for r in apply_filters(ROWS, {"contact": ["Has email", "Has phone"]})] == ["2", "3"]
    assert [r.id for r in apply_filters(ROWS, {"type": ["client"]})] == ["4"]
    assert len(apply_filters(ROWS, {})) == 4


def test_options_and_contact():
    o = options(ROWS)
    assert "unknown" in o["mode"] and "Telegram" in o["source"]
    assert contact_kinds(ROWS[0]) == {"No contact"}


def test_role_families():
    assert role_families(_r(10, role_or_title="Senior Frontend Engineer (React)")) == {"Frontend"}
    assert role_families(_r(11, role_or_title="Full-Stack Developer, MERN")) == {"Full Stack"}
    assert role_families(_r(12, role_or_title="Backend Engineer")) == {"Backend"}
    assert role_families(_r(13, role_or_title="Software Engineer")) == {"Software (general)"}
    assert role_families(_r(14, role_or_title="Accountant")) == {"Other"}
    assert role_families(_r(15, role_or_title="Desenvolvedor React Sênior")) == {"Frontend"}
    assert role_families(_r(18, role_or_title="Full Stack Developer (React/Node)")) == {"Full Stack"}
    assert role_families(_r(16, role_or_title="React Native Developer")) == {"Mobile"}
    assert "Lead / Architect" in role_families(_r(17, role_or_title="Director of Engineering"))


def test_technologies():
    r = _r(20, role_or_title="Full Stack Engineer", required_skills="React, Next.js, TypeScript, Node.js",
           description="We use PostgreSQL on AWS. Bonus: React Native.")
    t = technologies(r)
    assert {"React", "Next.js", "TypeScript", "Node.js", "PostgreSQL", "AWS", "React Native"} <= t
    assert "Java" not in t  # JavaScript-like text must not count as Java
    # Ambiguous words only count from title / skills, not prose
    prose = _r(21, role_or_title="Developer", description="Swift delivery, go above and beyond, express ideas")
    assert technologies(prose) == {"Not detected"}
    assert "Go" in technologies(_r(22, role_or_title="Golang Engineer"))


def test_tech_and_role_filters_combine():
    rows = [
        _r(30, role_or_title="Frontend Engineer", required_skills="React"),
        _r(31, role_or_title="Backend Engineer", required_skills="Python, Django"),
        _r(32, role_or_title="Full Stack Developer", required_skills="React, Node.js"),
    ]
    assert [r.id for r in apply_filters(rows, {"tech": ["React"]})] == ["30", "32"]
    assert [r.id for r in apply_filters(rows, {"tech": ["React"], "role": ["Full Stack"]})] == ["32"]
    assert "React" in options(rows)["tech"]


def test_eligibility():
    assert eligibility(_r(40, remote_type="remote", path="A")) == "Remote"
    assert eligibility(_r(41, remote_type="remote", path="A", visa_sponsorship="yes")) == "Remote + visa"
    assert eligibility(_r(42, remote_type="onsite", path="B", visa_sponsorship="yes")) == "Visa / relocation"
    assert eligibility(_r(43, remote_type="hybrid", relocation_support="yes")) == "Visa / relocation"
    assert eligibility(_r(44, remote_type="onsite", path="PK", country="Pakistan")) == "Pakistan (any mode)"
    assert eligibility(_r(45, remote_type="onsite")) == "Not eligible"
    assert [r.id for r in apply_filters([_r(46, remote_type="onsite", path="PK"), _r(47, remote_type="onsite")],
                                        {"eligible": ["Pakistan (any mode)"]})] == ["46"]


def test_old_relaxed_onsite_rows_not_eligible():
    assert eligibility(_r(48, remote_type="onsite", path="C", country="DE")) == "Not eligible"


def test_is_fully_remote():
    from types import SimpleNamespace as R
    from agent.dashboard.listing_filters import is_fully_remote

    assert is_fully_remote(R(remote_type="remote", path="A", role_or_title="React Dev", location="Worldwide"))
    assert is_fully_remote(R(remote_type="", path="A", role_or_title="Frontend", location=""))
    assert not is_fully_remote(R(remote_type="", path="C", role_or_title="Frontend", location=""))
    assert not is_fully_remote(R(remote_type="hybrid", path="B", role_or_title="Dev", location="Berlin"))
    assert not is_fully_remote(R(remote_type="onsite", path="PK", role_or_title="Dev", location="Lahore"))
    assert not is_fully_remote(R(remote_type="remote", path="PK", role_or_title="Full Stack (Lahore Onsite)", location="Pakistan"))
    assert not is_fully_remote(R(remote_type="remote", path="A", role_or_title="Frontend | Hybrid", location="London"))
