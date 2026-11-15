"""Unit & integration tests for v0.3.0 credit normalization, multi-select filters, and direct .als launch."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from studio_vault.backend import AppBackend  # noqa: E402
from studio_vault.config.settings import AppSettings  # noqa: E402
from studio_vault.core.credit_normalizer import (  # noqa: E402
    build_sibling_credit_map,
    infer_primary_artist_from_rows,
    normalize_musical_key,
    normalize_project_credits,
    resolve_project_als_path,
)
from studio_vault.storage import ProjectJsonSync, StudioStorage  # noqa: E402


def _seed_project(
    storage: StudioStorage,
    base: Path,
    song_name: str,
    proj_name: str,
    meta: dict[str, Any],
    als_names: tuple[str, ...] = (),
) -> str:
    song_dir = base / song_name
    proj_dir = song_dir / proj_name
    proj_dir.mkdir(parents=True, exist_ok=True)
    for idx, als_name in enumerate(als_names):
        als_file = proj_dir / als_name
        als_file.write_bytes(b"ALS_DATA_" + str(idx).encode("ascii"))
    payload = {
        "schema_version": "2.0.0",
        "title": meta.get("title", song_name),
        "artist": meta.get("artist"),
        "remixer": meta.get("remixer"),
        "project_type": meta.get("project_type", "original"),
        "status": meta.get("status", "wip"),
        "bpm": meta.get("bpm"),
        "scale": meta.get("scale"),
        "camelot": meta.get("camelot"),
        "featured_artists": meta.get("featured_artists", []),
        "additional_collaborators": meta.get("additional_collaborators", []),
        "als_file": meta.get("als_file"),
        "versions": meta.get("versions", []),
        "history": [],
    }
    (proj_dir / "project.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return ProjectJsonSync.ingest_project_json(storage, str(song_dir), str(proj_dir), None, force=True)


def test_musical_key_shorthand_and_bpm_sketch_folder_repair() -> None:
    assert normalize_musical_key("Fm") == "F Minor"
    assert normalize_musical_key("Abminor") == "Ab Minor"
    assert normalize_musical_key("Dminor Blues") == "D Minor"
    assert normalize_musical_key("G#m") == "G# Minor"
    assert normalize_musical_key("C#maj") == "C# Major"

    sketch = normalize_project_credits(
        {
            "title": "Fm - Disco Deep Tech",
            "artist": "124",
            "remixer": None,
            "project_type": "original",
            "bpm": None,
            "scale": None,
            "camelot": None,
            "featured_artists": [],
            "collaborators": [],
        },
        primary_artist="Studio Producer",
    )
    assert sketch.title == "Disco Deep Tech"
    assert sketch.artist == "Studio Producer"
    assert sketch.bpm == 124.0
    assert sketch.scale == "F Minor"
    assert sketch.camelot == "4A"
    assert sketch.user_role == "artist"
    assert sketch.collaborator_pool == ()
    assert sketch.changed is True

    key_in_artist = normalize_project_credits(
        {
            "title": "Soulful Piano",
            "artist": "126 G#m",
            "project_type": "original",
        },
        primary_artist="Studio Producer",
    )
    assert key_in_artist.artist == "Studio Producer"
    assert key_in_artist.bpm == 126.0
    assert key_in_artist.scale == "G# Minor"
    assert key_in_artist.camelot == "1A"


def test_compound_credits_inverted_collabs_bootleg_exclusion_and_band_preservation() -> None:
    # 1. Compound original with primary artist splits co-producers into collaborators
    compound_orig = normalize_project_credits(
        {
            "title": "Night Groove",
            "artist": "Studio Producer, Partner One & Partner Two",
            "project_type": "original",
        },
        primary_artist="Studio Producer",
    )
    assert compound_orig.artist == "Studio Producer, Partner One & Partner Two"
    assert compound_orig.collaborators == ("Partner One", "Partner Two")
    assert compound_orig.collaborator_pool == ("Partner One", "Partner Two")
    assert compound_orig.user_role == "co_artist"

    # 2. Inverted original where co-producer is in artist and primary is in featured_artists
    inverted = normalize_project_credits(
        {
            "title": "Butter Groove",
            "artist": "CoProducer Alpha",
            "featured_artists": ["Studio Producer", "Vocalist Jane"],
            "project_type": "original",
        },
        primary_artist="Studio Producer",
    )
    assert inverted.artist == "CoProducer Alpha & Studio Producer"
    assert inverted.featured_artists == ("Vocalist Jane",)
    assert inverted.collaborators == ("CoProducer Alpha",)
    assert inverted.collaborator_pool == ("CoProducer Alpha", "Vocalist Jane")
    assert inverted.user_role == "collaborator"

    # 3. Remix of a band containing '&' does NOT split the band name and excludes original vocalists
    band_remix = normalize_project_credits(
        {
            "title": "Wake Up Everybody",
            "artist": "Harold Melvin & the Blue Notes",
            "featured_artists": ["Original Singer"],
            "remixer": "Studio Producer & CoRemixer Beta",
            "project_type": "remix",
        },
        primary_artist="Studio Producer",
    )
    assert band_remix.artist == "Harold Melvin & the Blue Notes"
    assert band_remix.remixer == "Studio Producer & CoRemixer Beta"
    assert band_remix.collaborators == ("CoRemixer Beta",)
    assert band_remix.collaborator_pool == ("CoRemixer Beta",)
    assert "Original Singer" not in band_remix.collaborator_pool
    assert band_remix.user_role == "remixer"

    # 4. Bootleg where primary alias + co-remixers were placed in artist instead of remixer
    bootleg = normalize_project_credits(
        {"title": "Drunk In Love", "artist": "Prod Alias, Duo A + Duo B", "remixer": None, "project_type": "bootleg", "song_folder": "~/Music/Projects/Drunk In Love"},
        primary_artist="Studio Producer", aliases=("Prod Alias",),
    )
    assert bootleg.artist is None and bootleg.remixer == "Studio Producer, Duo A & Duo B"
    assert bootleg.collaborators == ("Duo A", "Duo B") and bootleg.collaborator_pool == ("Duo A", "Duo B")
    assert bootleg.user_role == "remixer"


def test_runtime_primary_artist_inference_sibling_inheritance_and_multiselect_filters(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "vault.db"
    storage = StudioStorage(db_path)
    storage.save_settings(AppSettings(primary_artist=""))

    lib = tmp_path / "Library"
    # Two remixes + one original establish 'Studio Producer' as dominant primary artist
    _seed_project(
        storage,
        lib,
        "Classic A",
        "Classic A Project",
        {"title": "Classic A", "artist": "Band One", "remixer": "Studio Producer", "project_type": "remix", "status": "wip"},
    )
    _seed_project(
        storage,
        lib,
        "Classic B",
        "Classic B Project",
        {
            "title": "Classic B",
            "artist": "Band Two",
            "remixer": "Studio Producer & CoRemixer Beta",
            "project_type": "bootleg",
            "status": "feedback required",
        },
    )
    # Multi-subproject song folder where one subproject has collaborator credit and sibling has null
    _seed_project(
        storage,
        lib,
        "Shared Song",
        "Shared Song - Pre-Master Project",
        {
            "title": "Shared Song",
            "artist": "Studio Producer & Partner One",
            "featured_artists": ["Vocalist Jane"],
            "project_type": "original",
            "status": "ready to send",
        },
    )
    sib_id = _seed_project(
        storage,
        lib,
        "Shared Song",
        "Shared Song Project",
        {"title": "Shared Song", "artist": None, "project_type": "original", "status": "wip"},
    )
    # Solo uncredited original
    solo_id = _seed_project(
        storage,
        lib,
        "Solo Heater",
        "Solo Heater Project",
        {"title": "Solo Heater", "artist": None, "project_type": "original", "status": "archived"},
    )

    raw_rows = storage.list_raw_project_rows()
    assert infer_primary_artist_from_rows(raw_rows) == "Studio Producer"
    sib_map = build_sibling_credit_map(raw_rows)
    assert str(lib / "Shared Song") in sib_map

    backend = AppBackend(storage, auto_start_background=False)
    try:
        boot = backend.dispatch_rpc("bootstrap_state")
        assert boot["settings"]["primary_artist"] == "Studio Producer"

        cards_by_id = {c.project_id: c for c in backend.api_list_projects()}
        assert cards_by_id[solo_id].artist == "Studio Producer"
        assert cards_by_id[solo_id].collaborator_pool == ()
        assert cards_by_id[sib_id].artist == "Studio Producer & Partner One"
        assert cards_by_id[sib_id].collaborator_pool == ("Partner One", "Vocalist Jane")

        # Multi-status + multi-type filter
        multi_st = backend.api_list_projects(
            statuses=["wip", "feedback required"],
            project_types=["remix", "bootleg"],
        )
        assert {c.title for c in multi_st} == {"Classic A", "Classic B"}

        # Collaborator ANY vs ALL vs __solo__
        any_collab = backend.api_list_projects(
            collaborators=["CoRemixer Beta", "Vocalist Jane"],
            collab_mode="any",
        )
        assert {c.title for c in any_collab} == {"Classic B", "Shared Song"}

        all_collab = backend.api_list_projects(
            collaborators=["Partner One", "Vocalist Jane"],
            collab_mode="all",
        )
        assert len(all_collab) == 2
        assert all(c.title == "Shared Song" for c in all_collab)

        solo_only = backend.api_list_projects(collaborators=["__solo__"])
        assert {c.title for c in solo_only} == {"Classic A", "Solo Heater"}
    finally:
        backend.shutdown()
        storage.close()


def test_open_project_als_fallbacks_and_repair_library_credits_rpc(tmp_path: Path) -> None:
    storage = StudioStorage(tmp_path / "vault_als.db")
    storage.save_settings(AppSettings(primary_artist="Studio Producer"))
    lib = tmp_path / "Sessions"

    # Project 1: active als_file missing on disk, falls back to newest .als in project_dir
    p1 = _seed_project(
        storage,
        lib,
        "124 - Fm - Club Tool",
        "124 - Fm - Club Tool Project",
        {
            "title": "Fm - Club Tool",
            "artist": "124",
            "project_type": "original",
            "als_file": "Missing_Old.als",
        },
        als_names=("Club Tool v1.als", "Club Tool v2.als"),
    )
    # Ensure v2 has strictly newer mtime
    v2_path = lib / "124 - Fm - Club Tool" / "124 - Fm - Club Tool Project" / "Club Tool v2.als"
    v2_path.touch()

    # Project 2: zero .als files on disk -> raises FileNotFoundError
    p2 = _seed_project(
        storage,
        lib,
        "Empty Session",
        "Empty Session Project",
        {"title": "Empty Session", "artist": "Studio Producer"},
        als_names=(),
    )

    resolved = resolve_project_als_path(storage, p1)
    assert resolved == v2_path

    launched_calls: list[tuple[str, str | None]] = []
    backend = AppBackend(storage, auto_start_background=False)
    backend._native_callbacks["open_in_ableton"] = lambda als_p, app_p=None: (
        launched_calls.append((als_p, app_p)) or True
    )
    try:
        res = backend.dispatch_rpc("open_project_als", {"project_id": p1})
        assert res["ok"] is True and res["als_file"] == "Club Tool v2.als"
        assert len(launched_calls) == 1 and launched_calls[0][0] == str(v2_path)

        res_v1 = backend.dispatch_rpc("open_project_als", {"project_id": p1, "filename": "Club Tool v1.als"})
        assert res_v1["als_file"] == "Club Tool v1.als"

        backend._native_callbacks["open_in_ableton"] = lambda _als_p, _app_p=None: False
        with pytest.raises(RuntimeError):
            backend.dispatch_rpc("open_project_als", {"project_id": p1})

        with pytest.raises(FileNotFoundError):
            backend.dispatch_rpc("open_project_als", {"project_id": p2})

        preview = backend.dispatch_rpc("repair_library_credits", {"dry_run": True})
        assert preview["ok"] is True
        assert preview["updated_count"] == 1
        assert preview["sample_changes"][0]["title_after"] == "Club Tool"

        applied = backend.dispatch_rpc("repair_library_credits", {"dry_run": False})
        assert applied["updated_count"] == 1

        repaired_json = json.loads((v2_path.parent / "project.json").read_text(encoding="utf-8"))
        assert repaired_json["title"] == "Club Tool"
        assert repaired_json["artist"] == "Studio Producer"
        assert repaired_json["bpm"] == 124
        assert repaired_json["scale"] == "F Minor"
        assert repaired_json["camelot"] == "4A"

        after = backend.dispatch_rpc("repair_library_credits", {"dry_run": True})
        assert after["updated_count"] == 0
    finally:
        backend.shutdown()
        storage.close()
