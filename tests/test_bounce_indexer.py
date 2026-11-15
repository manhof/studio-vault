"""Three-source bounce discovery, alias/exclusion rules, and APFS CoW master import tests."""

from __future__ import annotations

import json
import math
import struct
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from studio_vault.config.settings import AppSettings
from studio_vault.core.bounce_indexer import BounceIndexer, _probe_pcm_fast, normalize_track_key
from studio_vault.storage import ProjectJsonSync, StudioStorage


def _pack_ieee80_rate(rate: int) -> bytes:
    exp = int(math.floor(math.log2(rate)))
    mantissa = int(round(rate * (1 << (63 - exp))))
    return struct.pack(">hQ", 16383 + exp, mantissa)


def _write_aiff_pcm16(path: Path, sample_rate: int = 48000, frames: int = 4800, channels: int = 2) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    comm = struct.pack(">4sIhIh", b"COMM", 18, channels, frames, 16) + _pack_ieee80_rate(sample_rate)
    pcm = struct.pack(">" + ("h" * (frames * channels)), *([12000] * (frames * channels)))
    ssnd = struct.pack(">4sIII", b"SSND", 8 + len(pcm), 0, 0) + pcm
    form = struct.pack(">4sI4s", b"FORM", 4 + len(comm) + len(ssnd), b"AIFF")
    path.write_bytes(form + comm + ssnd)
    return path


@pytest.mark.core
def test_normalize_track_key_and_fast_pcm_probing(
    tmp_path: Path, wav_writer: Callable[..., Path]
) -> None:
    assert normalize_track_key("Synth Artist - Solar Flare (Extended Mix) [PRE-MASTER].wav") == "solar flare"
    assert normalize_track_key("Night & Day @ Warehouse_v4.aiff", strip_artist=False) == "night and day at warehouse"
    assert normalize_track_key("Solar Flare (Radio Edit).mp3") == "solar flare"

    wav_file = wav_writer(tmp_path / "probe.wav", sample_rate=44100, channels=2, duration_sec=0.5)
    w_fmt, w_specs, w_dur = _probe_pcm_fast(wav_file)
    assert w_fmt == "WAV"
    assert w_specs == "16-bit 44.1kHz Stereo"
    assert abs(w_dur - 0.5) < 0.01

    aiff_file = _write_aiff_pcm16(tmp_path / "probe.aiff", sample_rate=48000, frames=9600, channels=2)
    a_fmt, a_specs, a_dur = _probe_pcm_fast(aiff_file)
    assert a_fmt == "AIFF"
    assert a_specs == "16-bit 48kHz Stereo"
    assert abs(a_dur - 0.2) < 0.01


