"""Tests for Radio Show / DJ Mix metadata, DJ Mix - Planned status, and promo materials."""

from __future__ import annotations

import json
from pathlib import Path

from studio_vault.backend import AppBackend
from studio_vault.config.settings import load_static_defaults
from studio_vault.core.readonly_api import ReadOnlyVaultService
from studio_vault.storage import StudioStorage


def test_migration_v3_and_planned_status_defaults(tmp_path: Path) -> None:
    db_path = tmp_path / "v3.db"
    storage = StudioStorage(db_path)
    try:
        cols = {r[1] for r in storage._conn.execute("PRAGMA table_info(projects);").fetchall()}
        assert "mix_meta_json" in cols
        ver = storage._conn.execute("SELECT MAX(version) FROM schema_versions;").fetchone()[0]
        assert ver == 3
    finally:
        storage.close()

    defs = load_static_defaults()
    keys = [s["key"] for s in defs["status_lifecycle"]]
    assert "dj_mix_planned" in keys
    assert "dj_mix_planned" in defs["demo_excluded_statuses"]


def test_create_planned_mix_update_and_promo_materials(tmp_path: Path) -> None:
    db_path = tmp_path / "mix.db"
    lib_root = tmp_path / "Library"
    lib_root.mkdir()
    storage = StudioStorage(db_path)
    storage.save_settings({"watched_library_dirs": [str(lib_root)]})
    backend = AppBackend(storage, auto_start_background=False)
    try:
        detail = backend.api_create_planned_mix(
            title="House of Ed Vol. 110",
            project_type="dj_mix",
            due_date="2026-12-01",
            aired_date="2026-12-05",
            guest_mix="Guest DJ",
            tracklist="01. Track One\n02. Track Two",
            promo_materials_url="https://example.com/promo",
            stream_url="https://soundcloud.com/test/hoe-110",
        )
        pid = detail["project_id"]
        assert detail["status"] == "dj_mix_planned"
        assert detail["project_type"] == "dj_mix"
        assert detail["als_file"] is None
        assert detail["mix_meta"]["guest_mix"] == "Guest DJ"
        assert detail["mix_meta"]["due_date"] == "2026-12-01"
        assert detail["mix_meta"]["aired_date"] == "2026-12-05"
        assert detail["release"]["links"]["soundcloud"] == "https://soundcloud.com/test/hoe-110"

        flyer = tmp_path / "flyer.png"
        flyer.write_bytes(b"\x89PNG\r\n\x1a\nmock")
        attached = backend.api_attach_promo_material(pid, str(flyer), notes="IG flyer")
        mats = attached["mix_meta"]["promo_materials"]
        assert len(mats) == 1
        assert mats[0]["filename"] == "flyer.png"
        assert (lib_root / "House of Ed Vol. 110" / "Promo Materials" / "flyer.png").is_file()

        updated = backend.api_update_project_metadata(pid, {
            "mix_meta": {"guest_mix": "Updated Guest", "tracklist": "01. Updated Track"},
        })
        assert updated["mix_meta"]["guest_mix"] == "Updated Guest"
        assert len(updated["mix_meta"]["promo_materials"]) == 1

        ro = ReadOnlyVaultService(storage)
        ro_detail = ro.get_project_detail(pid)
        assert ro_detail["mix_meta"]["guest_mix"] == "Updated Guest"

        after = backend.api_delete_promo_material(pid, mats[0]["id"], delete_file=True)
        assert after["mix_meta"]["promo_materials"] == []
        assert not (lib_root / "House of Ed Vol. 110" / "Promo Materials" / "flyer.png").exists()

        on_disk = json.loads((lib_root / "House of Ed Vol. 110" / "project.json").read_text(encoding="utf-8"))
        assert on_disk["status"] == "dj_mix_planned"
    finally:
        backend.shutdown()
        storage.close()
