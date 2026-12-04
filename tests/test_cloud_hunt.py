import sys
import threading
import time


def _fresh():
    if hasattr(sys, "_ujfa_cloud_hunts"):
        del sys._ujfa_cloud_hunts


def test_cloud_start_keeps_searching_until_stop(monkeypatch):
    _fresh()
    import agent.dashboard.discover as d
    from agent.dashboard import cloud_hunt

    calls = []
    ran = threading.Event()

    def fake_inline(engine="all", slug=None, progress=None):
        calls.append((engine, slug))
        ran.set()
        return {"added": 2}

    monkeypatch.setattr(d, "is_streamlit_cloud", lambda: True)
    monkeypatch.setattr(d, "run_inline_discovery", fake_inline)
    monkeypatch.setattr(cloud_hunt, "ROUND_GAP_MINUTES", 0.0005)

    import agent.profile.match as m
    monkeypatch.setattr(m, "profile_is_ready", lambda p: True)

    out = d.start_continuous_hunt(slug="cloudy", first_pass=True)
    assert out["continuous"] and out["agent_alive"]
    assert out["discovery"]["reason"] == "already_running_continuous"
    assert ran.wait(5)
    time.sleep(0.3)
    assert cloud_hunt.is_running("cloudy")
    assert len(calls) >= 2 and calls[0] == ("all", "cloudy")  # repeats on its own

    d.stop_continuous_hunt("cloudy")
    for _ in range(50):
        if not cloud_hunt.is_running("cloudy"):
            break
        time.sleep(0.05)
    assert not cloud_hunt.is_running("cloudy")
    _fresh()


def test_cloud_start_refuses_unready_profile(monkeypatch):
    _fresh()
    import agent.dashboard.discover as d
    from agent.dashboard import cloud_hunt
    import agent.profile.match as m

    monkeypatch.setattr(d, "is_streamlit_cloud", lambda: True)
    monkeypatch.setattr(m, "profile_is_ready", lambda p: False)
    out = d.start_continuous_hunt(slug="emptyone")
    assert out["continuous"] is False
    assert not cloud_hunt.is_running("emptyone")
    _fresh()
