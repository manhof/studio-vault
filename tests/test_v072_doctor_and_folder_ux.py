"""Tests for v0.7.2 deep plugin health scanner, self-healing cache, and folder rename UX."""

from __future__ import annotations

import functools
import gzip
import json
import os
import plistlib
import sqlite3
import struct
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from studio_vault.backend import AppBackend  # noqa: E402
from studio_vault.config.settings import AppSettings  # noqa: E402
from studio_vault.core.doctor_service import DoctorService  # noqa: E402
from studio_vault.core.plugin_registry import build_plugin_catalog, check_als_samples_and_plugins, norm_plugin_key  # noqa: E402
from studio_vault.core.rename_sync import _plan_als_state, has_folder_title_mismatch, rename_project_folders_on_disk  # noqa: E402
from studio_vault.core.skill_bridge import SkillBridge  # noqa: E402
from studio_vault.storage import ProjectJsonSync, StudioStorage  # noqa: E402


def _fourcc(code: str) -> str:
    return str(struct.unpack(">I", code.encode("latin1"))[0])


def _write_test_als(als_path: Path, *, sample_file: Path | None = None) -> None:
    root = ET.Element("Ableton")
    tracks = ET.SubElement(ET.SubElement(root, "LiveSet"), "Tracks")
    at = ET.SubElement(tracks, "AudioTrack")
    devs = ET.SubElement(ET.SubElement(ET.SubElement(at, "DeviceChain"), "DeviceChain"), "Devices")

    # Nested Rack with two plugins so singular dev.find() regression is caught
    rack = ET.SubElement(devs, "AudioEffectGroupDevice")
    r_devs = ET.SubElement(ET.SubElement(ET.SubElement(ET.SubElement(rack, "Branches"), "AudioEffectBranch"), "DeviceChain"), "AudioToAudioDeviceChain")
    inner = ET.SubElement(r_devs, "Devices")

    p1 = ET.SubElement(ET.SubElement(inner, "AuPluginDevice"), "PluginDesc")
    au = ET.SubElement(p1, "AuPluginInfo")
    ET.SubElement(au, "Name", attrib={"Value": "Little AlterBoy"})
    ET.SubElement(au, "Manufacturer", attrib={"Value": "Soundtoys"})
    ET.SubElement(au, "ComponentType", attrib={"Value": _fourcc("aumf")})
    ET.SubElement(au, "ComponentSubType", attrib={"Value": _fourcc("LAB ")})
    ET.SubElement(au, "ComponentManufacturer", attrib={"Value": _fourcc("SToy")})

    p2 = ET.SubElement(ET.SubElement(inner, "PluginDevice"), "PluginDesc")
    v3 = ET.SubElement(p2, "Vst3PluginInfo")
    ET.SubElement(v3, "Name", attrib={"Value": "Pro-DS"})
    uid = ET.SubElement(v3, "Uid")
    for idx, val in enumerate((1508058320, -1897393695, -1202224895, -1142580456)):
        ET.SubElement(uid, f"Fields.{idx}", attrib={"Value": str(val)})

    if sample_file is not None:
        fref = ET.SubElement(ET.SubElement(at, "SampleRef"), "FileRef")
        ET.SubElement(fref, "Name", attrib={"Value": sample_file.name})
        ET.SubElement(fref, "RelativePath", attrib={"Value": f"Samples/{sample_file.name}"})
        ET.SubElement(fref, "Path", attrib={"Value": str(sample_file)})

    with gzip.open(als_path, "wb") as handle:
        handle.write(ET.tostring(root, encoding="utf-8"))


def _seed_plugin_env(root: Path) -> tuple[dict[str, list[str]], Path]:
    au_c = root / "AU" / "LittleAlterBoy.component" / "Contents"
    au_c.mkdir(parents=True)
    with open(au_c / "Info.plist", "wb") as handle:
        plistlib.dump({"AudioComponents": [{"type": "aumf", "subtype": "LAB ", "manufacturer": "SToy", "description": "Little AlterBoy"}]}, handle)
    vst3_res = root / "VST3" / "Soundtoys" / "FabFilterBundle.vst3" / "Contents" / "Resources"
    vst3_res.mkdir(parents=True)
    (vst3_res / "moduleinfo.json").write_text(
        '{"Classes": [{"CID": "{59E324D0-8EE8-11E1-B857-8101BBE59B18}", "Category": "Audio Module Class", "Name": "Pro-DS",}]}',
        encoding="utf-8",
    )
    db_dir = root / "LiveDb"
    db_dir.mkdir(parents=True)
    conn = sqlite3.connect(db_dir / "Live-plugins-1.db")
    conn.execute("CREATE TABLE plugin_modules (module_id INTEGER PRIMARY KEY, path TEXT)")
    conn.execute("CREATE TABLE plugins (plugin_id INTEGER PRIMARY KEY, module_id INTEGER, dev_identifier TEXT, name TEXT, vendor TEXT)")
    conn.execute("INSERT INTO plugin_modules VALUES (1, '')")
    conn.execute("INSERT INTO plugins VALUES (1, 1, 'device:vst3:audiofx:59e324d0-8ee8-11e1-b857-8101bbe59b18', 'Pro-DS', 'FabFilter')")
    conn.commit()
    conn.close()
    return {"AU": [str(root / "AU")], "VST3": [str(root / "VST3")], "VST": []}, db_dir


