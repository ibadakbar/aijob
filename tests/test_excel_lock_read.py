"""Dashboard reads must not crash while the agent holds the workbook lock."""

import threading
import time

from filelock import FileLock

from agent.storage import excel_store
from agent.storage.excel_store import ExcelStore


def test_read_falls_back_when_lock_is_held(tmp_path, monkeypatch):
    monkeypatch.setattr(excel_store, "READ_LOCK_WAIT_S", 0.3)
    store = ExcelStore(tmp_path / "opportunities.xlsx")
    store.ensure_workbook()

    held = threading.Event()
    release = threading.Event()

    def agent_write():
        with FileLock(str(store.lock_path)):
            held.set()
            release.wait(10)

    t = threading.Thread(target=agent_write)
    t.start()
    held.wait(5)
    try:
        start = time.time()
        assert store.load_all_opportunities() == []
        assert time.time() - start < 5
    finally:
        release.set()
        t.join()


def test_schema_migration_runs_once_per_workbook(tmp_path, monkeypatch):
    store = ExcelStore(tmp_path / "opportunities.xlsx")
    store.ensure_workbook()
    calls = []
    monkeypatch.setattr(ExcelStore, "_migrate_schema_unlocked", lambda self: calls.append(1))
    excel_store._MIGRATED.discard(str(store.path.resolve()))
    for _ in range(3):
        store.load_all_opportunities()
    assert len(calls) == 1