@pytest.mark.core
def test_three_source_bounce_indexing_aliases_and_old_pruning(
    memory_storage: StudioStorage,
    tmp_path: Path,
    wav_writer: Callable[..., Path],
    song_repo_factory: Callable[..., dict[str, Any]],
) -> None:
    ext_root = tmp_path / "external_bounces"
    lib_root = tmp_path / "library"

    repo = song_repo_factory("Solar Flare", status="feedback required", init_git=False)
    song_dir: Path = repo["song_folder"]
    proj_dir: Path = repo["project_dir"]

    # Source 1A: ../Masters/ (song-level Masters/) + Source 1B: Masters/ (inside project_dir)
    song_master = wav_writer(
        song_dir / "Masters" / "Solar Flare - Original Mix [COMMERCIAL-MASTER].wav",
        duration_sec=0.3,
    )
    proj_master = _write_aiff_pcm16(
        proj_dir / "Masters" / "Solar Flare - Radio Edit [PRE-MASTER].aiff",
        sample_rate=48000,
        frames=4800,
    )

    meta_data = json.loads(repo["meta_path"].read_text(encoding="utf-8"))
    meta_data["mastering"] = {
        "type": "commercial-master",
        "files": [
            {
                "type": "commercial-master",
                "version": "Original Mix",
                "file": "../Masters/Solar Flare - Original Mix [COMMERCIAL-MASTER].wav",
            },
            {
                "type": "pre-master",
                "version": "Radio Edit",
                "file": "Masters/Solar Flare - Radio Edit [PRE-MASTER].aiff",
            },
        ],
    }
    repo["meta_path"].write_text(json.dumps(meta_data, indent=2) + "\n", encoding="utf-8")

    # Source 2: Demos/ inside song_folder & project_dir
    demo_song = wav_writer(song_dir / "Demos" / "Solar Flare (Club Mix).wav", duration_sec=0.2)
    demo_proj_mp3 = proj_dir / "Demos" / "Solar Flare Sketch_v2.mp3"
    demo_proj_mp3.parent.mkdir(parents=True, exist_ok=True)
    demo_proj_mp3.write_bytes(b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\x00" * 128)

    # Source 3: External bounce folder with title_aliases + excluded OLD / Archive / Samples
    alias_ext = wav_writer(
        ext_root / "Helios VIP" / "Synth Collective - Helios VIP (Dub Mix).wav",
        duration_sec=0.25,
    )
    direct_ext = wav_writer(ext_root / "Solar Flare (Extended Mix).wav", duration_sec=0.25)

    # Excluded directories that MUST be pruned
    wav_writer(ext_root / "Solar Flare" / "OLD" / "Solar Flare Outdated.wav", duration_sec=0.1)
    wav_writer(ext_root / "Archive" / "Solar Flare Archived.wav", duration_sec=0.1)
    wav_writer(ext_root / "Solar Flare" / "Samples" / "Solar Flare Top Loop.wav", duration_sec=0.1)

    settings = AppSettings(
        watched_library_dirs=[str(lib_root)],
        external_bounce_dirs=[str(ext_root)],
        external_excluded_subdirs=["OLD", "Archive"],
        title_aliases={"Helios VIP": "Solar Flare"},
    )
    pid = ProjectJsonSync.ingest_project_json(memory_storage, str(song_dir), str(proj_dir), None)
    indexer = BounceIndexer(memory_storage, lambda: settings)

    ext_map = indexer.scan_external_bounces_map()
    all_indexed_ext = {p.name for paths in ext_map.values() for p in paths}
    assert "Solar Flare Outdated.wav" not in all_indexed_ext
    assert "Solar Flare Archived.wav" not in all_indexed_ext
    assert "Solar Flare Top Loop.wav" not in all_indexed_ext

    bounces = indexer.index_project_bounces(pid, external_map=ext_map)
    assert len(bounces) == 6

    # Verify strict source ranking: managed_master (2) -> project_demo (PCM then MP3) -> external_bounce (2)
    assert [b.source_kind for b in bounces] == [
        "managed_master",
        "managed_master",
        "project_demo",
        "project_demo",
        "external_bounce",
        "external_bounce",
    ]
    managed_by_type = {b.master_type: b for b in bounces[:2]}
    assert set(managed_by_type.keys()) == {"commercial-master", "pre-master"}
    assert (
        managed_by_type["commercial-master"].bounce_file_key
        == "../Masters/Solar Flare - Original Mix [COMMERCIAL-MASTER].wav"
    )
    assert (
        managed_by_type["pre-master"].bounce_file_key
        == "Masters/Solar Flare - Radio Edit [PRE-MASTER].aiff"
    )
    assert managed_by_type["pre-master"].mix_version == "Radio Edit"
    assert BounceIndexer._rank_key(
        {"source_kind": "managed_master", "master_type": "commercial-master", "format": "WAV", "mtime_ns": 10}
    ) < BounceIndexer._rank_key(
        {"source_kind": "managed_master", "master_type": "pre-master", "format": "WAV", "mtime_ns": 99}
    )

    assert bounces[2].source_kind == "project_demo"
    assert bounces[2].pcm is True
    assert bounces[2].mix_version == "Club Mix"
    assert bounces[2].bounce_file_key == "../Demos/Solar Flare (Club Mix).wav"

    assert bounces[3].source_kind == "project_demo"
    assert bounces[3].pcm is False
    assert bounces[3].format == "MP3"

    ext_bounces = [b for b in bounces if b.source_kind == "external_bounce"]
    assert len(ext_bounces) == 2
    ext_keys = {b.bounce_file_key for b in ext_bounces}
    assert ext_keys == {alias_ext.name, direct_ext.name}
    assert song_master.is_file() and proj_master.is_file() and demo_song.is_file()


@pytest.mark.core
def test_import_bounce_apfs_clones_file_and_updates_project_json(
    memory_storage: StudioStorage,
    tmp_path: Path,
    wav_writer: Callable[..., Path],
    isolated_settings: AppSettings,
    song_repo_factory: Callable[..., dict[str, Any]],
) -> None:
    repo = song_repo_factory(" Lunar Drift ", status="wip", init_git=False)
    pid = ProjectJsonSync.ingest_project_json(
        memory_storage, str(repo["song_folder"]), str(repo["project_dir"]), None
    )
    indexer = BounceIndexer(memory_storage, lambda: isolated_settings)

    src_wav = wav_writer(tmp_path / "incoming" / "Master_Render_v5.wav", sample_rate=48000, duration_sec=0.4)
    imported = indexer.import_bounce_apfs(
        pid,
        str(src_wav),
        mix_version="Extended Mix",
        master_type="self-master",
    )

    expected_dest = repo["song_folder"] / "Masters" / "Lunar Drift - Extended Mix [SELF-MASTER].wav"
    assert expected_dest.is_file()
    assert expected_dest.read_bytes() == src_wav.read_bytes()
    assert imported.source_kind == "managed_master"
    assert imported.master_type == "self-master"
    assert imported.mix_version == "Extended Mix"
    assert imported.pcm is True

    disk_meta = json.loads(repo["meta_path"].read_text(encoding="utf-8"))
    mast_files = disk_meta["mastering"]["files"]
    assert len(mast_files) == 1
    assert mast_files[0]["file"] == "../Masters/Lunar Drift - Extended Mix [SELF-MASTER].wav"
    assert mast_files[0]["type"] == "self-master"
    assert mast_files[0]["version"] == "Extended Mix"

    with pytest.raises(FileNotFoundError):
        indexer.import_bounce_apfs(pid, str(tmp_path / "missing.wav"))

    bad_ext = tmp_path / "notes.txt"
    bad_ext.write_text("not audio", encoding="utf-8")
    with pytest.raises(ValueError, match="Unsupported audio extension"):
        indexer.import_bounce_apfs(pid, str(bad_ext))

    with pytest.raises(KeyError):
        indexer.import_bounce_apfs("missing_project_id", str(src_wav))
