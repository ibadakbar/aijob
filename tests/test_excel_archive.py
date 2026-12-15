"""Archiving finished rows keeps the workbook small without re-adding old jobs."""

from datetime import datetime, timedelta

from agent.models.opportunity import OpportunityRecord
from agent.quality import freshness
from agent.storage.excel_store import ExcelStore, load_archived_seen


def _rec(i: int, status: str, days_ago: int) -> OpportunityRecord:
    d = (datetime.now() - timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M")
    return OpportunityRecord(id=f"r{i}", company=f"Co{i}", role_or_title=f"Dev {i}", opportunity_type="job",
                             source_url=f"https://jobs.co/{i}", status=status, discovered_date=d)


def _backdate(store, ages):
    """The store stamps Discovered Date on create; set real ages for the test."""
    from openpyxl import load_workbook

    wb = load_workbook(store.path)
    for ws in wb.worksheets:
        h = [c.value for c in ws[1]]
        if "ID" not in h or "Discovered Date" not in h:
            continue
        for r in range(2, ws.max_row + 1):
            rid = ws.cell(r, h.index("ID") + 1).value
            if rid in ages:
                d = datetime.now() - timedelta(days=ages[rid])
                ws.cell(r, h.index("Discovered Date") + 1).value = d.strftime("%Y-%m-%d %I:%M:%S %p")
    wb.save(store.path)


def test_archive_moves_old_finished_rows_and_remembers_them(tmp_path, monkeypatch):
    store = ExcelStore(tmp_path / "opportunities.xlsx", backup_dir=tmp_path / "b", lock_path=tmp_path / "l.lock")
    store.upsert_opportunities(
        [_rec(1, "expired", 30), _rec(2, "new", 30), _rec(3, "expired", 1), _rec(4, "disqualified", 20)],
        backup=False,
    )
    for _ in range(3):  # repeat runs log extra "updated" history rows
        store.upsert_opportunities([_rec(2, "new", 30)], backup=False)
    _backdate(store, {"r1": 30, "r2": 30, "r3": 1, "r4": 20})

    out = store.archive_old(older_than_days=7)
    assert out["rows_archived"] == 2
    assert out["history_trimmed"] >= 2  # 3 "updated" entries for r2 -> keep the latest
    left = {r.id for r in store.load_all_opportunities()}
    assert left == {"r2", "r3"}  # fresh expired row stays until it is old enough

    from openpyxl import load_workbook
    arch = load_workbook(store.archive_path, read_only=True)
    assert arch["All Opportunities"].max_row == 3  # header + 2
    arch.close()

    seen = load_archived_seen(store.archived_seen_path)
    assert "https://jobs.co/1" in seen["urls"] and "https://jobs.co/4" in seen["urls"]

    # The duplicate check still treats archived jobs as seen
    monkeypatch.setattr("agent.profile.workspace.workspace_dir", lambda slug=None: tmp_path)
    index = freshness.merge_external_seen({"urls": set(), "pairs": set()})
    assert "https://jobs.co/1" in index["urls"]


def test_archive_noop_when_nothing_to_move(tmp_path):
    store = ExcelStore(tmp_path / "o.xlsx", backup_dir=tmp_path / "b", lock_path=tmp_path / "l.lock")
    store.upsert_opportunities([_rec(1, "new", 1)], backup=False)
    out = store.archive_old()
    assert out["rows_archived"] == 0 and not store.archive_path.exists()
