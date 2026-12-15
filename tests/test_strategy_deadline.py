"""A stuck strategy must not freeze the agent (the cycle still saves its jobs)."""

import threading
import time

import pytest

from agent.discovery.jobs import ingest


def test_returns_value_when_fast():
    assert ingest._with_deadline("t_fast", lambda x: x * 2, 21, seconds=5) == 42


def test_gives_up_on_stuck_call_and_skips_while_still_stuck():
    release = threading.Event()
    start = time.time()
    with pytest.raises(ingest.StrategyTimeout):
        ingest._with_deadline("t_stuck", release.wait, 30, seconds=0.3)
    assert time.time() - start < 3
    with pytest.raises(ingest.StrategyTimeout, match="still stuck"):
        ingest._with_deadline("t_stuck", lambda: 1, seconds=1)
    release.set()
    time.sleep(0.2)
    assert ingest._with_deadline("t_stuck", lambda: 1, seconds=1) == 1


def test_errors_pass_through():
    def boom():
        raise ValueError("bad")

    with pytest.raises(ValueError):
        ingest._with_deadline("t_err", boom, seconds=5)
