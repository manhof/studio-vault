"""Three-source audio bounce discovery and APFS Copy-on-Write master archiving."""

from __future__ import annotations

import json, logging, math, os, re, shutil, struct, subprocess
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from studio_vault.config.paths import expand_path, sanitize_tilde, stable_id
from studio_vault.config.settings import AppSettings
from studio_vault.core.release_and_mixes import get_merged_project_dirs
from studio_vault.core.rename_sync import extract_previous_titles
from studio_vault.storage.json_sync import ProjectJsonSync
from studio_vault.types import BounceTrackDTO, format_timestamp

logger = logging.getLogger("studio_vault.core")

AUDIO_EXTENSIONS: tuple[str, ...] = (".wav", ".aif", ".aiff", ".flac", ".mp3", ".m4a")
PCM_EXTENSIONS: frozenset[str] = frozenset({".wav", ".aif", ".aiff"})
_EXT_PRIORITY: dict[str, int] = {ext: idx for idx, ext in enumerate(AUDIO_EXTENSIONS)}
_MASTER_PRIORITY: dict[str, int] = {"commercial-master": 0, "self-master": 1, "pre-master": 2, "instrumental-master": 3, "dub-master": 4, "acapella-master": 5, "unmastered": 6, "demo": 7}
_PRUNED_DIRS: frozenset[str] = frozenset({"old", ".git", "backup", "samples", "ableton project info"})
_MIX_HINTS: tuple[tuple[str, str], ...] = (("radio", "Radio Edit"), ("extended", "Extended Mix"), ("club", "Club Mix"), ("dub", "Dub Mix"), ("instrumental", "Instrumental Mix"), ("acapella", "Acapella Mix"), ("remix", "Remix"))


def normalize_track_key(raw: str, strip_artist: bool = True, strip_mix: bool = True) -> str:
    """Normalize track/folder names into lowercase alphanumeric keys."""
    text = re.sub(r"\.(wav|aif|aiff|flac|mp3|m4a)$", "", str(raw or "").strip(), flags=re.IGNORECASE)
    text = re.sub(r"\[[^\]]*\]", " ", text)
    if strip_mix:
        text = re.sub(r"\([^)]*(?:\b(?:formerly|fka|aka)\b|mix|edit|dub|version|master|demo|v\d+)[^)]*\)", " ", text, flags=re.IGNORECASE)
        text = re.sub(r"[-_\s]+[vV]\d+\b", " ", text)
        text = re.sub(r"[\s\-–—(]+(?:\b\d{1,2}[-/\.]\d{1,2}[-/\.]\d{2,4}\b|\b\d{4}[-/\.]\d{1,2}[-/\.]\d{1,2}\b)\s*\)?\s*$", " ", text).strip()
    if strip_artist and " - " in text:
        text = text.split(" - ", 1)[1].strip()
    text = re.sub(r"[^a-z0-9]+", " ", text.lower().replace("@", " at ").replace("&", " and "))
    return re.sub(r"\s+", " ", text).strip()


def extract_former_title_keys(raw: str) -> list[str]:
    """Capture normalized track keys from '(formerly ...)', '(fka ...)', or '(aka ...)' tags."""
    keys: list[str] = []
    for m in re.finditer(r"\b(?:formerly|fka|aka)\s+([^)\]]+)", str(raw or ""), flags=re.IGNORECASE):
        if (k := normalize_track_key(m.group(1))) and k not in keys:
            keys.append(k)
    return keys


def _infer_mix_version(filename: str) -> str:
    low = filename.lower()
    return next((label for token, label in _MIX_HINTS if token in low), "Original Mix")


def _infer_master_type(filename: str, default: str = "demo") -> str:
    m = re.search(r"\[([a-zA-Z0-9_\-\s]+)\]", filename)
    cand = m.group(1).strip().lower() if m else ""
    return cand if cand in _MASTER_PRIORITY else default


def _parse_duration_str(raw: Any) -> float:
    if isinstance(raw, (int, float)):
        return max(0.0, float(raw))
    if not raw or not isinstance(raw, str):
        return 0.0
    try:
        nums = [float(p) for p in raw.strip().split(":")]
        return nums[0] * 60 + nums[1] if len(nums) == 2 else (nums[0] * 3600 + nums[1] * 60 + nums[2] if len(nums) == 3 else 0.0)
    except ValueError:
        return 0.0


