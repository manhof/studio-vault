"""Tests for safe_fs primitives and no-clobber / Trash call-site upgrades."""

from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Any

import pytest

from studio_vault.backend import AppBackend
from studio_vault.config.settings import AppSettings
from studio_vault.core import bounce_indexer as bounce_mod
from studio_vault.core import demo_exporter as demo_mod
from studio_vault.core import lookup_service as lookup_mod
from studio_vault.core import safe_fs
from studio_vault.core.spotlight_discovery import _clone_directory_apfs
from studio_vault.storage import StudioStorage
from studio_vault.storage.json_sync import ProjectJsonSync


def _write_tiny_wav(path: Path, payload_byte: bytes = b"\x00") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = payload_byte * 160
    hdr = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(data),
        b"WAVE",
        b"fmt ",
        16,
        1,
        2,
        44100,
        44100 * 4,
        4,
        16,
        b"data",
        len(data),
    )
    path.write_bytes(hdr + data)


def _seed_project(tmp_path: Path, storage: StudioStorage, title: str = "Safe Track", status: str = "wip") -> tuple[str, Path]:
    lib_root = tmp_path / "Library"
    song_dir = lib_root / title
    song_dir.mkdir(parents=True, exist_ok=True)
    als_file = song_dir / f"{title}.als"
    als_file.write_bytes(b"als-stub")
    meta = {
        "title": title,
        "artist": "Test Artist",
        "project_type": "original",
        "status": status,
        "als_file": als_file.name,
        "versions": {},
        "release": {"links": {}},
        "mastering": {"files": []},
        "artwork": {},
        "history": [],
    }
    (song_dir / "project.json").write_text(json.dumps(meta), encoding="utf-8")
    pid = ProjectJsonSync.ingest_project_json(storage, str(song_dir), str(song_dir), None, force=True)
    return pid, song_dir


def test_unique_dest_path_increments_on_collision(tmp_path: Path) -> None:
    base = tmp_path / "demo.wav"
    assert safe_fs.unique_dest_path(base) == base
    base.write_bytes(b"v1")
    second = safe_fs.unique_dest_path(base)
    assert second == tmp_path / "demo (2).wav"
    second.write_bytes(b"v2")
    assert safe_fs.unique_dest_path(base) == tmp_path / "demo (3).wav"


def test_atomic_write_bytes_and_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    target = tmp_path / "sub" / "cover.jpg"
    safe_fs.atomic_write_bytes(target, b"first-bytes")
    assert target.read_bytes() == b"first-bytes"
    safe_fs.atomic_write_bytes(target, b"second-bytes")
    assert target.read_bytes() == b"second-bytes"

    def _boom(_src: str, _dst: Path) -> None:
        raise OSError("replace failed")

    monkeypatch.setattr(safe_fs.os, "replace", _boom)
    with pytest.raises(OSError, match="replace failed"):
        safe_fs.atomic_write_bytes(target, b"third-bytes")
    # Original intact and no leftover .tmp files
    assert target.read_bytes() == b"second-bytes"
    assert not list(target.parent.glob("*.tmp"))


def test_safe_copy_no_clobber_preserves_existing(tmp_path: Path) -> None:
    src1 = tmp_path / "src1.wav"
    src2 = tmp_path / "src2.wav"
    src1.write_bytes(b"original-audio")
    src2.write_bytes(b"updated-audio")
    dest = tmp_path / "out" / "track.wav"

    out1 = safe_fs.safe_copy_no_clobber(src1, dest)
    out2 = safe_fs.safe_copy_no_clobber(src2, dest)
    assert out1 == dest
    assert out2 == tmp_path / "out" / "track (2).wav"
    assert out1.read_bytes() == b"original-audio"
    assert out2.read_bytes() == b"updated-audio"


def test_move_to_trash_missing_and_fallback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert safe_fs.move_to_trash(tmp_path / "does_not_exist.txt") is False

    target = tmp_path / "trash_me.txt"
    target.write_text("hello", encoding="utf-8")
    trash_bin = tmp_path / "fake_trash"
    trash_bin.mkdir()

    def _fake_osascript(cmd: list[str], **_kw: Any) -> Any:
        p = Path(cmd[-1])
        p.rename(trash_bin / p.name)
        return type("Proc", (), {"returncode": 0, "stderr": ""})()

    # Force fallback path by shadowing Foundation import
    monkeypatch.setitem(__import__("sys").modules, "Foundation", None)
    monkeypatch.setattr(safe_fs.subprocess, "run", _fake_osascript)
    assert safe_fs.move_to_trash(target) is True
    assert not target.exists()
    assert (trash_bin / "trash_me.txt").is_file()


