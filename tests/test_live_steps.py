from agent.dashboard.live_steps import parse_round, render_markdown

LOG = """[10:00:00] USER ▶ alice
[10:00:01] ▶ ENGINE START: jobs — cycle=1
[10:00:02] SCRAPE ▶ freehire:profile_titles | query=x
[10:00:03] SCRAPE ✔ freehire:profile_titles → 12 hits
[10:00:04] SCRAPE ▶ jobspy_profile | query=x
[10:00:05] SCRAPE ✔ jobspy_profile → 5 hits
[10:00:06] SAVE  ✔ added=4 updated=0 kept=4 dropped=0
[10:00:07] ✔ ENGINE DONE: jobs | cycle=1 added=4 kept=4
[10:00:08] USER ▶ bob
[10:00:09] ▶ ENGINE START: jobs — cycle=1
[10:00:10] SCRAPE ▶ freehire:profile_titles | query=y
[10:00:11] USER ▶ alice
[10:00:12] ▶ ENGINE START: clients — limit=150
[10:00:13] SCRAPE ▶ public_boards:reddit_forhire | limit=200
""".splitlines()


def test_round_for_one_user_only():
    info = parse_round(LOG, "alice")
    assert info["engines"]["jobs"]["status"] == "done"
    assert info["engines"]["jobs"]["added"] == 4
    assert info["engines"]["clients"]["status"] == "running"
    md = render_markdown(info, agent_alive=True)
    assert "4 new saved" in md and "Reddit hiring posts — searching" in md
    assert "Emails & phones** — waiting" in md


def test_other_user_round_separate():
    info = parse_round(LOG, "bob")
    assert info["engines"]["jobs"]["status"] == "running"
    assert "clients" not in info["engines"]


def test_empty_log_says_getting_ready():
    assert "Getting ready" in render_markdown(parse_round([], "x"), agent_alive=True)


def test_start_restarts_stale_worker_in_continuous_mode(monkeypatch, tmp_path):
    from datetime import datetime, timedelta

    import pytest

    import agent.scheduler.runner as r

    calls = []
    monkeypatch.setattr(r, "is_agent_alive", lambda: True)
    monkeypatch.setattr(r, "want_continuous", lambda: True)
    monkeypatch.setattr(r, "load_state", lambda: {"started_at": (datetime.now() - timedelta(hours=1)).isoformat()})
    monkeypatch.setattr(r, "_agent_code_mtime", lambda: datetime.now().timestamp())
    monkeypatch.setattr(r, "request_stop_agent", lambda **k: calls.append("stop"))
    monkeypatch.setattr(r, "set_control", lambda *a, **k: calls.append(a[0]))
    monkeypatch.setattr(r, "load_control", lambda: {"continuous": True, "focus_slug": "a"})
    monkeypatch.setattr(r.time, "sleep", lambda s: None)

    class Boom(Exception):
        pass

    def _popen(*a, **k):
        raise Boom

    monkeypatch.setattr(r.subprocess, "Popen", _popen)
    monkeypatch.setattr(r, "ROOT", tmp_path)
    with pytest.raises(Boom):
        r.start_agent_process()
    assert calls[0] == "stop"


def test_fresh_worker_not_restarted(monkeypatch):
    from datetime import datetime

    import agent.scheduler.runner as r

    monkeypatch.setattr(r, "_agent_code_mtime", lambda: 0.0)
    assert r._worker_is_stale({"started_at": datetime.now().isoformat()}) is False
