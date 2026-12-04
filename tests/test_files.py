"""Path traversal + agent text read/write + share/attach under ~/files."""

import io
import time
import zipfile
from pathlib import Path

import pytest

from autonomous.services import bots as bots_svc
from autonomous.services import files as files_svc
from autonomous.services.errors import AutonomousError, Forbidden, NotFound, ValidationError


def test_path_traversal(home):
    bots_svc.create_bot("f1", home=home)
    root = home / "bots" / "f1" / "home"
    (root / "ok.txt").write_text("x")
    entries = files_svc.list_dir("f1", ".", home=home)
    assert any(e["name"] == "ok.txt" for e in entries)
    try:
        files_svc.resolve("f1", "../f1/../../etc/passwd", home=home)
        assert False, "should have raised"
    except Forbidden:
        pass
    p = files_svc.resolve("f1", "ok.txt", home=home)
    assert p == (root / "ok.txt").resolve()


def test_read_write_text(home):
    bots_svc.create_bot("fw", slug="fw", home=home)
    written = files_svc.write_text(
        "fw", "notes/hello.txt", "bonjour\n", home=home
    )
    assert written["path"] == "notes/hello.txt"
    assert written["is_dir"] is False
    got = files_svc.read_text("fw", "notes/hello.txt", home=home)
    assert got["content"] == "bonjour\n"
    assert got["encoding"] == "utf-8"


def test_write_publishes_files_changed(home):
    from autonomous.services.events import BUS

    bots_svc.create_bot("fev", slug="fev", home=home)
    q = BUS.subscribe("*")
    try:
        files_svc.write_text("fev", "live.txt", "x", home=home)
        files_svc.mkdir("fev", ".", "docs", home=home)
        files_svc.delete_path("fev", "live.txt", home=home)
        seen = []
        while True:
            try:
                seen.append(q.get_nowait())
            except Exception:
                break
    finally:
        BUS.unsubscribe("*", q)
    changed = [e for e in seen if e.name == "files.changed" and e.data.get("bot") == "fev"]
    ops = [e.data.get("op") for e in changed]
    assert "write" in ops
    assert "mkdir" in ops
    assert "delete" in ops


def test_read_missing(home):
    bots_svc.create_bot("fm", slug="fm", home=home)
    with pytest.raises(NotFound):
        files_svc.read_text("fm", "nope.txt", home=home)


def test_binary_rejected(home):
    bots_svc.create_bot("fb", slug="fb", home=home)
    root = home / "bots" / "fb" / "home"
    (root / "bin.dat").write_bytes(b"abc\x00def")
    with pytest.raises(AutonomousError) as exc:
        files_svc.read_text("fb", "bin.dat", home=home)
    assert exc.value.code == "binary_file"


def test_files_content_api(home, auth_client):
    bots_svc.create_bot("fapi", slug="fapi", home=home)
    r = auth_client.put(
        "/api/v1/bots/fapi/files/content",
        json={"path": "a.txt", "content": "hi"},
    )
    assert r.status_code == 200
    assert r.get_json()["path"] == "a.txt"
    r2 = auth_client.get("/api/v1/bots/fapi/files/content?path=a.txt")
    assert r2.status_code == 200
    assert r2.get_json()["content"] == "hi"
    r3 = auth_client.get("/api/v1/bots/fapi/files?path=.")
    assert r3.status_code == 200
    assert any(e["name"] == "a.txt" for e in r3.get_json())


def test_share_image_returns_markdown(home, auth_client):
    bots_svc.create_bot("fshare", slug="fshare", home=home)
    root = home / "bots" / "fshare" / "home"
    png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00"
        b"\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    (root / "pic.png").write_bytes(png)
    out = files_svc.share_image("fshare", "pic.png", caption="un crabe", home=home)
    assert out["ok"] is True
    assert out["embedded"] is True
    assert out["markdown"].startswith("![un crabe](")
    assert "/files/raw?path=" in out["markdown"]
    assert "message_id" not in out
    r = auth_client.get("/api/v1/bots/fshare/files/raw?path=pic.png")
    assert r.status_code == 200
    assert r.content_type.startswith("image/png")