def test_demo_exporter_no_clobber(tmp_path: Path) -> None:
    storage = StudioStorage(tmp_path / "vault.db")
    try:
        pid, song_dir = _seed_project(tmp_path, storage, title="Neon Pulse", status="wip")
        _write_tiny_wav(song_dir / "Demos" / "Neon Pulse.wav", b"\x01")
        cfg = AppSettings(watched_library_dirs=[str(tmp_path / "Library")], demo_export_dir=str(tmp_path / "DemosOut"))
        indexer = bounce_mod.BounceIndexer(storage, lambda: cfg)
        indexer.index_project_bounces(pid)

        exporter = demo_mod.DemoExporter(storage, lambda: cfg)
        first = exporter.export_demos(dest_dir=tmp_path / "DemosOut")
        second = exporter.export_demos(dest_dir=tmp_path / "DemosOut")
        assert first["exported_count"] == 1
        assert second["exported_count"] == 1
        assert first["files"][0]["dest_filename"] == "Neon Pulse.wav"
        assert second["files"][0]["dest_filename"] == "Neon Pulse (2).wav"
        assert (tmp_path / "DemosOut" / "Neon Pulse.wav").is_file()
        assert (tmp_path / "DemosOut" / "Neon Pulse (2).wav").is_file()
    finally:
        storage.close()


def test_bounce_indexer_import_no_clobber(tmp_path: Path) -> None:
    storage = StudioStorage(tmp_path / "vault.db")
    try:
        pid, song_dir = _seed_project(tmp_path, storage, title="Solar Drift", status="wip")
        cfg = AppSettings(watched_library_dirs=[str(tmp_path / "Library")])
        indexer = bounce_mod.BounceIndexer(storage, lambda: cfg)
        src_a = tmp_path / "bounce_a.wav"
        src_b = tmp_path / "bounce_b.wav"
        _write_tiny_wav(src_a, b"\x11")
        _write_tiny_wav(src_b, b"\x22")

        b1 = indexer.import_bounce_apfs(pid, str(src_a), mix_version="Original Mix", master_type="pre-master")
        b2 = indexer.import_bounce_apfs(pid, str(src_b), mix_version="Original Mix", master_type="pre-master")
        assert b1.file_path_tilde != b2.file_path_tilde
        masters = sorted(p.name for p in (song_dir / "Masters").glob("*.wav"))
        assert len(masters) == 2
        assert any("(2)" in name for name in masters)
    finally:
        storage.close()


def test_lookup_service_artwork_trashes_previous_cover(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage = StudioStorage(tmp_path / "vault.db")
    backend = AppBackend(storage, auto_start_background=False)
    trashed: list[Path] = []
    monkeypatch.setattr(lookup_mod, "move_to_trash", lambda p: (trashed.append(Path(p)), Path(p).unlink(missing_ok=True), True)[2])
    try:
        pid, song_dir = _seed_project(tmp_path, storage, title="Cover Song", status="signed/released")
        img1 = tmp_path / "c1.jpg"
        img2 = tmp_path / "c2.jpg"
        img1.write_bytes(b"\xff\xd8" + b"a" * 600)
        img2.write_bytes(b"\xff\xd8" + b"b" * 600)

        backend.lookup_service.set_project_artwork(pid, str(img1))
        assert not trashed
        backend.lookup_service.set_project_artwork(pid, str(img2))
        assert len(trashed) == 1
        assert trashed[0].name == "cover.jpg"
        assert (song_dir / "Artwork" / "cover.jpg").read_bytes() == img2.read_bytes()
    finally:
        backend.shutdown()
        storage.close()


def test_spotlight_clone_refuses_existing_dest_dir(tmp_path: Path) -> None:
    src = tmp_path / "src_proj"
    dest = tmp_path / "existing_proj"
    src.mkdir()
    dest.mkdir()
    (src / "song.als").write_bytes(b"new")
    sentinel = dest / "precious.als"
    sentinel.write_bytes(b"keep-me")

    with pytest.raises(FileExistsError):
        _clone_directory_apfs(src, dest)
    assert sentinel.read_bytes() == b"keep-me"


def test_promo_and_mix_delete_call_move_to_trash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from studio_vault.backend import mix_api as mix_mod
    from studio_vault.backend import promo_api as promo_mod

    storage = StudioStorage(tmp_path / "vault.db")
    backend = AppBackend(storage, auto_start_background=False)
    trashed: list[Path] = []

    def _fake_trash(p: Path | str) -> bool:
        path_obj = Path(p)
        trashed.append(path_obj)
        path_obj.unlink(missing_ok=True)
        return True

    monkeypatch.setattr(promo_mod, "move_to_trash", _fake_trash)
    monkeypatch.setattr(mix_mod, "move_to_trash", _fake_trash)
    try:
        pid, _song_dir = _seed_project(tmp_path, storage, title="Promo Track", status="wip")
        rep_src = tmp_path / "report.pdf"
        mat_src = tmp_path / "flyer.png"
        rep_src.write_bytes(b"%PDF-1.4")
        mat_src.write_bytes(b"\x89PNG")

        d1 = backend.api_attach_promo_report(pid, str(rep_src), notes="DJ feedback")
        rep_id = d1["promo_reports"][0]["id"]
        backend.api_delete_promo_report(pid, rep_id, delete_file=True)

        d2 = backend.api_attach_promo_material(pid, str(mat_src), notes="Flyer")
        mat_id = d2["mix_meta"]["promo_materials"][0]["id"]
        backend.api_delete_promo_material(pid, mat_id, delete_file=True)

        assert [p.name for p in trashed] == ["report.pdf", "flyer.png"]
    finally:
        backend.shutdown()
        storage.close()
