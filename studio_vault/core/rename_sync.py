"""Title/folder rename reconciliation, .als version sync, and moved-project SQLite migration."""

from __future__ import annotations

import json, logging, os, re, subprocess, uuid
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from studio_vault.config.paths import expand_path, sanitize_tilde, write_json_atomic
from studio_vault.core.release_and_mixes import classify_als_mix_type, resolve_als_disk_map
from studio_vault.storage.connection import utc_now_iso
from studio_vault.storage.json_sync import ProjectJsonSync

logger = logging.getLogger("studio_vault.core.rename_sync")
_MAIN_MIX = "Main / Original Mix"
_V_TOKEN_RE = re.compile(r"[-_\s]+[vV](\d+)(?=[-_\s]|$)")
_ALT_WORD_RE = re.compile(r"(?<![a-z0-9])(stems?|radio|extended|instrumental|acapella|dub|club)(?![a-z0-9])")
_ALT_WORDS = frozenset({"stems", "stem", "radio", "extended", "instrumental", "acapella", "dub", "club", "remix"})
_DATE_TAG_RE = re.compile(r"(?:\(\s*|\[\s*|\s+-\s+|\s+)(?:\d{1,2}[-/\.:]\d{1,2}[-/\.:]\d{2,4}|\d{4}[-/\.]\d{1,2}[-/\.]\d{1,2})(?:\s*[\)\]]|\s*$)")
_SONG_ALLOWED = frozenset({"artwork", "masters", "demos", "backup", "samples", "ableton project info", "old", ".git"})
_PROJECT_TABLES = ("als_versions", "bounces", "track_notes", "feedback_markers", "artwork_thumbs", "git_commits_cache", "projects")

def _read_json_dict(meta_file: Path) -> dict[str, Any] | None:
    try:
        return p if meta_file.is_file() and isinstance(p := json.loads(meta_file.read_text(encoding="utf-8")), dict) else None
    except (OSError, json.JSONDecodeError, ValueError):
        return None

def _is_same_path(a: Path, b: Path) -> bool:
    return (a.exists() and b.exists() and os.path.samefile(a, b)) or str(a) == str(b)

def _safe_rename_dir(src: Path, dst: Path) -> None:
    if src.parent == dst.parent and src.name == dst.name:
        return
    if dst.exists() and not _is_same_path(src, dst):
        raise ValueError(f"Target folder already exists: {sanitize_tilde(dst)}")
    if dst.exists():
        src.rename(src := src.parent / f".sv_ren_{uuid.uuid4().hex[:8]}")
    src.rename(dst)

def clean_als_title(raw_name: str | None) -> str:
    """Extract a clean track title from an .als filename or folder title string."""
    if not (text := str(raw_name or "").strip()):
        return ""
    if text.lower().endswith(".als"):
        text = Path(text).name[:-4].strip()
    text = re.sub(r"\s*[-–—_]+\s*$", "", _V_TOKEN_RE.sub(" ", text)).strip()
    if " - " in text:
        text = text.split(" - ", 1)[1].strip()
    text = re.sub(r"\s+Project$", "", text, flags=re.IGNORECASE).strip()
    return re.sub(r"\s+", " ", text).strip()

def norm_title_key(raw_name: str | None) -> str:
    """Normalize a title or .als filename into lowercase alphanumeric search tokens."""
    return re.sub(r"[^a-z0-9]+", " ", clean_als_title(raw_name).lower()).strip()

def _clean_folder_title(folder_name: str) -> str:
    base = _DATE_TAG_RE.sub(" ", re.sub(r"\[[^\]]*\]", " ", re.sub(r"\s+Project$", "", str(folder_name or "").strip(), flags=re.IGNORECASE).strip()))
    return clean_als_title(re.sub(r"\s*[-–—_]+\s*$", "", base).strip())