def test_plugin_registry_hermetic_and_rack_scan(tmp_path: Path) -> None:
    proj = tmp_path / "Clay" / "Clay Project"
    (proj / "Samples").mkdir(parents=True)
    sample = proj / "Samples" / "Hat.wav"
    sample.write_bytes(b"RIFF")
    als = proj / "Clay.als"
    _write_test_als(als, sample_file=sample)

    dirs, db_dir = _seed_plugin_env(tmp_path / "PlugEnv")
    assert norm_plugin_key("Little AlterBoy") == "littlealterboy"

    rep = check_als_samples_and_plugins(als, proj, plugin_dirs=dirs, ableton_db_dir=db_dir)
    assert rep["schema_version"] == 2
    assert rep["status"] == "healthy"
    assert rep["plugins"]["total"] == 2
    assert rep["plugins"]["installed"] == 2
    assert rep["plugins"]["missing"] == 0

    empty_rep = check_als_samples_and_plugins(als, proj, plugin_dirs={"AU": [], "VST3": [], "VST": []}, ableton_db_dir="")
    assert empty_rep["status"] == "critical"
    assert empty_rep["plugins"]["missing"] == 2


def test_doctor_service_self_heals_stale_v1_critical_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage = StudioStorage(tmp_path / "doc.db")
    storage.save_settings(AppSettings(ableton_skill_dir=str(tmp_path / "no_skill")))
    bridge = SkillBridge(storage.get_settings)
    doc = DoctorService(storage, bridge)
    try:
        proj = tmp_path / "Lib" / "Clay" / "Clay Project"
        proj.mkdir(parents=True)
        als = proj / "Clay.als"
        _write_test_als(als)
        (proj / "project.json").write_text(json.dumps({"title": "Clay", "als_file": "Clay.als", "versions": {}}), encoding="utf-8")
        pid = ProjectJsonSync.ingest_project_json(storage, str(proj.parent), str(proj), None, force=True)

        dirs, db_dir = _seed_plugin_env(tmp_path / "HealPlugEnv")
        monkeypatch.setattr(
            "studio_vault.core.doctor_service.check_als_samples_and_plugins",
            functools.partial(check_als_samples_and_plugins, plugin_dirs=dirs, ableton_db_dir=db_dir),
        )

        stale = {"status": "critical", "samples": {"total": 0, "local_collected": 0, "external_uncollected": 0, "missing": 0, "missing_list": [], "external_list": []}, "plugins": {"total": 1, "installed": 0, "missing": 1, "missing_list": [{"name": "Little AlterBoy", "format": "AU"}]}}
        storage.update_project_health(pid, "critical", stale)

        refreshed = doc.get_cached_health(pid)
        assert refreshed["status"] == "healthy"
        assert refreshed["schema_version"] == 2
        assert refreshed["plugins"]["installed"] == 2
        persisted = storage.get_project_row(pid)
        assert persisted is not None and persisted["health"]["schema_version"] == 2
        assert persisted["health_status"] == "healthy"

        # Malformed/truncated .als raises ValueError in check_project and falls back safely in get_cached_health
        als.write_bytes(b"\x1f\x8b\x08\x00truncated-gzip")
        with pytest.raises(ValueError):
            doc.check_project(pid)
        storage.update_project_health(pid, "critical", stale)
        fallback = doc.get_cached_health(pid)
        assert fallback["status"] == "critical"
    finally:
        storage.close()


def test_plugin_registry_malformed_metadata_and_hermetic_empty_isolation(tmp_path: Path) -> None:
    bad_au = tmp_path / "Plug" / "AU" / "Broken.component" / "Contents"
    bad_au.mkdir(parents=True)
    (bad_au / "Info.plist").write_text("<<<not-a-plist>>>", encoding="utf-8")
    scalar_au = tmp_path / "Plug" / "AU" / "Scalar.component" / "Contents"
    scalar_au.mkdir(parents=True)
    with open(scalar_au / "Info.plist", "wb") as handle:
        plistlib.dump({"AudioComponents": "unexpected-scalar"}, handle)

    bad_vst3 = tmp_path / "Plug" / "VST3" / "Scalar.vst3" / "Contents" / "Resources"
    bad_vst3.mkdir(parents=True)
    (bad_vst3 / "moduleinfo.json").write_text('{"Classes": "unexpected-scalar"}', encoding="utf-8")

    bad_db = tmp_path / "Plug" / "Db"
    bad_db.mkdir(parents=True)
    (bad_db / "Live-plugins-2.db").write_bytes(b"NOT_SQLITE")
    con = sqlite3.connect(bad_db / "Live-plugins-3.db")
    con.execute("CREATE TABLE unrelated (id INT)")
    con.commit()
    con.close()

    cat = build_plugin_catalog(
        plugin_dirs={"AU": [str(tmp_path / "Plug" / "AU")], "VST3": [str(tmp_path / "Plug" / "VST3")], "VST": []},
        ableton_db_dir=bad_db,
        use_cache=False,
    )
    assert "broken" in cat["names_by_kind"]["AU"]
    assert "scalar" in cat["names_by_kind"]["VST3"]

    iso = build_plugin_catalog(plugin_dirs={}, ableton_db_dir=None, use_cache=False)
    assert not iso["all_names"] and not iso["au_triples"] and not iso["vst3_uids"]


