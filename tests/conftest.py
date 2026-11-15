"""Shared pytest fixtures, isolated config sandboxes, and real binary/XML generators."""

from __future__ import annotations

import gzip
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from studio_vault.config.settings import AppSettings  # noqa: E402
from studio_vault.storage import StudioStorage  # noqa: E402


@pytest.fixture(autouse=True)
def isolate_studio_vault_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate Application Support and Git config so tests never touch ~ or real user state."""
    app_support = tmp_path / "_isolated_app_support"
    app_support.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("STUDIO_VAULT_CONFIG_DIR", str(app_support))

    git_global = tmp_path / "_isolated_gitconfig"
    git_global.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(git_global))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    return app_support


def generate_als_xml_bytes(
    *,
    tempo: float = 126.0,
    scale_root: int | str = 9,
    scale_name: str = "Minor",
    tracks: list[dict[str, Any]] | None = None,
    master_devices: list[dict[str, Any]] | None = None,
    creator: str = "Ableton Live 12.1",
) -> bytes:
    """Build real Ableton Live XML (tempo, scale, tracks, devices, mixer volume)."""
    root = ET.Element(
        "Ableton",
        attrib={"Creator": creator, "MajorVersion": "5", "MinorVersion": "12.0_12100"},
    )
    liveset = ET.SubElement(root, "LiveSet")

    main_track = ET.SubElement(liveset, "MainTrack")
    tempo_el = ET.SubElement(main_track, "Tempo")
    ET.SubElement(tempo_el, "Manual", attrib={"Value": str(tempo)})
    m_chain = ET.SubElement(ET.SubElement(main_track, "DeviceChain"), "DeviceChain")
    m_devs = ET.SubElement(m_chain, "Devices")
    for md in master_devices or [{"tag": "Limiter", "name": "Master Limiter"}]:
        d_el = ET.SubElement(m_devs, str(md.get("tag", "Limiter")))
        if md.get("name"):
            ET.SubElement(d_el, "UserName", attrib={"Value": str(md["name"])})

    if scale_root is not None and scale_name is not None:
        scale_el = ET.SubElement(liveset, "ScaleInformation")
        ET.SubElement(scale_el, "Root", attrib={"Value": str(scale_root)})
        ET.SubElement(scale_el, "Name", attrib={"Value": str(scale_name)})

    tracks_el = ET.SubElement(liveset, "Tracks")
    default_tracks: list[dict[str, Any]] = [
        {
            "name": "Kick",
            "type": "AudioTrack",
            "volume": 0.85,
            "devices": [{"tag": "Eq8", "name": "Low Cut EQ"}],
        },
        {
            "name": "Rolling Bass",
            "type": "MidiTrack",
            "volume": 0.78,
            "devices": [{"tag": "PluginDevice", "name": "Sub Synth", "plugin": "Wavetable"}],
        },
    ]
    for trk in tracks if tracks is not None else default_tracks:
        t_el = ET.SubElement(tracks_el, str(trk.get("type", "AudioTrack")))
        ET.SubElement(ET.SubElement(t_el, "Name"), "EffectiveName", attrib={"Value": str(trk.get("name", "Track"))})

        outer_dc = ET.SubElement(t_el, "DeviceChain")
        inner_dc = ET.SubElement(outer_dc, "DeviceChain")
        devs_el = ET.SubElement(inner_dc, "Devices")
        for dev in trk.get("devices", []):
            d_el = ET.SubElement(devs_el, str(dev.get("tag", "AudioEffectGroupDevice")))
            if dev.get("name"):
                ET.SubElement(d_el, "UserName", attrib={"Value": str(dev["name"])})
            if dev.get("plugin"):
                vst = ET.SubElement(ET.SubElement(d_el, "PluginDesc"), "VstPluginInfo")
                ET.SubElement(vst, "PlugName", attrib={"Value": str(dev["plugin"])})

        mixer = ET.SubElement(outer_dc, "Mixer")
        ET.SubElement(ET.SubElement(mixer, "Volume"), "Manual", attrib={"Value": str(trk.get("volume", 0.85))})
        ET.SubElement(ET.SubElement(mixer, "Pan"), "Manual", attrib={"Value": str(trk.get("pan", 0.0))})

    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def write_als_fixture(path: Path, *, atomic: bool = False, **kwargs: Any) -> Path:
    """Write a gzipped Ableton .als XML file directly or via atomic temp-file os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    compressed = gzip.compress(generate_als_xml_bytes(**kwargs))
    if not atomic:
        path.write_bytes(compressed)
        return path
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(compressed)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except OSError:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise
    return path