def _decode_ieee80(buf: bytes) -> float:
    if len(buf) != 10:
        return 0.0
    expon, hi, lo = struct.unpack(">hII", buf)
    if expon == 0 and hi == 0 and lo == 0:
        return 0.0
    sign, exp = (-1.0 if (expon & 0x8000) else 1.0), (expon & 0x7FFF)
    return sign * ((hi * math.ldexp(1.0, exp - 16383 - 31)) + (lo * math.ldexp(1.0, exp - 16383 - 63)))


def _probe_pcm_fast(filepath: Path) -> tuple[str, str, float]:
    """Read RIFF/WAVE or FORM/AIFF/AIFC headers directly in <0.1ms without subprocesses."""
    fmt_name = "WAV" if filepath.suffix.lower() == ".wav" else "AIFF"
    try:
        with open(filepath, "rb") as handle:
            head = handle.read(12)
            if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WAVE":
                ch, sr, bits, dbytes = 0, 0, 0, 0
                while True:
                    chdr = handle.read(8)
                    if len(chdr) < 8:
                        break
                    cid, csize = struct.unpack("<4sI", chdr)
                    if cid == b"fmt " and csize >= 16:
                        _, ch, sr, _, _, bits = struct.unpack("<HHIIHH", handle.read(csize)[:16])
                        handle.seek(csize & 1, os.SEEK_CUR)
                    elif cid == b"data":
                        dbytes = csize
                        break
                    else:
                        handle.seek(csize + (csize & 1), os.SEEK_CUR)
                if ch > 0 and sr > 0 and bits > 0:
                    return "WAV", f"{bits}-bit {sr / 1000.0:g}kHz {'Stereo' if ch == 2 else ('Mono' if ch == 1 else f'{ch}ch')}", round(dbytes / float(ch * sr * max(1, bits // 8)), 3)
            elif len(head) >= 12 and head[:4] == b"FORM" and head[8:12] in (b"AIFF", b"AIFC"):
                while True:
                    chdr = handle.read(8)
                    if len(chdr) < 8:
                        break
                    cid, csize = struct.unpack(">4sI", chdr)
                    if cid == b"COMM" and csize >= 18:
                        cbuf = handle.read(csize)
                        ch, frames, bits = struct.unpack(">hIh", cbuf[:8])
                        sr_f = _decode_ieee80(cbuf[8:18])
                        if ch > 0 and sr_f > 0:
                            return "AIFF", f"{bits}-bit {sr_f / 1000.0:g}kHz {'Stereo' if ch == 2 else ('Mono' if ch == 1 else f'{ch}ch')}", round(frames / sr_f, 3)
                        break
                    handle.seek(csize + (csize & 1), os.SEEK_CUR)
    except (OSError, struct.error, OverflowError, ValueError):
        pass
    return fmt_name, "", 0.0


def _probe_afinfo(filepath: Path) -> tuple[str, str, float]:
    """Inspect audio file via /usr/bin/afinfo with pure-Python PCM fallback."""
    ext = filepath.suffix.lstrip(".").upper()
    fmt_default = "AIFF" if ext == "AIF" else ext
    try:
        out = subprocess.run(["/usr/bin/afinfo", str(filepath)], capture_output=True, text=True, check=True, timeout=5.0).stdout
        parts: list[str] = []
        d_match = re.search(r"Data format:\s+(.+)", out)
        if d_match:
            line = d_match.group(1)
            bd, sr = re.search(r"(\d+)-bit", line), re.search(r"(\d+)\s+Hz", line)
            parts.extend(([f"{bd.group(1)}-bit"] if bd else []) + ([f"{float(sr.group(1)) / 1000.0:g}kHz"] if sr else []) + (["Stereo"] if "2 ch" in line else (["Mono"] if "1 ch" in line else [])))
        dur_m = re.search(r"estimated duration:\s+([\d\.]+)\s+sec", out)
        dur = float(dur_m.group(1)) if dur_m else 0.0
        if dur > 0 or parts:
            return fmt_default, " ".join(parts) or f"{fmt_default} Audio", round(dur, 3)
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return _probe_pcm_fast(filepath) if filepath.suffix.lower() in PCM_EXTENSIONS else (fmt_default, f"{fmt_default} Audio", 0.0)


class BounceIndexer:
    """Discovers managed Masters/, in-project Demos/, external bounces, and imports via APFS CoW."""

    def __init__(self, storage: Any, settings_fn: Callable[[], AppSettings]) -> None:
        self._storage = storage
        self._settings_fn = settings_fn

    def scan_external_bounces_map(self) -> dict[str, list[Path]]:
        """Walk configured external bounce directories once and index audio paths by normalized key."""
        cfg = self._settings_fn()
        excluded = {s.strip().lower() for s in cfg.external_excluded_subdirs if s} | _PRUNED_DIRS
        aliases = {normalize_track_key(k, False, False): normalize_track_key(v) for k, v in cfg.title_aliases.items()}
        index: dict[str, list[Path]] = {}
        for root in (expand_path(r) for r in cfg.external_bounce_dirs if r):
            if not root.is_dir():
                continue
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d.lower() not in excluded)
                curr = Path(dirpath)
                f_key = normalize_track_key(curr.name) if curr != root else ""
                f_alias = (aliases.get(normalize_track_key(curr.name, False, False)) or aliases.get(f_key) or "") if curr != root else ""
                f_former = extract_former_title_keys(curr.name) if curr != root else []
                for fname in (f for f in sorted(filenames) if not f.startswith(".") and Path(f).suffix.lower() in _EXT_PRIORITY):
                    fpath = (curr / fname).resolve()
                    n_key, full_key = normalize_track_key(fname), normalize_track_key(fname, False, True)
                    for k in (f_key, f_alias, *f_former, n_key, full_key, aliases.get(n_key) or aliases.get(full_key) or ""):
                        if k and fpath not in index.setdefault(k, []):
                            index[k].append(fpath)
        return index

    def index_project_bounces(self, project_id: str, external_map: dict[str, list[Path]] | None = None) -> list[BounceTrackDTO]:
        """Index Source 1 (Masters/), Source 2 (Demos/ & top-level), and Source 3 (External) bounces."""
        row = self._storage.get_project_row(project_id)
        if row is None:
            return []
        project_dir, song_folder = Path(str(row["project_dir"])).resolve(), Path(str(row["song_folder"])).resolve()
        watched_roots = {expand_path(r) for r in self._settings_fn().watched_library_dirs if r}
        ext_map = external_map if external_map is not None else self.scan_external_bounces_map()

        mast_files = list(row.get("mastering", {}).get("files", []))
        meta_path = Path(str(row.get("meta_path") or (project_dir / "project.json")))
        disk_data: dict[str, Any] | None = None
        try:
            loaded = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.is_file() else None
            if isinstance(loaded, dict):
                disk_data = loaded
                mast_files = list(disk_data.get("mastering", {}).get("files", mast_files))
        except (OSError, json.JSONDecodeError, ValueError):
            pass

        merged_dirs = get_merged_project_dirs({**dict(row), "merged_project_dirs": (disk_data or {}).get("merged_project_dirs")})
        seen: set[str] = set()
        raw_items: list[tuple[Path, str, str, str, dict[str, Any]]] = []

        def _push(cand: Path, kind: str, m_ver: str, m_type: str, cached: dict[str, Any]) -> None:
            if cand.is_file() and cand.suffix.lower() in _EXT_PRIORITY:
                real = str(cand.resolve())
                if real not in seen:
                    seen.add(real)
                    raw_items.append((Path(real), kind, m_ver, m_type, cached))

        def _push_mastering(base_dir: Path, files_seq: Any) -> None:
            if not isinstance(files_seq, list):
                return
            for entry in files_seq:
                if isinstance(entry, dict) and entry.get("file"):
                    raw_f = str(entry["file"])
                    cand = expand_path(raw_f) if raw_f.startswith(("~", "/")) else Path(os.path.normpath(os.path.join(str(base_dir), raw_f)))
                    _push(cand, "managed_master", str(entry.get("version") or _infer_mix_version(cand.name)), str(entry.get("type") or _infer_master_type(cand.name, "pre-master")).lower(), entry)

        _push_mastering(project_dir, mast_files)
        scan_dirs = [song_folder / "Demos", project_dir / "Demos", song_folder / "Masters", project_dir / "Masters", project_dir]
        if song_folder != project_dir and song_folder not in watched_roots:
            scan_dirs.append(song_folder)
        for mdir in merged_dirs:
            try:
                m_meta = mdir / "project.json"
                m_data = json.loads(m_meta.read_text(encoding="utf-8")) if m_meta.is_file() else None
                if isinstance(m_data, dict) and isinstance(m_mast := m_data.get("mastering"), dict):
                    _push_mastering(mdir, m_mast.get("files"))
            except (OSError, json.JSONDecodeError, ValueError):
                pass
            scan_dirs.extend((mdir, mdir / "Demos", mdir / "Masters"))
        for sdir in scan_dirs:
            if sdir.is_dir():
                try:
                    for item in sorted(sdir.iterdir()):
                        if not item.name.startswith("."):
                            _push(item, "project_demo", _infer_mix_version(item.name), _infer_master_type(item.name, "pre-master" if sdir.name == "Masters" else "demo"), {})
                except OSError:
                    continue

        for ext_path in self._match_external_paths(str(row.get("title") or ""), ext_map, extra_titles=extract_previous_titles(disk_data or row)):
            _push(ext_path, "external_bounce", _infer_mix_version(ext_path.name), "demo", {})

        records = [r for p_obj, kind, mv, mt, c in raw_items for r in [self._build_record(project_id, project_dir, song_folder, p_obj, kind, mv, mt, c)] if r]
        records.sort(key=self._rank_key)
        self._storage.replace_project_bounces(project_id, records)
        return self._storage.list_bounces(project_id)

    def _match_external_paths(self, title: str, external_map: dict[str, list[Path]], extra_titles: Sequence[str] = ()) -> list[Path]:
        if (not title and not extra_titles) or not external_map:
            return []
        cand_keys = {k for raw_t in (title, *extra_titles) if raw_t and str(raw_t).strip() for k in (normalize_track_key(raw_t), normalize_track_key(re.sub(r"\([^)]*\)", "", raw_t))) if k}
        for raw_k, raw_v in self._settings_fn().title_aliases.items():
            nk, nv = normalize_track_key(raw_k, False, False), normalize_track_key(raw_v)
            if nk in cand_keys and nv:
                cand_keys.add(nv)
            elif nv in cand_keys and nk:
                cand_keys.add(nk)
        matched: list[Path] = []
        for ck in cand_keys:
            matched.extend(p for p in external_map.get(ck, []) if p not in matched)
            if len(ck) >= 10:
                for map_key, paths in external_map.items():
                    if len(map_key) >= 10 and (ck in map_key or map_key in ck):
                        matched.extend(p for p in paths if p not in matched)
        return matched

    def _build_record(self, project_id: str, project_dir: Path, song_folder: Path, path_obj: Path, source_kind: str, mix_version: str, master_type: str, cached: dict[str, Any]) -> dict[str, Any] | None:
        try:
            st = path_obj.stat()
        except OSError:
            return None
        real_path, ext = str(path_obj), path_obj.suffix.lower()
        is_pcm, fmt = ext in PCM_EXTENSIONS, ("AIFF" if ext in (".aif", ".aiff") else ext.lstrip(".").upper())
        specs, dur_sec = str(cached.get("specs") or ""), _parse_duration_str(cached.get("duration_sec") or cached.get("duration"))
        if is_pcm and (dur_sec <= 0.0 or not specs):
            p_fmt, p_specs, p_dur = _probe_pcm_fast(path_obj)
            fmt, specs, dur_sec = p_fmt or fmt, specs or p_specs, (dur_sec if dur_sec > 0.0 else p_dur)
        try:
            inside = os.path.commonpath([str(song_folder), real_path]) == str(song_folder)
            bounce_key = os.path.relpath(real_path, str(project_dir)) if inside else path_obj.name
        except ValueError:
            bounce_key = path_obj.name
        added_at = str(cached.get("added_at") or datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat())
        return {
            "bounce_id": stable_id(project_id, real_path), "project_id": project_id, "source_kind": source_kind,
            "mix_version": mix_version, "master_type": master_type, "display_name": path_obj.stem,
            "file_path": real_path, "file_path_tilde": sanitize_tilde(real_path), "bounce_file_key": bounce_key,
            "content_key": stable_id(real_path, str(st.st_size), str(st.st_mtime_ns)),
            "format": fmt, "specs": specs or f"{fmt} Audio", "duration_sec": round(dur_sec, 3),
            "file_size_bytes": int(st.st_size), "pcm": is_pcm, "mtime_ns": int(st.st_mtime_ns), "added_at": added_at,
        }

    @staticmethod
    def _rank_key(rec: dict[str, Any]) -> tuple[int, int, int, int]:
        src_rank = {"managed_master": 0, "project_demo": 1, "external_bounce": 2}.get(str(rec["source_kind"]), 3)
        m_rank = _MASTER_PRIORITY.get(str(rec["master_type"]).lower(), 8)
        ext_rank = _EXT_PRIORITY.get("." + str(rec["format"]).lower().replace("aiff", "aif"), 9)
        return (src_rank, m_rank, ext_rank, -int(rec["mtime_ns"]))

    def import_bounce_apfs(self, project_id: str, src_audio_path: str, mix_version: str = "Original Mix", master_type: str = "pre-master") -> BounceTrackDTO:
        """Clone an audio bounce via APFS CoW into <Song_Folder>/Masters/, update project.json, and re-index."""
        src = expand_path(src_audio_path)
        if not src.is_file():
            raise FileNotFoundError(f"Source audio not found: {sanitize_tilde(src)}")
        ext = src.suffix.lower()
        if ext not in _EXT_PRIORITY:
            raise ValueError(f"Unsupported audio extension: {ext}")
        row = self._storage.get_project_row(project_id)
        if row is None:
            raise KeyError(f"Project not found: {project_id}")

        project_dir, song_folder = Path(str(row["project_dir"])).resolve(), Path(str(row["song_folder"])).resolve()
        watched_roots = {expand_path(r) for r in self._settings_fn().watched_library_dirs if r}
        masters_dir = (project_dir if song_folder in watched_roots else song_folder) / "Masters"
        masters_dir.mkdir(parents=True, exist_ok=True)

        clean_title = re.sub(r"[/\x00]", "-", str(row.get("title") or "Track")).strip()
        clean_mix, clean_type = re.sub(r"[/\x00]", "-", (mix_version or "Original Mix").strip()), (master_type or "pre-master").strip().lower()
        dest_path = (masters_dir / f"{clean_title} - {clean_mix} [{clean_type.upper()}]{ext}").resolve()
        if src.resolve() != dest_path and subprocess.run(["cp", "-c", "-f", str(src), str(dest_path)], capture_output=True, check=False).returncode != 0:
            shutil.copy2(src, dest_path)

        fmt, specs, dur_sec = _probe_afinfo(dest_path)
        rel_path = os.path.relpath(str(dest_path), str(project_dir))
        file_entry = {
            "type": clean_type, "version": clean_mix, "file": rel_path, "format": fmt, "specs": specs,
            "duration": format_timestamp(dur_sec) if dur_sec > 0 else "Unknown", "duration_sec": dur_sec,
            "original_source": sanitize_tilde(src), "added_at": datetime.now(tz=timezone.utc).isoformat(),
        }

        def _mutate(payload: dict[str, Any]) -> None:
            mast = payload.get("mastering") if isinstance(payload.get("mastering"), dict) else {"type": clean_type, "files": []}
            mast["files"] = [f for f in mast.get("files", []) if isinstance(f, dict) and f.get("file") != rel_path] + [file_entry]
            mast["type"] = clean_type
            payload["mastering"] = mast

        ProjectJsonSync.write_project_json(self._storage, project_id, mutator_fn=_mutate, status_note=f"Added {clean_type} audio ({clean_mix}): {dest_path.name}")
        bounces = self.index_project_bounces(project_id)
        if not bounces:
            raise FileNotFoundError(f"Imported bounce missing after index: {sanitize_tilde(dest_path)}")
        dest_tilde = sanitize_tilde(dest_path)
        return next((b for b in bounces if b.file_path_tilde == dest_tilde), bounces[0])
