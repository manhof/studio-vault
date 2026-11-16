"""Integration tests for v0.4.0 signed-only release dates, cleanup, and multi-mix .als pinning."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from studio_vault.backend import AppBackend  # noqa: E402
from studio_vault.config.settings import AppSettings  # noqa: E402
from studio_vault.storage import ProjectJsonSync, StudioStorage  # noqa: E402


def _make_env(tmp_path: Path) -> tuple[StudioStorage, AppBackend]:
    storage = StudioStorage(tmp_path / "studio_vault_v04.db")
    storage.save_settings(
        AppSettings(primary_artist="Producer Alpha", ableton_skill_dir=str(tmp_path / "isolated_skill"))
    )
    return storage, AppBackend(storage, auto_start_background=False)


def _seed_project(
    storage: StudioStorage, base: Path, song_name: str, meta: dict[str, Any], als_names: tuple[str, ...] = ("Session.als",)
) -> tuple[str, Path]:
    song_dir = base / song_name
    proj_dir = song_dir / f"{song_name} Project"
    proj_dir.mkdir(parents=True, exist_ok=True)
    for idx, als_name in enumerate(als_names):
        als_path = proj_dir / als_name
        als_path.write_bytes(f"ALS_PAYLOAD_{idx}".encode("ascii"))
        mtime = 1_760_000_000 - idx * 10
        os.utime(als_path, (mtime, mtime))

    payload: dict[str, Any] = {
        "schema_version": "2.0.0",
        "title": meta.get("title", song_name),
        "artist": meta.get("artist", "Producer Alpha"),
        "remixer": meta.get("remixer"),
        "project_type": meta.get("project_type", "original"),
        "status": meta.get("status", "wip"),
        "bpm": meta.get("bpm", 126),
        "scale": meta.get("scale", "A Minor"),
        "bounce_date": meta.get("bounce_date"),
        "als_file": meta.get("als_file", als_names[0] if als_names else None),
        "pinned_files": list(meta.get("pinned_files", [])),
        "versions": meta.get("versions", {}),
        "release": dict(meta.get("release", {})),
        "history": [],
    }
    if "unpinned_files" in meta:
        payload["unpinned_files"] = list(meta["unpinned_files"])
    (proj_dir / "project.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    pid = ProjectJsonSync.ingest_project_json(storage, str(song_dir), str(proj_dir), None, force=True)
    return pid, proj_dir


def _disk_json(proj_dir: Path) -> dict[str, Any]:
    return json.loads((proj_dir / "project.json").read_text(encoding="utf-8"))


def test_signed_only_release_date_enforcement_and_status_demotion(tmp_path: Path) -> None:
    storage, backend = _make_env(tmp_path)
    lib = tmp_path / "Library"
    try:
        wip_id, wip_dir = _seed_project(
            storage, lib, "Midnight Sketch", {"status": "wip", "release": {"label": "Club Label", "release_date": "2024-06-01"}}
        )
        ready_id, _ = _seed_project(
            storage, lib, "Promo Heater", {"status": "ready to send", "release": {"release_date": "2025-02-14"}}
        )
        signed_unrel_id, signed_unrel_dir = _seed_project(storage, lib, "Contract Groove", {"status": "signed/unreleased"})
        signed_rel_id, signed_rel_dir = _seed_project(storage, lib, "Label Anthem", {"status": "signed/released"})

        cards = {c.project_id: c for c in backend.dispatch_rpc("list_projects")}
        assert cards[wip_id].release_date is None
        assert cards[ready_id].release_date is None

        wip_detail = backend.dispatch_rpc("get_project_detail", {"project_id": wip_id})
        assert wip_detail["release"]["release_date"] is None
        assert wip_detail["card"].release_date is None

        backend.dispatch_rpc(
            "update_project_metadata",
            {"project_id": wip_id, "fields": {"release": {"label": "Club Label", "release_date": "2026-12-18"}}},
        )
        assert _disk_json(wip_dir)["release"]["release_date"] is None

        for pid, pdir, target_date in (
            (signed_unrel_id, signed_unrel_dir, "2026-12-18"),
            (signed_rel_id, signed_rel_dir, "2026-05-01"),
        ):
            det = backend.dispatch_rpc(
                "update_project_metadata", {"project_id": pid, "fields": {"release": {"release_date": target_date}}}
            )
            assert det["release"]["release_date"] == target_date
            assert det["card"].release_date == target_date
            assert _disk_json(pdir)["release"]["release_date"] == target_date

        demoted = backend.dispatch_rpc("update_project_status", {"project_id": signed_rel_id, "status": "ready to send"})
        assert demoted.status == "ready to send" and demoted.release_date is None
        assert _disk_json(signed_rel_dir)["release"]["release_date"] is None
        row_after = storage.get_project_row(signed_rel_id)
        assert row_after is not None and row_after["release"]["release_date"] is None
    finally:
        backend.shutdown()
        storage.close()


def test_clear_and_undo_dates_plus_online_lookup_guardrail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage, backend = _make_env(tmp_path)
    lib = tmp_path / "LookupLib"
    try:
        signed_id, signed_dir = _seed_project(
            storage,
            lib,
            "Signed Horizon",
            {"status": "signed/released", "bounce_date": "2026-04-10", "release": {"release_date": "2026-09-15"}},
        )
        wip_id, wip_dir = _seed_project(storage, lib, "Unsigned Draft", {"status": "wip", "project_type": "original"})
        bootleg_id, bootleg_dir = _seed_project(
            storage, lib, "Classic Rework", {"status": "signed/released", "project_type": "bootleg", "artist": "Studio Artist"}
        )
        edit_id, edit_dir = _seed_project(
            storage, lib, "Club Edit Tool", {"status": "signed/released", "project_type": "edit", "artist": "Studio Artist"}
        )
        lookup_orig_id, lookup_orig_dir = _seed_project(
            storage, lib, "Catalog Original", {"status": "signed/released", "project_type": "original"}
        )

        clr = backend.dispatch_rpc("clear_release_date", {"project_id": signed_id, "field": "release_date"})
        assert clr["previous_release_date"] == "2026-09-15" and clr["card"].release_date is None
        assert _disk_json(signed_dir)["release"]["release_date"] is None

        restored = backend.dispatch_rpc(
            "clear_release_date", {"project_id": signed_id, "field": "release_date", "restore_value": "2026-09-15"}
        )
        assert restored["card"].release_date == "2026-09-15"
        assert _disk_json(signed_dir)["release"]["release_date"] == "2026-09-15"

        refused = backend.dispatch_rpc(
            "clear_release_date", {"project_id": wip_id, "field": "release_date", "restore_value": "2026-09-15"}
        )
        assert refused["card"].release_date is None and _disk_json(wip_dir)["release"]["release_date"] is None

        clr_bounce = backend.dispatch_rpc("clear_release_date", {"project_id": signed_id, "field": "bounce_date"})
        assert clr_bounce["previous_bounce_date"] == "2026-04-10" and clr_bounce["card"].bounce_date is None
        assert _disk_json(signed_dir)["bounce_date"] is None

        fake_tl = SimpleNamespace(
            lookup_track_info=lambda q_title, q_artist: {
                "found": True,
                "title": q_title,
                "artist": q_artist,
                "album": "Anthology EP",
                "label": "Catalog Imprint",
                "release_date": "2003-04-29",
                "sources": ["itunes", "musicbrainz"],
                "links": {"spotify": "https://open.spotify.com/track/mock123"},
            }
        )
        monkeypatch.setattr(backend.skill_bridge, "get_lib", lambda name: fake_tl if name == "track_lookup" else None)

        for blocked_id, blocked_dir in ((wip_id, wip_dir), (bootleg_id, bootleg_dir), (edit_id, edit_dir)):
            res = backend.dispatch_rpc("online_lookup", {"project_id": blocked_id, "apply_result": True})
            assert res["applied"] is True and res["release_date"] is None
            assert res["catalog_release_date"] == "2003-04-29" and res["release_date_skipped_reason"]
            disk_rel = _disk_json(blocked_dir)["release"]
            assert disk_rel.get("release_date") is None
            assert disk_rel["album"] == "Anthology EP"
            assert disk_rel["links"]["spotify"] == "https://open.spotify.com/track/mock123"

        allowed_res = backend.dispatch_rpc("online_lookup", {"project_id": lookup_orig_id, "apply_result": True})
        assert allowed_res["applied"] is True and allowed_res["release_date"] == "2003-04-29"
        assert "release_date_skipped_reason" not in allowed_res
        assert _disk_json(lookup_orig_dir)["release"]["release_date"] == "2003-04-29"
    finally:
        backend.shutdown()
        storage.close()


def test_batch_release_date_audit_and_cleanup(tmp_path: Path) -> None:
    storage, backend = _make_env(tmp_path)
    lib = tmp_path / "BatchAuditLib"
    try:
        unsigned_id, unsigned_dir = _seed_project(
            storage, lib, "Stale Unsigned", {"status": "wip", "release": {"release_date": "2022-03-14"}}
        )
        bootleg_id, bootleg_dir = _seed_project(
            storage, lib, "Catalog Bootleg", {"status": "signed/released", "project_type": "bootleg", "release": {"release_date": "1999-11-02"}}
        )
        legit_id, legit_dir = _seed_project(
            storage, lib, "Signed Original", {"status": "signed/released", "project_type": "original", "release": {"release_date": "2026-07-24"}}
        )

        dry_both = backend.dispatch_rpc("clean_release_dates", {"dry_run": True, "clear_bootleg_dates": True})
        assert dry_both["updated_count"] == 2
        assert {c["project_id"]: c["reason"] for c in dry_both["sample_changes"]} == {
            unsigned_id: "unsigned_status",
            bootleg_id: "bootleg_catalog_date",
        }
        assert _disk_json(unsigned_dir)["release"]["release_date"] == "2022-03-14"
        assert _disk_json(bootleg_dir)["release"]["release_date"] == "1999-11-02"

        dry_unsigned = backend.dispatch_rpc("clean_release_dates", {"dry_run": True, "clear_bootleg_dates": False})
        assert dry_unsigned["updated_count"] == 1
        assert dry_unsigned["sample_changes"][0]["project_id"] == unsigned_id

        applied = backend.dispatch_rpc("clean_release_dates", {"dry_run": False, "clear_bootleg_dates": True})
        assert applied["updated_count"] == 2
        assert _disk_json(unsigned_dir)["release"]["release_date"] is None
        assert _disk_json(bootleg_dir)["release"]["release_date"] is None
        assert _disk_json(legit_dir)["release"]["release_date"] == "2026-07-24"
        cards = {c.project_id: c for c in backend.dispatch_rpc("list_projects")}
        assert cards[legit_id].release_date == "2026-07-24"
    finally:
        backend.shutdown()
        storage.close()


def test_full_folder_als_discovery_and_nondestructive_mix_pinning(tmp_path: Path) -> None:
    storage, backend = _make_env(tmp_path)
    launched_paths: list[str] = []
    backend._native_callbacks["open_in_ableton"] = lambda als_p, _app=None: launched_paths.append(str(als_p)) or True
    try:
        als_files = ("Song.als", "Song - Extended Mix.als", "Song - Radio Edit.als", "Song - Instrumental.als")
        pid, proj_dir = _seed_project(
            storage,
            tmp_path / "MixesLib",
            "Song",
            {"als_file": "Song.als", "unpinned_files": ["Song - Radio Edit.als"]},
            als_names=als_files,
        )
        (proj_dir / "Song.bak.als").write_bytes(b"BACKUP_ALS")
        (proj_dir / "Song [2026].als.bak").write_bytes(b"BACKUP_EXT")
        (proj_dir / ".hidden.als").write_bytes(b"HIDDEN_ALS")

        detail0 = backend.dispatch_rpc("get_project_detail", {"project_id": pid})
        vers = {v.filename: v for v in detail0["versions"]}
        assert set(vers) == set(als_files)
        assert vers["Song.als"].mix_type == "Main / Original Mix" and vers["Song.als"].is_active is True
        assert vers["Song - Extended Mix.als"].mix_type == "Extended Mix"
        assert vers["Song - Radio Edit.als"].mix_type == "Radio Edit"
        assert vers["Song - Instrumental.als"].mix_type == "Instrumental Mix"
        assert detail0["card"].pinned_mixes == ()

        backend.dispatch_rpc("git_pin_als", {"project_id": pid, "filename": "Song - Extended Mix.als", "pinned": True})
        pin_radio = backend.dispatch_rpc(
            "git_pin_als", {"project_id": pid, "filename": "Song - Radio Edit.als", "pinned": True, "mix_type": "VIP Radio Edit"}
        )
        assert pin_radio["mix_type"] == "VIP Radio Edit"

        cards = backend.dispatch_rpc("list_projects")
        assert len(cards) == 1
        assert [(m.filename, m.is_active) for m in cards[0].pinned_mixes] == [
            ("Song.als", True),
            ("Song - Extended Mix.als", False),
            ("Song - Radio Edit.als", False),
        ]
        assert cards[0].pinned_mixes[2].mix_type == "VIP Radio Edit"

        unpinned = backend.dispatch_rpc("git_pin_als", {"project_id": pid, "filename": "Song - Radio Edit.als", "pinned": False})
        assert "Song - Radio Edit.als" not in unpinned["pinned_files"]
        assert "Song - Radio Edit.als" not in _disk_json(proj_dir)["pinned_files"]

        detail_after = backend.dispatch_rpc("get_project_detail", {"project_id": pid})
        after_map = {v.filename: v for v in detail_after["versions"]}
        assert "Song - Radio Edit.als" in after_map and after_map["Song - Radio Edit.als"].is_pinned is False
        assert [m.filename for m in detail_after["card"].pinned_mixes] == ["Song.als", "Song - Extended Mix.als"]

        launch_res = backend.dispatch_rpc("open_project_als", {"project_id": pid, "filename": "Song - Extended Mix.als"})
        assert launch_res["ok"] is True and launch_res["als_file"] == "Song - Extended Mix.als"
        assert launched_paths == [str(proj_dir / "Song - Extended Mix.als")]

        from studio_vault.core.release_and_mixes import classify_als_mix_type
        assert classify_als_mix_type("Double Vision.als") == "Main / Original Mix"
        assert classify_als_mix_type("First Instance.als") == "Main / Original Mix"
    finally:
        backend.shutdown()
        storage.close()