def write_pcm16_wav_fixture(
    path: Path,
    *,
    sample_rate: int = 44100,
    channels: int = 2,
    duration_sec: float = 0.25,
    amplitude: float = 0.6,
) -> Path:
    """Generate a real RIFF/WAVE 16-bit signed PCM audio file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    num_frames = max(1, int(round(sample_rate * duration_sec)))
    peak_i16 = int(max(0.0, min(1.0, amplitude)) * 32767)
    pcm = bytearray()
    for idx in range(num_frames):
        val = int(round(peak_i16 * math.sin((2.0 * math.pi * 220.0 * idx) / sample_rate)))
        frame = struct.pack("<" + ("h" * channels), *([val] * channels))
        pcm.extend(frame)
    byte_rate = sample_rate * channels * 2
    block_align = channels * 2
    fmt_chunk = struct.pack("<4sIHHIIHH", b"fmt ", 16, 1, channels, sample_rate, byte_rate, block_align, 16)
    data_chunk = struct.pack("<4sI", b"data", len(pcm)) + bytes(pcm)
    riff_header = struct.pack("<4sI4s", b"RIFF", 4 + len(fmt_chunk) + len(data_chunk), b"WAVE")
    path.write_bytes(riff_header + fmt_chunk + data_chunk)
    return path


@pytest.fixture
def memory_storage() -> Iterator[StudioStorage]:
    """Yield an in-memory StudioStorage with full migrations and foreign_keys=ON."""
    store = StudioStorage(":memory:")
    try:
        yield store
    finally:
        store.close()


@pytest.fixture
def als_writer() -> Callable[..., Path]:
    """Return helper callable that writes gzipped Ableton .als XML fixtures."""
    return write_als_fixture


@pytest.fixture
def wav_writer() -> Callable[..., Path]:
    """Return helper callable that writes real 16-bit PCM WAV fixtures."""
    return write_pcm16_wav_fixture


@pytest.fixture
def isolated_settings(tmp_path: Path) -> AppSettings:
    """Return portable AppSettings rooted entirely inside tmp_path."""
    lib_dir = tmp_path / "library"
    ext_dir = tmp_path / "external_bounces"
    demo_dir = tmp_path / "demo_exports"
    lib_dir.mkdir(parents=True, exist_ok=True)
    ext_dir.mkdir(parents=True, exist_ok=True)
    demo_dir.mkdir(parents=True, exist_ok=True)
    return AppSettings(
        watched_library_dirs=[str(lib_dir)],
        external_bounce_dirs=[str(ext_dir)],
        external_excluded_subdirs=["OLD", "Archive"],
        demo_export_dir=str(demo_dir),
        git_note_debounce_sec=0.08,
        watcher_debounce_sec=0.08,
        scaffold_debounce_sec=0.08,
        spotlight_discovery_enabled=False,
    )


@pytest.fixture
def song_repo_factory(tmp_path: Path) -> Callable[..., dict[str, Any]]:
    """Create a realistic Git-backed Ableton song repo in tmp_path with .als + project.json."""

    def _create(
        title: str = "Midnight Horizon",
        *,
        status: str = "wip",
        bpm: float = 128.0,
        scale_root: int = 9,
        scale_name: str = "Minor",
        scale_label: str = "A Minor",
        init_git: bool = True,
        extra_meta: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        lib_root = tmp_path / "library"
        song_folder = lib_root / title
        project_dir = song_folder / f"{title} Project"
        project_dir.mkdir(parents=True, exist_ok=True)

        als_name = f"{title}.als"
        als_path = write_als_fixture(
            project_dir / als_name,
            tempo=bpm,
            scale_root=scale_root,
            scale_name=scale_name,
        )
        payload: dict[str, Any] = {
            "title": title,
            "artist": "Synth Collective",
            "featured_artists": ["Nova"],
            "additional_collaborators": ["Pulse Lab"],
            "remixer": None,
            "project_type": "original",
            "status": status,
            "bpm": str(int(bpm) if bpm.is_integer() else bpm),
            "scale": scale_label,
            "engine": "Ableton Live 12.1",
            "als_file": als_name,
            "versions": {
                als_name: {
                    "mix_type": "Main / Original Mix",
                    "iteration": "v1",
                    "bpm": str(int(bpm) if bpm.is_integer() else bpm),
                    "scale": scale_label,
                    "pinned": True,
                    "previous_iterations": [],
                }
            },
            "pinned_files": [als_name],
            "release": {"label": "Vault Records", "album": "Night Drive EP", "release_date": "2026-10-15"},
            "mastering": {"type": "unmastered", "files": []},
            "artwork": {"file": None},
            "history": [{"status": status, "timestamp": "2026-10-01T12:00:00+00:00", "note": "Initial setup"}],
        }
        if extra_meta:
            payload.update(extra_meta)
        meta_path = project_dir / "project.json"
        meta_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

        git_dir: str | None = None
        if init_git:
            subprocess.run(["git", "init", "-b", "main"], cwd=str(song_folder), capture_output=True, check=True)
            subprocess.run(["git", "add", "."], cwd=str(song_folder), capture_output=True, check=True)
            subprocess.run(
                [
                    "git",
                    "-c",
                    "user.name=Studio Vault",
                    "-c",
                    "user.email=vault@local",
                    "commit",
                    "-m",
                    f"checkpoint({title}): Initial track repository setup",
                ],
                cwd=str(song_folder),
                capture_output=True,
                check=True,
            )
            git_dir = str(song_folder)

        return {
            "song_folder": song_folder,
            "project_dir": project_dir,
            "als_path": als_path,
            "meta_path": meta_path,
            "git_dir": git_dir,
        }

    return _create
