"""Source health verdicts: failing sources and empty sources become visible."""

import json

from agent.quality import source_health as sh


def _setup(tmp_path, monkeypatch):
    monkeypatch.setenv("UJFA_HEALTH_IN_TESTS", "1")
    monkeypatch.setattr(sh, "_path", lambda: tmp_path / "source_runs.json")
    import agent.quality.source_yield as sy

    monkeypatch.setattr(sy, "_path", lambda: tmp_path / "source_yield.json")
    return sy


def test_blocked_source_turns_red(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    from agent.activity_log import scrape_done

    for _ in range(2):
        scrape_done("public_boards:reddit_forhire", hits=0, errors=["reddit r/forhire: HTTP 403"])
    rows = {r["Source"]: r for r in sh.health_report()}
    assert rows["reddit_forhire"]["Status"] == sh.RED
    assert "403" in rows["reddit_forhire"]["Why"]


def test_empty_runs_amber_then_recover(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    for _ in range(3):
        sh.record_run("hiring_posts", hits=0)
    assert sh.health_report()[0]["Status"] == sh.AMBER
    sh.record_run("hiring_posts", hits=5)
    assert sh.health_report()[0]["Status"] == sh.GREEN


def test_zero_kept_after_many_seen_is_amber(tmp_path, monkeypatch):
    sy = _setup(tmp_path, monkeypatch)
    sy._path().write_text(json.dumps({"lever": {"seen": 579, "kept": 0, "dropped": {"stale": 40}}}))
    rows = sh.health_report()
    assert rows[0]["Source"] == "lever" and rows[0]["Status"] == sh.AMBER
    assert sh.problem_count() == (0, 1)