def has_folder_title_mismatch(row_or_data: Mapping[str, Any]) -> bool:
    """Return True when the song or Ableton project folder name differs from the track title."""
    if not row_or_data or not (tk := norm_title_key(str(row_or_data.get("title") or "").strip())):
        return False
    proj_dir = str(row_or_data.get("project_dir") or "").strip()
    song_folder = str(row_or_data.get("song_folder") or proj_dir).strip()
    sf_key = norm_title_key(_clean_folder_title(Path(song_folder).name))
    pd_key = norm_title_key(_clean_folder_title(Path(proj_dir).name))
    return bool((sf_key and sf_key != tk) or (pd_key and pd_key != tk))

def _dedup_titles(raw_prev: Any, exclude_title: Any = None) -> list[str]:
    if not isinstance(raw_prev, (list, tuple)):
        return []
    ex_low, out, seen = str(exclude_title or "").strip().lower(), [], set()
    for item in raw_prev:
        if (c := str(item or "").strip()) and (low := c.lower()) != ex_low and low not in seen:
            seen.add(low); out.append(c)
    return out

def extract_previous_titles(row_or_data: Mapping[str, Any]) -> list[str]:
    """Return deduplicated previous_titles from mapping or project.json, excluding current title."""
    if not row_or_data:
        return []
    if (raw_prev := row_or_data.get("previous_titles")) is None:
        meta_raw, proj_raw = row_or_data.get("meta_path"), row_or_data.get("project_dir")
        mf = expand_path(str(meta_raw)) if meta_raw else (expand_path(str(proj_raw)) / "project.json" if proj_raw else None)
        raw_prev = loaded.get("previous_titles") if (mf is not None and (loaded := _read_json_dict(mf)) is not None) else None
    return _dedup_titles(raw_prev, row_or_data.get("title"))

def append_previous_title(data: dict[str, Any], old_title: str | None, new_title: str | None) -> list[str]:
    """Append old_title to data['previous_titles'] when distinct from new_title (max 20)."""
    old_clean, cleaned = str(old_title or "").strip(), _dedup_titles(data.get("previous_titles"), new_title)
    if not old_clean or old_clean.lower() == str(new_title or "").strip().lower():
        return cleaned[-20:]
    if old_clean.lower() not in {t.lower() for t in cleaned}:
        cleaned.append(old_clean)
    data["previous_titles"] = cleaned[-20:]
    return data["previous_titles"]

def is_dedicated_song_folder(storage: Any, song_folder: Path, proj_dir: Path, watched_roots: set[Path]) -> bool:
    """Return True only when song_folder exclusively owns a single Ableton project."""
    try:
        sf, pd, roots = song_folder.resolve(), proj_dir.resolve(), {expand_path(r) for r in watched_roots if r}
        if sf in roots or str(sf) in ("/", str(Path.home()), str(Path.home().resolve())) or not sf.is_dir():
            return False
        if any((rp := r.get("project_dir")) and (rpd := expand_path(str(rp))) != pd and rpd.is_dir() and expand_path(str(r.get("song_folder") or rp)) == sf for r in storage.list_raw_project_rows()):
            return False
        for c in (p for p in sf.iterdir() if p.is_dir() and p.resolve() != pd and p.name.lower() not in _SONG_ALLOWED):
            for _, dirs, files in os.walk(c):
                dirs[:] = [d for d in dirs if not d.startswith(".") and d.lower() not in _SONG_ALLOWED]
                if "project.json" in files or any(f.lower().endswith(".als") and not f.startswith(".") for f in files):
                    return False
        return True
    except OSError:
        return False

def _is_alt_mix_cut(filename: str, track_title: str = "") -> bool:
    title_words = set(re.findall(r"[a-z0-9]+", track_title.lower()))
    stem_words = set(re.findall(r"[a-z0-9]+", Path(filename).stem.lower()))
    if (m_type := classify_als_mix_type(filename)) != _MAIN_MIX:
        m_words = set(re.findall(r"[a-z0-9]+", m_type.lower())) - {"mix", "edit", "session", "10min"}
        return bool(m_words - title_words) if m_words else True
    return bool(_ALT_WORD_RE.search(Path(filename).stem.lower()) and ((stem_words & _ALT_WORDS) - title_words))

