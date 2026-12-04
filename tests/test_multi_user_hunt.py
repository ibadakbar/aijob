"""Offline tests: hosted multi-user hunting (each user's own profile + workbook)."""

from __future__ import annotations

import json

import pytest


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    from agent.profile import loader, workspace
    from agent.scheduler import runner

    monkeypatch.setattr(workspace, "DATA", tmp_path)
    monkeypatch.setattr(workspace, "WORKSPACES", tmp_path / "workspaces")
    monkeypatch.setattr(workspace, "ACTIVE_FILE", tmp_path / "active_workspace.json")
    monkeypatch.setattr(runner, "CONTROL_PATH", tmp_path / "control.json")
    monkeypatch.setattr(runner, "STATE_PATH", tmp_path / "state.json")
    loader._CACHE.clear()
    loader._CACHE_MTIME.clear()
    for slug, looking in (("alice", "Bookkeeper"), ("bob", "React developer")):
        d = workspace.workspace_dir(slug)
        (d / "user_profile.json").write_text(
            json.dumps({"looking_for": looking, "target_titles": [looking]}), encoding="utf-8"
        )
    workspace.set_active_slug("bob")
    return tmp_path


def test_workspace_context_does_not_touch_active_file(ws):
    from agent.profile.workspace import get_active_slug, workspace_context

    before = (ws / "active_workspace.json").read_text(encoding="utf-8")
    with workspace_context("alice"):
        assert get_active_slug() == "alice"
        assert (ws / "active_workspace.json").read_text(encoding="utf-8") == before
    assert get_active_slug() == "bob"


def test_arm_two_users_and_stop_one(ws):
    from agent.scheduler import runner

    runner.arm_continuous_hunt(slug="alice")
    runner.arm_continuous_hunt(slug="bob")
    assert runner.armed_slugs() == ["alice", "bob"]
    assert set(runner.AgentRunner()._ready_hunt_slugs()) == {"alice", "bob"}
    left = runner.disarm_continuous_hunt("alice")
    assert left == ["bob"] and runner.want_continuous()
    assert runner.disarm_continuous_hunt("bob") == []
    assert not runner.want_continuous()


def test_inline_all_runs_jobs_clients_contacts_on_that_users_workbook(ws, monkeypatch):
    from agent.dashboard import discover
    from agent.scheduler import runner

    seen = []

    def fake_jobs(store, **k):
        seen.append(("jobs", store.path.parent.name))
        return {"ok": True, "added": 2, "kept": 3}

    def fake_clients(store, **k):
        seen.append(("clients", store.path.parent.name, k.get("discover")))
        return {"ok": True, "added": 4, "kept": 5, "with_email": 1}

    def fake_enrich(store, **k):
        seen.append(("contacts", store.path.parent.name))
        return {"ok": True, "candidates": 7, "enriched": 2}

    monkeypatch.setattr(runner, "run_job_discovery", fake_jobs)
    monkeypatch.setattr(runner, "run_client_discovery", fake_clients)
    monkeypatch.setattr(runner, "run_contact_chain_enrichment", fake_enrich)
    out = discover.run_inline_discovery(engine="all", slug="alice")
    assert out["ok"] and out["added"] == 6
    assert ("jobs", "alice") in seen
    assert ("clients", "alice", False) in seen
    assert ("contacts", "alice") in seen
    assert out["parts"]["contacts"]["found"] == 2


def test_reset_workspace_only_wipes_one_user(ws):
    from tools.reset_agent_clean import reset_workspace

    reset_workspace("alice")
    bob = json.loads((ws / "workspaces" / "bob" / "user_profile.json").read_text(encoding="utf-8"))
    alice = json.loads((ws / "workspaces" / "alice" / "user_profile.json").read_text(encoding="utf-8"))
    assert bob["looking_for"] == "React developer"
    assert not alice.get("looking_for")


def test_fresh_user_with_empty_profile_is_never_hunted(ws):
    from agent.dashboard.discover import start_continuous_hunt
    from agent.profile import workspace
    from agent.scheduler import runner

    workspace.workspace_dir("guest-abc")  # empty workspace, no profile filled
    out = start_continuous_hunt(slug="guest-abc", first_pass=True)
    assert out["discovery"]["skipped"] and not out["continuous"]
    assert "guest-abc" not in runner.armed_slugs()
    workspace.set_active_slug("guest-abc")
    assert runner.AgentRunner()._ready_hunt_slugs() == []


def test_cv_upload_autofills_the_visitors_own_profile(ws):
    """Upload while the global active workspace is someone else: the visitor's form fills."""
    from agent.profile.documents import apply_suggestions_to_profile, process_upload, save_upload
    from agent.profile.loader import get_profile
    from agent.profile.workspace import bind_request_workspace, workspace_dir

    workspace_dir("guest-new")
    bind_request_workspace("guest-new")  # what the dashboard does for this visitor
    cv = (
        "Sara Khan\nSenior Accountant | ACCA\nsara.khan@gmail.com | +92 321 5551234 | Lahore, Pakistan\n"
        "linkedin.com/in/sarakhan\n\nEXPERIENCE\nSenior Accountant, ABC Textiles, 2020 - Present\n"
        "Accountant, XYZ Foods, 2017 - 2020\n\nSKILLS\nQuickBooks, Xero, Excel, IFRS, Audit, Payroll\n"
    ).encode()
    path = save_upload("cv.txt", cv, category="cv")
    assert "guest-new" in str(path)
    res = process_upload(path, apply_to_profile=False, category="cv")
    apply_suggestions_to_profile(res["suggestions"], overwrite_empty_only=True)
    p = get_profile("guest-new", refresh=True)
    assert p.name == "Sara Khan" and p.email == "sara.khan@gmail.com"
    assert p.phone and p.location.startswith("Lahore") and "linkedin.com/in/sarakhan" in p.linkedin
    assert "Accountant" in " ".join(p.target_titles) and p.looking_for and "QuickBooks" in p.skills
    assert p.industry == "Accounting & Finance"
    bob = get_profile("bob", refresh=True)
    assert bob.looking_for == "React developer" and not bob.email
