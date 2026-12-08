"""Mobile-number workspaces + Supabase backup/restore (with a fake Storage API)."""

import json
from types import SimpleNamespace
from urllib.parse import unquote

import pytest

from agent.profile.phone import display_phone, is_phone_slug, normalize_phone, phone_slug


@pytest.mark.parametrize(
    "raw, digits",
    [("+92 300 1234567", "923001234567"), ("0092-300-1234567", "923001234567"),
     ("+44 (20) 7946 0958", "442079460958")],
)
def test_normalize_phone_ok(raw, digits):
    assert normalize_phone(raw) == (digits, "")


@pytest.mark.parametrize("raw", ["", "0300 1234567", "+92 12", "call me", "+1234567890123456"])
def test_normalize_phone_rejects(raw):
    digits, err = normalize_phone(raw)
    assert digits == "" and err


def test_phone_slug_roundtrip():
    s = phone_slug("923001234567")
    assert s == "m-923001234567" and is_phone_slug(s)
    assert not is_phone_slug("guest-abcd") and not is_phone_slug("m-12ab")
    assert display_phone(s) == "+923001234567"


class FakeStorage:
    """Tiny in-memory stand-in for the Supabase Storage REST API."""

    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def __call__(self, method, path, **kw):
        if path.startswith("bucket"):
            return SimpleNamespace(status_code=200, text="", json=lambda: {})
        if method == "POST" and path.startswith("object/list/"):
            prefix = kw["json"]["prefix"]
            names: dict[str, bool] = {}
            for key in self.objects:
                if key.startswith(prefix):
                    rest = key[len(prefix):]
                    head, _, tail = rest.partition("/")
                    names[head] = names.get(head, False) or bool(tail)
            items = [{"name": n, "id": None if is_dir else "x"} for n, is_dir in sorted(names.items())]
            return SimpleNamespace(status_code=200, json=lambda: items, text="")
        if path.startswith("object/"):
            _, _bucket, *rest = path.split("/", 2)
            obj = unquote(rest[0]) if rest else ""
            if method == "POST":
                self.objects[obj] = kw["content"]
                return SimpleNamespace(status_code=200, text="")
            if method == "GET":
                if obj in self.objects:
                    return SimpleNamespace(status_code=200, content=self.objects[obj])
                return SimpleNamespace(status_code=404, content=b"")
            if method == "DELETE":
                for pre in kw["json"]["prefixes"]:
                    self.objects.pop(pre, None)
                return SimpleNamespace(status_code=200, text="")
        raise AssertionError(f"unexpected {method} {path}")


@pytest.fixture
def cloud(tmp_path, monkeypatch):
    from agent.profile import workspace
    from agent.storage import supabase_sync

    monkeypatch.setenv("UJFA_SYNC_IN_TESTS", "1")
    monkeypatch.setattr(workspace, "WORKSPACES", tmp_path / "workspaces")
    monkeypatch.setattr(supabase_sync, "config", lambda: {"url": "https://x.supabase.co", "key": "k", "bucket": "b"})
    fake = FakeStorage()
    monkeypatch.setattr(supabase_sync, "_request", fake)
    monkeypatch.setattr(supabase_sync, "_bucket_ready", False)
    monkeypatch.setattr(supabase_sync, "_restored", set())
    return SimpleNamespace(sync=supabase_sync, fake=fake, root=tmp_path / "workspaces")


def _write(base, rel, data):
    p = base / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data if isinstance(data, bytes) else data.encode())
    return p


def test_push_then_restore_on_fresh_server(cloud):
    slug = "m-923001234567"
    ws = cloud.root / slug
    _write(ws, "user_profile.json", json.dumps({"name": "Sara", "looking_for": "Nurse"}))
    _write(ws, "opportunities.xlsx", b"XLSX-BYTES")
    _write(ws, "documents/cv/cv.pdf", b"%PDF")
    _write(ws, "tmp/agent_state.json", "{}")  # scratch: never uploaded
    _write(ws, "opportunities.lock", "")

    out = cloud.sync.push_workspace(slug)
    assert out["ok"] and out["uploaded"] == 3
    assert set(cloud.fake.objects) == {
        f"ws/{slug}/user_profile.json", f"ws/{slug}/opportunities.xlsx", f"ws/{slug}/documents/cv/cv.pdf"
    }
    # Unchanged files are not uploaded again
    assert cloud.sync.push_workspace(slug)["uploaded"] == 0

    # Fresh server: local files gone (Streamlit Cloud restart)
    import shutil

    shutil.rmtree(ws)
    assert cloud.sync.remote_has(slug)
    res = cloud.sync.ensure_restored(slug)
    assert res["downloaded"] == 3
    assert (ws / "opportunities.xlsx").read_bytes() == b"XLSX-BYTES"
    assert (ws / "documents/cv/cv.pdf").read_bytes() == b"%PDF"
    assert json.loads((ws / "user_profile.json").read_text())["name"] == "Sara"


def test_removed_document_is_deleted_remotely(cloud):
    slug = "m-441234567890"
    ws = cloud.root / slug
    doc = _write(ws, "documents/cv/old.pdf", b"old")
    cloud.sync.push_workspace(slug)
    doc.unlink()
    out = cloud.sync.push_workspace(slug)
    assert out["deleted"] == 1
    assert f"ws/{slug}/documents/cv/old.pdf" not in cloud.fake.objects


def test_empty_local_profile_is_replaced_by_saved_one(cloud):
    slug = "m-923001234567"
    ws = cloud.root / slug
    cloud.fake.objects[f"ws/{slug}/user_profile.json"] = json.dumps({"name": "Saved"}).encode()
    _write(ws, "user_profile.json", json.dumps({"name": "", "target_titles": []}))
    cloud.sync.ensure_restored(slug)
    assert json.loads((ws / "user_profile.json").read_text())["name"] == "Saved"


def test_disabled_without_config(monkeypatch):
    from agent.storage import supabase_sync

    monkeypatch.setenv("UJFA_SYNC_IN_TESTS", "1")
    monkeypatch.setattr(supabase_sync, "config", lambda: {"url": "", "key": "", "bucket": "b"})
    assert not supabase_sync.enabled()
    assert supabase_sync.push_workspace("m-1")["skipped"] == "disabled"


def test_guest_data_moves_to_phone_workspace(cloud):
    from agent.dashboard.phone_gate import adopt_phone_workspace

    _write(cloud.root / "guest-abc", "user_profile.json", json.dumps({"name": "Ali", "looking_for": "Chef"}))
    _write(cloud.root / "guest-abc", "documents/cv/cv.pdf", b"%PDF")
    out = adopt_phone_workspace("m-923001112222", from_slug="guest-abc")
    assert out["source"] == "guest"
    assert (cloud.root / "m-923001112222" / "documents/cv/cv.pdf").is_file()


def test_saved_workspace_wins_over_guest(cloud):
    from agent.dashboard.phone_gate import adopt_phone_workspace

    slug = "m-923003334444"
    cloud.fake.objects[f"ws/{slug}/user_profile.json"] = json.dumps({"name": "Returning"}).encode()
    _write(cloud.root / "guest-x", "user_profile.json", json.dumps({"name": "Guest"}))
    out = adopt_phone_workspace(slug, from_slug="guest-x")
    assert out["source"] == "cloud"
    assert json.loads((cloud.root / slug / "user_profile.json").read_text())["name"] == "Returning"