def _versions_map(data: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    raw_v = data.get("versions")
    return {str(k): (dict(v) if isinstance(v, dict) else {}) for k, v in raw_v.items()} if isinstance(raw_v, dict) else {str(it["filename"]): dict(it) for it in (raw_v or []) if isinstance(it, dict) and it.get("filename")}

def _plan_als_state(proj_dir: Path, data: Mapping[str, Any], prefer_als: str | None = None) -> dict[str, Any]:
    als_map = resolve_als_disk_map({"project_dir": str(proj_dir), "merged_project_dirs": data.get("merged_project_dirs")})
    disk_names, raw_active = set(als_map.keys()), str(data.get("als_file") or "").strip() or None
    active = raw_active if (raw_active and raw_active in disk_names) else (next((k for k in als_map if Path(k).name == Path(raw_active).name), None) if raw_active else None)
    locked, pinned, title, families = (bool(data.get("active_als_locked")) and active is not None), {str(x).strip() for x in (data.get("pinned_files") or []) if x and str(x).strip()}, str(data.get("title") or "").strip(), {}
    for disp_key, p in als_map.items():
        try:
            ns, m = p.stat().st_mtime_ns, _V_TOKEN_RE.search(p.stem)
            prefix = f"{disp_key.rsplit('/', 1)[0]}/" if "/" in disp_key else ""
            fam = prefix + re.sub(r"\s+", " ", (p.stem[:m.start()] + p.stem[m.end():] if m else p.stem).strip(" -_")).strip().lower()
            families.setdefault(fam, []).append((int(m.group(1)) if m else 0, ns, disp_key, f"V{int(m.group(1))}" if m else None))
        except OSError:
            continue
    heads, extras = [], []
    for items in families.values():
        items.sort(key=lambda x: (x[0], x[1], x[2].lower()), reverse=True)
        ch = next((it for it in items if locked and it[2] == active), items[0])
        heads.append({"filename": ch[2], "iteration": ch[3], "prev_iterations": [it[3] for it in items if it[2] != ch[2] and it[3]], "mtime_ns": ch[1], "all_names": {it[2] for it in items}, "pinned": ch[2] in pinned})
        extras.extend({"filename": it[2], "iteration": it[3], "prev_iterations": [], "mtime_ns": it[1], "pinned": True} for it in items if it[2] != ch[2] and it[2] in pinned)
    heads.sort(key=lambda it: (-1 if (active and active in it["all_names"]) else (1 if _is_alt_mix_cut(it["filename"], title) else 0), -it["mtime_ns"], it["filename"].lower()))
    superseded_fn: str | None = None
    if heads and not locked:
        idx, prim, tk, p_idx = 0, heads[0], norm_title_key(title), None
        tk_cands = [(c["mtime_ns"], i) for i, c in enumerate(heads) if not _is_alt_mix_cut(c["filename"], title) and norm_title_key(c["filename"]) == tk] if tk else []
        if p_name := (str(prefer_als).strip() if prefer_als else ""):
            p_base = Path(p_name).name
            p_idx = next((i for i, c in enumerate(heads) if (c["filename"] == p_name or p_name in c["all_names"] or Path(c["filename"]).name == p_base) and not _is_alt_mix_cut(c["filename"], title)), None)
        if p_idx is not None:
            idx = max(tk_cands)[1] if (tk_cands and norm_title_key(heads[p_idx]["filename"]) != tk and heads[p_idx]["mtime_ns"] <= max(tk_cands)[0]) else p_idx
        elif tk_cands and norm_title_key(prim["filename"]) != tk:
            idx = max(tk_cands)[1]
        if idx > 0:
            heads.insert(0, heads.pop(idx))
            superseded_fn = None if _is_alt_mix_cut(prim["filename"], title) else prim["filename"]
    return {"entries": [*heads, *extras], "primary": heads[0] if heads else None, "active_missing": bool(raw_active and active is None), "superseded_fn": superseded_fn}

def als_needs_resync(proj_dir: Path, data: Mapping[str, Any]) -> bool:
    """Fast check returning True if .als active selection or versions dict is out of sync with disk."""
    plan = _plan_als_state(proj_dir, data)
    if plan["active_missing"] or str(data.get("als_file") or "").strip() != (plan["primary"]["filename"] if plan["primary"] else ""):
        return True
    return set(_versions_map(data).keys()) != {e["filename"] for e in plan["entries"]}

def reconcile_als_versions_and_title(proj_dir: Path, data: dict[str, Any], *, single_track_folder: bool = False, song_folder: Path | None = None, prefer_als: str | None = None) -> bool:
    """Reconcile top-level & merged .als versions, promote matching Main Mix, and record superseded titles."""
    before = json.dumps(data, sort_keys=True, default=str)
    data["vault_uid"] = str(data.get("vault_uid") or "").strip() or uuid.uuid4().hex[:16]
    plan = _plan_als_state(proj_dir, data, prefer_als=prefer_als)
    if plan["active_missing"]:
        data.pop("active_als_locked", None)
    if cur_title := str(data.get("title") or "").strip():
        if plan["superseded_fn"]:
            append_previous_title(data, clean_als_title(plan["superseded_fn"]), cur_title)
        if single_track_folder and song_folder is not None:
            append_previous_title(data, _clean_folder_title(song_folder.name), cur_title)
    old_map, new_v = _versions_map(data), {}
    for ent in plan["entries"]:
        fn, cls_mt, pm = ent["filename"], classify_als_mix_type(ent["filename"]), old_map.get(ent["filename"], {})
        new_v[fn] = {"mix_type": cls_mt if cls_mt != _MAIN_MIX else (str(pm.get("mix_type") or "").strip() or cls_mt), "iteration": ent["iteration"], "previous_iterations": list(ent["prev_iterations"]), "bpm": pm.get("bpm") if pm.get("bpm") not in (None, "") else data.get("bpm"), "scale": pm.get("scale") if pm.get("scale") not in (None, "") else data.get("scale"), "last_modified": pm.get("last_modified") or datetime.fromtimestamp(ent["mtime_ns"] / 1e9, tz=timezone.utc).isoformat(), "pinned": bool(ent["pinned"] or pm.get("pinned", pm.get("is_pinned", False)))}
    data["versions"] = new_v
    data["als_file"], data["iteration"] = (plan["primary"]["filename"], plan["primary"]["iteration"]) if plan["primary"] else ("", None)
    return json.dumps(data, sort_keys=True, default=str) != before

def _migrate_and_prune_sqlite(storage: Any, old_pid: str, new_pid: str | None, *, move_notes: bool = False) -> None:
    if new_pid == old_pid:
        return
    if new_pid is not None:
        storage._conn.execute("INSERT OR IGNORE INTO artwork_thumbs (project_id, mime_type, thumb_blob, source_mtime_ns, updated_at) SELECT ?, mime_type, thumb_blob, source_mtime_ns, updated_at FROM artwork_thumbs WHERE project_id = ?;", (new_pid, old_pid))
        if storage._conn.execute("SELECT 1 FROM git_commits_cache WHERE project_id = ? LIMIT 1;", (new_pid,)).fetchone() is None:
            storage._conn.execute("INSERT OR IGNORE INTO git_commits_cache (project_id, commit_hash, committed_at, author, subject, body, commit_kind, semantic_diff_json, seq_order) SELECT ?, commit_hash, committed_at, author, subject, body, commit_kind, semantic_diff_json, seq_order FROM git_commits_cache WHERE project_id = ?;", (new_pid, old_pid))
        for tbl in (("track_notes", "feedback_markers") if move_notes else ()):
            storage._conn.execute(f"UPDATE OR IGNORE {tbl} SET project_id = ? WHERE project_id = ?;", (new_pid, old_pid))
    for tbl in _PROJECT_TABLES:
        storage._conn.execute(f"DELETE FROM {tbl} WHERE project_id = ?;", (old_pid,))

def reconcile_moved_or_deleted_projects(storage: Any, valid_roots: Sequence[Path], discovered_proj_dirs: set[str], pre_sync_shas: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Migrate metadata/thumbs/commits from moved projects (including APFS case renames) and prune dead rows."""
    mounted = [expand_path(r) for r in valid_roots if r and expand_path(r).is_dir()]
    disc = {str(expand_path(p)) for p in discovered_proj_dirs if p} | {str(p) for p in discovered_proj_dirs if p}
    rows, sha_map = storage.list_raw_project_rows(), (pre_sync_shas or {})
    cands = [(r, _read_json_dict(Path(str(r.get("meta_path") or (Path(str(r["project_dir"])) / "project.json")))) or {}) for r in rows if str(r["project_dir"]) in disc or str(expand_path(str(r["project_dir"]))) in disc]
    disc_inodes: dict[tuple[int, int], tuple[Mapping[str, Any], dict[str, Any]]] = {}
    for cr, cd in cands:
        try:
            st = expand_path(str(cr["project_dir"])).stat()
            disc_inodes[(st.st_dev, st.st_ino)] = (cr, cd)
        except OSError:
            pass
    migrated, pruned, migrated_pids = 0, 0, []
    for old in rows:
        old_pid, old_dir = str(old["project_id"]), expand_path(str(old["project_dir"]))
        if str(old_dir) in disc or str(old["project_dir"]) in disc or not any(old_dir == rt or old_dir.is_relative_to(rt) for rt in mounted):
            continue
        try:
            old_st = old_dir.stat()
        except OSError:
            old_st = None
        same_ino = disc_inodes.get((old_st.st_dev, old_st.st_ino)) if old_st is not None else None
        if old_st is not None and (same_ino is None or str(same_ino[0]["project_id"]) == old_pid):
            continue
        o_sha, o_cat, o_als = str(old.get("meta_sha256") or "").strip(), str(old.get("created_at") or "").strip(), str(old.get("als_file") or "").strip().lower()
        o_keys = {k for k in (norm_title_key(old.get("title")), norm_title_key(_clean_folder_title(Path(str(old.get("song_folder") or old_dir)).name))) if k}
        match = same_ino or next(((cr, cd) for cr, cd in cands if str(cr["project_id"]) != old_pid and ((o_sha and o_sha in (str(cr.get("meta_sha256") or "").strip(), str(sha_map.get(str(cr["project_dir"])) or "").strip())) or ((cand_keys := {k for k in (norm_title_key(cd.get("title") or cr.get("title")), *(norm_title_key(p) for p in extract_previous_titles(cd))) if k}) and bool(o_keys & cand_keys) and ((o_cat and str(cd.get("created_at") or cr.get("created_at") or "").strip() == o_cat) or (o_als and o_als == str(cd.get("als_file") or cr.get("als_file") or "").strip().lower()))))), None)
        new_pid: str | None = None
        if match is not None:
            new_pid, new_title = str(match[0]["project_id"]), str(match[0].get("title") or "").strip()
            aliases = [a for a in (str(old.get("title") or "").strip(), _clean_folder_title(Path(str(old.get("song_folder") or old_dir)).name)) if a and a.lower() != new_title.lower()]
            if any(a.lower() not in {p.lower() for p in extract_previous_titles(match[1] or match[0])} for a in aliases):
                ProjectJsonSync.write_project_json(storage, new_pid, mutator_fn=lambda d, _al=aliases: [append_previous_title(d, a, d.get("title") or new_title) for a in _al] and None)
            migrated += 1; migrated_pids.append(new_pid)
        with storage.transaction():
            _migrate_and_prune_sqlite(storage, old_pid, new_pid, move_notes=(same_ino is not None))
        pruned += 1
    return {"migrated": migrated, "pruned": pruned, "migrated_pids": migrated_pids}

def can_rename_project_folder(storage: Any, row: Mapping[str, Any], watched_roots: set[Path]) -> tuple[bool, str]:
    """Return (True, '') when row owns a dedicated single-track folder safe to rename on disk."""
    if not row:
        return False, "Project row is missing"
    proj_dir, song_folder = expand_path(str(row.get("project_dir") or "")), expand_path(str(row.get("song_folder") or row.get("project_dir") or ""))
    if not proj_dir.is_dir() or not song_folder.is_dir():
        return False, f"Folder missing: {sanitize_tilde(proj_dir if not proj_dir.is_dir() else song_folder)}"
    return (True, "") if is_dedicated_song_folder(storage, song_folder, proj_dir, watched_roots) else (False, "Folder is shared across projects or is a library root")

def _git_commit_if_dirty(git_dir: Path, subject: str) -> None:
    if not (git_dir / ".git").exists():
        return
    try:
        subprocess.run(["git", "-C", str(git_dir), "add", "-A"], capture_output=True, text=True, check=True, timeout=15.0)
        if subprocess.run(["git", "-C", str(git_dir), "diff", "--cached", "--quiet"], capture_output=True, text=True, check=False, timeout=10.0).returncode == 0:
            return
        has_id = all((r := subprocess.run(["git", "-C", str(git_dir), "config", "--get", k], capture_output=True, text=True, check=False, timeout=5.0)).returncode == 0 and r.stdout.strip() for k in ("user.name", "user.email"))
        subprocess.run(["git", "-C", str(git_dir), *([] if has_id else ["-c", "user.name=Studio Vault", "-c", "user.email=vault@local"]), "commit", "-m", subject], capture_output=True, text=True, check=True, timeout=15.0)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Git rename commit skipped in %s: %s", sanitize_tilde(git_dir), sanitize_tilde(str(exc)))

def rename_project_folders_on_disk(storage: Any, skill_bridge: Any, watcher_hub: Any | None, bounce_indexer: Any | None, git_queue: Any | None, project_id: str, new_title: str | None = None) -> dict[str, Any]:
    """Rename dedicated song/project folders on disk, commit Git moves, update project.json & SQLite."""
    if (row := storage.get_project_row(project_id)) is None:
        raise KeyError(f"Project not found: {project_id}")
    if git_queue is not None:
        git_queue.flush_project(project_id)
    raw_roots = skill_bridge.settings().watched_library_dirs if skill_bridge is not None else (storage.get_settings().watched_library_dirs if hasattr(storage, "get_settings") else [])
    if not (res := can_rename_project_folder(storage, row, {expand_path(r) for r in raw_roots if r and str(r).strip()}))[0]:
        raise ValueError(res[1])
    title_clean = re.sub(r"[\x00]", "", str(new_title if new_title is not None else row.get("title") or "")).strip()
    if not title_clean or not (folder_base := re.sub(r"\s+", " ", re.sub(r"[/:\x00]", "", title_clean)).strip(" .")):
        raise ValueError("A valid non-empty project title is required for folder rename")
    proj_dir, song_folder = expand_path(str(row["project_dir"])), expand_path(str(row.get("song_folder") or row["project_dir"]))
    old_git, old_aliases = (expand_path(str(row["git_dir"])) if row.get("git_dir") else None), (str(row.get("title") or "").strip(), _clean_folder_title(song_folder.name), _clean_folder_title(proj_dir.name))
    if song_folder != proj_dir:
        mid_proj, target_song = song_folder / f"{folder_base} Project", song_folder.parent / folder_base
        if (bad := next((p for s, p in ((proj_dir, mid_proj), (song_folder, target_song)) if p.exists() and not _is_same_path(s, p)), None)) is not None:
            raise ValueError(f"Target folder already exists: {sanitize_tilde(bad)}")
        _safe_rename_dir(proj_dir, mid_proj)
        if (song_folder / ".git").exists() and proj_dir.name != mid_proj.name:
            _git_commit_if_dirty(song_folder, f"rename({title_clean}): Renamed Ableton project folder")
        _safe_rename_dir(song_folder, target_song)
        new_song, new_proj = target_song.resolve(), (target_song / f"{folder_base} Project").resolve()
    else:
        _safe_rename_dir(proj_dir, target_proj := proj_dir.parent / f"{folder_base} Project")
        new_song = new_proj = target_proj.resolve()
    new_git_dir = str(new_song) if (new_song / ".git").exists() else (str(new_proj) if (new_proj / ".git").exists() else (str(old_git) if old_git and old_git.exists() else None))
    data = _read_json_dict(meta_file := new_proj / "project.json") or {**dict(row), "additional_collaborators": list(row.get("collaborators") or [])}
    data["title"], data["updated_at"], data["vault_uid"] = title_clean, utc_now_iso(), str(data.get("vault_uid") or "").strip() or uuid.uuid4().hex[:16]
    for alias in old_aliases:
        append_previous_title(data, alias, title_clean)
    reconcile_als_versions_and_title(new_proj, data, single_track_folder=(song_folder != proj_dir), song_folder=new_song)
    write_json_atomic(meta_file, data)
    if new_git_dir:
        _git_commit_if_dirty(Path(new_git_dir), f"rename({title_clean}): Renamed project folder")
    if skill_bridge is not None:
        skill_bridge.set_finder_tags(new_song, new_proj, str(data.get("status") or row.get("status") or "spark"))
    new_pid = ProjectJsonSync.ingest_project_json(storage, str(new_song), str(new_proj), new_git_dir, force=True)
    with storage.transaction():
        _migrate_and_prune_sqlite(storage, project_id, new_pid, move_notes=True)
        for r in storage.list_raw_project_rows():
            r_pid = str(r.get("project_id") or "")
            if not r_pid or r_pid in (project_id, new_pid):
                continue
            r_pd_raw, r_sf_raw = str(r.get("project_dir") or "").strip(), str(r.get("song_folder") or r.get("project_dir") or "").strip()
            r_pd = expand_path(r_pd_raw) if r_pd_raw else None
            r_sf = expand_path(r_sf_raw) if r_sf_raw else None
            same_old_sf = (r_sf is not None and r_sf == song_folder) or bool(r_sf_raw and Path(r_sf_raw) == song_folder)
            gone_inside = r_pd is not None and (r_pd == song_folder or r_pd.is_relative_to(song_folder)) and not r_pd.exists()
            if same_old_sf or gone_inside:
                _migrate_and_prune_sqlite(storage, r_pid, new_pid, move_notes=True)
    if bounce_indexer is not None:
        bounce_indexer.index_project_bounces(new_pid)
    if watcher_hub is not None:
        watcher_hub.reload_roots()
    return {"ok": True, "old_project_id": project_id, "project_id": new_pid, "song_folder_tilde": sanitize_tilde(new_song), "project_dir_tilde": sanitize_tilde(new_proj), "previous_titles": extract_previous_titles({**data, "title": title_clean})}

def refresh_all_external_bounces(storage: Any, bounce_indexer: Any) -> int:
    """Scan external bounce folders once and re-index bounces for all projects in SQLite."""
    if bounce_indexer is None:
        return 0
    ext_map, pids = bounce_indexer.scan_external_bounces_map(), [str(r["project_id"]).strip() for r in storage.list_raw_project_rows() if str(r.get("project_id") or "").strip()]
    for pid in pids:
        bounce_indexer.index_project_bounces(pid, external_map=ext_map)
    return len(pids)