def test_folder_mismatch_header_guard_prefer_als_and_ghost_pruning(tmp_path: Path) -> None:
    lib = tmp_path / "Lib"
    storage = StudioStorage(tmp_path / "v072.db")
    storage.save_settings(AppSettings(ableton_skill_dir=str(tmp_path / "no_skill"), watched_library_dirs=[str(lib)], watcher_enabled=False, spotlight_discovery_enabled=False))
    backend = AppBackend(storage, auto_start_background=False)
    try:
        assert has_folder_title_mismatch({"title": "Clay Rides", "song_folder": str(lib / "TikTok"), "project_dir": str(lib / "TikTok" / "TikTok Project")}) is True
        assert has_folder_title_mismatch({"title": "Clay Rides", "song_folder": str(lib / "Clay Rides"), "project_dir": str(lib / "Clay Rides" / "Clay Rides Project")}) is False

        song = lib / "TikTok"
        proj = song / "TikTok Project"
        proj.mkdir(parents=True)
        old_als, new_als = proj / "TikTok.als", proj / "Clay Rides.als"
        _write_test_als(old_als)
        _write_test_als(new_als)
        os.utime(old_als, (1_760_000_000, 1_760_000_000))
        os.utime(new_als, (1_760_005_000, 1_760_005_000))

        # Older prefer_als must never beat newer title-matching Clay Rides.als
        plan = _plan_als_state(proj, {"title": "Clay Rides", "als_file": "Clay Rides.als"}, prefer_als="TikTok.als")
        assert plan["primary"]["filename"] == "Clay Rides.als"

        (proj / "project.json").write_text(json.dumps({"title": "Clay Rides", "als_file": "TikTok.als", "versions": {}}), encoding="utf-8")
        old_pid = ProjectJsonSync.ingest_project_json(storage, str(song), str(proj), None, force=True)
        detail = backend.dispatch_rpc("get_project_detail", {"project_id": old_pid})
        assert detail["folder_rename_available"] is True
        assert detail["folder_mismatch"] is True

        # Seed a transient intermediate ghost row (same song_folder, moved project_dir that no longer exists)
        mid_dir = song / "Clay Rides Project"
        mid_dir.mkdir(parents=True)
        (mid_dir / "project.json").write_text(json.dumps({"title": "Clay Rides", "als_file": "Clay Rides.als"}), encoding="utf-8")
        ghost_pid = ProjectJsonSync.ingest_project_json(storage, str(song), str(mid_dir), None, force=True)
        backend.dispatch_rpc("note_save", {"project_id": ghost_pid, "content": "Preserve ghost note"})
        for p in mid_dir.iterdir():
            p.unlink()
        mid_dir.rmdir()

        res = backend.dispatch_rpc("rename_project_folder", {"project_id": old_pid})
        new_pid = res["project_id"]
        assert res["detail"]["folder_mismatch"] is False
        assert res["detail"]["als_file"] == "Clay Rides.als"
        assert storage.get_project_row(old_pid) is None
        assert storage.get_project_row(ghost_pid) is None
        assert any(n.content == "Preserve ghost note" for n in storage.list_notes(new_pid))

        # Shared EP folder: once multiple projects live inside Summer EP, folder_mismatch must remain False
        ep_song = lib / "Summer EP"
        ep_pids: list[str] = []
        for t in ("Track A", "Track B"):
            pd = ep_song / f"{t} Project"
            pd.mkdir(parents=True)
            _write_test_als(pd / f"{t}.als")
            (pd / "project.json").write_text(json.dumps({"title": t, "als_file": f"{t}.als"}), encoding="utf-8")
            ep_pids.append(ProjectJsonSync.ingest_project_json(storage, str(ep_song), str(pd), None, force=True))
        ep_det = backend.dispatch_rpc("get_project_detail", {"project_id": ep_pids[0]})
        assert ep_det["folder_rename_available"] is False
        assert ep_det["folder_mismatch"] is False
    finally:
        backend.shutdown()
        storage.close()