def test_attach_file_on_assistant_bubble(home, auth_client):
    bots_svc.create_bot("fatt", slug="fatt", home=home)
    root = home / "bots" / "fatt" / "home"
    (root / "doc.pdf").write_bytes(b"%PDF-1.4 fake")
    out = files_svc.attach_file("fatt", "doc.pdf", home=home)
    assert out["ok"] is True
    assert out["attached"] is True
    assert out["name"] == "doc.pdf"
    from autonomous.services import chat as chat_svc

    bubble = next(
        m
        for m in chat_svc.list_messages("fatt", limit=10, home=home)
        if m["id"] == out["message_id"]
    )
    assert bubble["role"] == "assistant"
    assert len(bubble["attachments"]) == 1
    assert bubble["attachments"][0]["path"] == "doc.pdf"
    # Images must not go through attach.
    (root / "x.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 8)
    with pytest.raises(AutonomousError) as exc:
        files_svc.attach_file("fatt", "x.png", home=home)
    assert exc.value.code == "use_share_image"
    r = auth_client.post(
        "/api/v1/bots/fatt/files/attach",
        json={"path": "doc.pdf"},
    )
    assert r.status_code == 200


def test_write_refuses_overwrite_image(home):
    bots_svc.create_bot("fow", slug="fow", home=home)
    root = home / "bots" / "fow" / "home"
    (root / "x.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 20)
    with pytest.raises(AutonomousError) as exc:
        files_svc.write_text("fow", "x.png", "oops", home=home)
    assert exc.value.code == "refuse_overwrite_binary"


def test_list_dir_reports_folder_size(home):
    bots_svc.create_bot("fsz", slug="fsz", home=home)
    root = home / "bots" / "fsz" / "home"
    folder = root / "docs"
    folder.mkdir()
    (folder / "a.txt").write_bytes(b"12345")
    (folder / "b.txt").write_bytes(b"abc")
    entries = files_svc.list_dir("fsz", ".", home=home)
    docs = next(e for e in entries if e["name"] == "docs")
    assert docs["is_dir"] is True
    assert docs["size"] == 8


def test_move_into_folder(home, auth_client):
    bots_svc.create_bot("fmv", slug="fmv", home=home)
    root = home / "bots" / "fmv" / "home"
    (root / "CV").mkdir()
    (root / "note.pdf").write_bytes(b"%PDF")
    out = files_svc.move_path("fmv", "note.pdf", "CV", home=home)
    assert out["path"] == "CV/note.pdf"
    assert (root / "CV" / "note.pdf").is_file()
    assert not (root / "note.pdf").exists()
    r = auth_client.post(
        "/api/v1/bots/fmv/files/move",
        json={"src": "CV/note.pdf", "dest": "."},
    )
    assert r.status_code == 200
    assert r.get_json()["path"] == "note.pdf"
    assert (root / "note.pdf").is_file()


def test_files_and_legacy_shared_prefixes(home):
    bots_svc.create_bot("alias", slug="alias", home=home)
    root = home / "bots" / "alias" / "home"
    written = files_svc.write_text(
        "alias", "~/files/notes/a.txt", "a\n", home=home
    )
    assert written["path"] == "notes/a.txt"
    assert files_svc.resolve("alias", "~/shared/notes/a.txt", home=home) == (
        root / "notes" / "a.txt"
    ).resolve()
    assert files_svc.resolve("alias", "files/notes/a.txt", home=home) == (
        root / "notes" / "a.txt"
    ).resolve()
    files_svc.write_text("alias", "files.txt", "b\n", home=home)
    assert (root / "files.txt").read_text() == "b\n"
    from autonomous.services.pi_rpc import _CORE_SYSTEM_HINT

    assert "~/files" in _CORE_SYSTEM_HINT
    assert "private to this bot" in _CORE_SYSTEM_HINT
    assert "Never use the old name ~/shared" in _CORE_SYSTEM_HINT


def test_upload_cap_is_ten_gigabytes_and_rejects_the_overflow(home, monkeypatch):
    assert files_svc.MAX_CHAT_FILE_BYTES == 10 * 1024 ** 3
    assert files_svc.MAX_MAIL_ATTACHMENT_BYTES == 50 * 1024 * 1024
    bots_svc.create_bot("big", slug="big", home=home)
    monkeypatch.setattr(files_svc, "MAX_CHAT_FILE_BYTES", 4)
    with pytest.raises(AutonomousError) as exc:
        files_svc.save_chat_upload(
            "big", filename="a.bin", stream=io.BytesIO(b"12345"), home=home
        )
    assert exc.value.code == "file_too_large"
    upload_root = home / "bots" / "big" / "home" / "upload"
    assert not list(upload_root.rglob("a.bin"))


def test_share_and_attach_have_no_size_cap(home):
    bots_svc.create_bot("fbig", slug="fbig", home=home)
    root = home / "bots" / "fbig" / "home"
    (root / "big.png").write_bytes(b"\x89PNG" + b"\x00" * (26 * 1024 * 1024))
    out = files_svc.share_image("fbig", "big.png", home=home)
    assert out["ok"] is True
    assert out["bytes"] > 25 * 1024 * 1024
    (root / "big.pdf").write_bytes(b"%PDF" + b"\x00" * (26 * 1024 * 1024))
    attached = files_svc.attach_file("fbig", "big.pdf", home=home)
    assert attached["ok"] is True
    assert attached["bytes"] > 25 * 1024 * 1024


def test_zip_directory_and_api(home, auth_client):
    bots_svc.create_bot("fzip", slug="fzip", home=home)
    root = home / "bots" / "fzip" / "home"
    folder = root / "test"
    folder.mkdir()
    (folder / "a.txt").write_text("hello", encoding="utf-8")
    nested = folder / "sub"
    nested.mkdir()
    (nested / "b.txt").write_text("world", encoding="utf-8")
    # Symlink must be skipped (and must not escape).
    (folder / "link.txt").symlink_to("a.txt")

    check = files_svc.zip_check("fzip", "test", home=home)
    assert check["ok"] is True
    assert check["entries"] == 2
    assert check["bytes"] == len("hello") + len("world")
    assert check["max_bytes"] == files_svc.MAX_ZIP_UNCOMPRESSED_BYTES
    assert check["max_entries"] == files_svc.MAX_ZIP_ENTRIES

    buf, name = files_svc.zip_directory("fzip", "test", home=home)
    try:
        assert name == "test.zip"
        with zipfile.ZipFile(buf) as zf:
            names = set(zf.namelist())
            assert "test/a.txt" in names
            assert "test/sub/b.txt" in names
            assert "test/link.txt" not in names
            assert zf.read("test/a.txt") == b"hello"
    finally:
        buf.close()

    with pytest.raises(ValidationError) as exc:
        files_svc.zip_directory("fzip", "test/a.txt", home=home)
    assert exc.value.code == "not_a_directory"

    r = auth_client.get("/api/v1/bots/fzip/files/zip?path=test")
    assert r.status_code == 200
    assert r.content_type.startswith("application/zip")
    assert "test.zip" in (r.headers.get("Content-Disposition") or "")
    with zipfile.ZipFile(io.BytesIO(r.data)) as zf:
        assert zf.read("test/a.txt") == b"hello"

    root_zip = auth_client.get("/api/v1/bots/fzip/files/zip?path=.")
    assert root_zip.status_code == 200
    assert "files.zip" in (root_zip.headers.get("Content-Disposition") or "")

    api_check = auth_client.get("/api/v1/bots/fzip/files/zip/check?path=test")
    assert api_check.status_code == 200
    assert api_check.get_json()["ok"] is True

    started = auth_client.post(
        "/api/v1/bots/fzip/files/zip",
        json={"path": "test"},
    )
    assert started.status_code == 200
    job = started.get_json()
    job_id = job["id"]
    for _ in range(40):
        snap = auth_client.get(f"/api/v1/bots/fzip/files/zip/jobs/{job_id}")
        assert snap.status_code == 200
        body = snap.get_json()
        if body["status"] in ("ready", "error"):
            break
        time.sleep(0.05)
    else:
        raise AssertionError("zip job did not finish")
    assert body["status"] == "ready"
    assert body["progress"] == 100
    dl = auth_client.get(f"/api/v1/bots/fzip/files/zip/jobs/{job_id}/download")
    assert dl.status_code == 200
    with zipfile.ZipFile(io.BytesIO(dl.data)) as zf:
        assert zf.read("test/a.txt") == b"hello"


def test_zip_check_refuses_oversize(home, auth_client):
    from autonomous.services import settings as settings_svc

    bots_svc.create_bot("fbigzip", slug="fbigzip", home=home)
    root = home / "bots" / "fbigzip" / "home"
    (root / "fat.bin").write_bytes(b"x" * 1000)
    settings_svc.set_value("files.zip_max_bytes", 1024 * 1024, home=home)  # 1 MB floor
    # Still too big for a tiny custom cap via direct set below floor for the check path:
    # zip_limits falls back if < 1 MB, so exercise the setting at exactly 1 MB with a larger file.
    (root / "fat.bin").write_bytes(b"x" * (1024 * 1024 + 10))
    check = files_svc.zip_check("fbigzip", ".", home=home)
    assert check["ok"] is False
    assert check["code"] == "zip_too_large"
    assert check["max_bytes"] == 1024 * 1024

    with pytest.raises(ValidationError) as exc:
        files_svc.zip_preflight("fbigzip", ".", home=home)
    assert exc.value.code == "zip_too_large"

    api = auth_client.get("/api/v1/bots/fbigzip/files/zip/check?path=.")
    assert api.status_code == 200
    body = api.get_json()
    assert body["ok"] is False
    assert body["code"] == "zip_too_large"

    refused = auth_client.post(
        "/api/v1/bots/fbigzip/files/zip",
        json={"path": "."},
    )
    assert refused.status_code == 400


def test_zip_limits_from_settings(home, auth_client):
    from autonomous.services import settings as settings_svc

    bots_svc.create_bot("flimitz", slug="flimitz", home=home)
    root = home / "bots" / "flimitz" / "home"
    (root / "a.txt").write_text("hi", encoding="utf-8")
    settings_svc.set_many(
        {"files.zip_max_bytes": 5 * 1024 * 1024, "files.zip_max_entries": 12},
        home=home,
    )
    check = files_svc.zip_check("flimitz", ".", home=home)
    assert check["ok"] is True
    assert check["max_bytes"] == 5 * 1024 * 1024
    assert check["max_entries"] == 12

    bad = auth_client.put(
        "/api/v1/settings",
        json={"files.zip_max_bytes": 100},
    )
    assert bad.status_code == 400

