"""Nondestructive duplicate Ableton project grouping, merging, and unmerging."""

from __future__ import annotations

import json, os, re
from collections import defaultdict, deque
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from studio_vault.config.paths import expand_path, sanitize_tilde, stable_id, write_json_atomic
from studio_vault.config.settings import camelot_for_scale
from studio_vault.core.release_and_mixes import classify_als_mix_type, discover_project_als_files, is_signed_status, resolve_als_disk_map, sanitize_release_date_for_status
from studio_vault.core.store_connectors import normalize_links_dict
from studio_vault.core.watcher_hub import resolve_project_dirs
from studio_vault.storage.connection import utc_now_iso
from studio_vault.storage.json_sync import ProjectJsonSync

_BRACKET_RE = re.compile(r"\s*\[[^\]]*\]")
_PAREN_SUFFIX_RE = re.compile(r"\s*\([^)]*(?:\b(?:extended|radio|original|club|dub|instrumental|inst|acapella|main|vip|remix|rework|edit|bootleg|flip|mashup|version|mix|mixed|master|mastered|pre[-\s]?master|self[-\s]?master|unmastered|stems?|demo|wip|bounce|cut|v\d+(?:\.\d+)?|(?:19|20)\d{2})\b|(?:\d{1,4}[-_/\.]){1,2}\d{2,4})[^)]*\)", re.I)
_HYPHEN_SUFFIX_RE = re.compile(r"\s*[-–—_]+\s*(?:(?:extended|radio|original|club|dub|instrumental|inst|acapella|main|vip)\s*(?:mix|edit|version)?|(?:pre|self|un)?[-\s]*master(?:ed)?|stems?(?:\s+session)?|mix|edit|dub|remix|rework|demo|wip|bounce|v\d+(?:\.\d+)?|\d{1,4}[-/\.]\d{1,2}[-/\.]\d{2,4})\s*$", re.I)
_TRAILING_VER_RE = re.compile(r"(?:\s+|_)+v\d+(?:\.\d+)?\s*$", re.I)
_ARTIST_SPLIT_RE = re.compile(r"(?:\s*[,&+]\s*|(?<=\w)\s+(?:x|vs\.?|with)\s+(?=\w)|(?<=\w)\s+w/\s*(?=\w))", re.I)
_STATUS_RANK: dict[str, int] = {"signed/released": 2, "signed/unreleased": 1}

def normalize_duplicate_base_title(title: str) -> str:
    """Strip mix/master/version/date suffixes and collapse non-alphanumeric whitespace."""
    text = str(title or "").strip()
    for _ in range(6):
        nxt = _TRAILING_VER_RE.sub("", _HYPHEN_SUFFIX_RE.sub("", _PAREN_SUFFIX_RE.sub(" ", _BRACKET_RE.sub(" ", text)))).strip(" -–—_")
        if nxt == text:
            break
        text = nxt
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower()).split()) if text else ""

def _ne(val: Any) -> bool:
    return val is not None and (bool(str(val).strip()) if not isinstance(val, (list, dict, tuple, set)) else bool(val))

def _fill_missing(dst: dict[str, Any], src: Mapping[str, Any], keys: Sequence[str], *, zero_bpm: bool = False) -> None:
    for k in keys:
        cur = dst.get(k)
        if ((not _ne(cur)) or (zero_bpm and k == "bpm" and str(cur).strip() in ("0", "0.0"))) and _ne(src.get(k)):
            dst[k] = src[k]

def _resolve_rel(raw: str, base_dir: Path) -> Path:
    c = str(raw).strip()
    return expand_path(c) if (c.startswith(("~", "/")) or os.path.isabs(c)) else Path(os.path.normpath(os.path.join(str(base_dir), c))).resolve()

def _rel_or_tilde(abs_p: Path, base_dir: Path) -> str:
    try:
        rel = os.path.relpath(str(abs_p), str(base_dir))
        return rel if not rel.startswith(f"..{os.sep}..{os.sep}..") else sanitize_tilde(abs_p)
    except ValueError:
        return sanitize_tilde(abs_p)

def _toks(raw: Any) -> set[str]:
    return {" ".join(p.lower().split()) for p in _ARTIST_SPLIT_RE.split(str(raw or "").strip()) if p and p.strip()} if raw else set()

def _compat(a: Mapping[str, Any], b: Mapping[str, Any]) -> bool:
    sf_a, sf_b = (str(expand_path(x["song_folder"])) if _ne(x.get("song_folder")) else "" for x in (a, b))
    if sf_a and sf_a == sf_b:
        return True
    if (str(a.get("project_type") or "original").lower() in ("dj_mix", "radio_show")) != (str(b.get("project_type") or "original").lower() in ("dj_mix", "radio_show")):
        return False
    return all((not ta or not tb or bool(ta & tb) or any(len(min(x, y, key=len)) >= 4 and (x in y or y in x) for x in ta for y in tb)) for ta, tb in ((_toks(a.get("artist")), _toks(b.get("artist"))), (_toks(a.get("remixer")), _toks(b.get("remixer")))))

def _status_rank(status: Any, settings: Any = None) -> int:
    st = str(status or "").strip().lower()
    if st in _STATUS_RANK:
        return _STATUS_RANK[st]
    return 2 if is_signed_status(st, settings) else 0

def _meta_score(row: Mapping[str, Any], has_thumb: bool, settings: Any = None) -> int:
    rel, art, mast = (row.get(k) if isinstance(row.get(k), dict) else {} for k in ("release", "artwork", "mastering"))
    st = str(row.get("status") or "spark").strip().lower()
    s = sum(1 for k in ("artist", "remixer", "bpm", "scale", "genre", "bounce_date", "engine") if _ne(row.get(k)))
    s += (2 if is_signed_status(st, settings) else (1 if st not in ("", "spark") else 0)) + sum(1 for k in ("label", "album", "catalog_number", "isrc", "upc") if _ne(rel.get(k)))
    s += (1 if sanitize_release_date_for_status(st, rel.get("release_date"), settings) else 0) + sum(1 for v in normalize_links_dict(rel.get("links")).values() if v)
    return s + (2 if (_ne(art.get("file")) or has_thumb) else 0) + sum(1 for k in ("featured_artists", "collaborators", "pinned_files") if _ne(row.get(k))) + (len(mast.get("files") or []) if isinstance(mast.get("files"), list) else 0)

def _rank_key(row: Mapping[str, Any], base_title: str, meta_s: int, als_n: int, b_n: int) -> tuple[Any, ...]:
    raw_t = str(row.get("title") or "").strip()
    clean_t = " ".join(re.sub(r"[^a-z0-9]+", " ", raw_t.lower()).split())
    return (0 if clean_t == base_title else 1, len(re.findall(r"\([^)]*\)|\[[^\]]*\]", raw_t)), max(0, len(clean_t) - len(base_title)), -meta_s, -(als_n + b_n), len(Path(str(row.get("project_dir") or "")).name), str(row.get("project_dir") or "").lower(), str(row.get("project_id") or ""))

def _load_counts(storage: Any, rows: Sequence[Mapping[str, Any]]) -> tuple[dict[str, int], dict[str, int], set[str]]:
    if hasattr(storage, "_conn") and hasattr(storage, "_lock"):
        with storage._lock:
            return ({str(r["project_id"]): int(r["c"]) for r in storage._conn.execute("SELECT project_id, COUNT(*) AS c FROM bounces GROUP BY project_id;").fetchall()},
                    {str(r["project_id"]): int(r["c"]) for r in storage._conn.execute("SELECT project_id, COUNT(*) AS c FROM als_versions GROUP BY project_id;").fetchall()},
                    {str(r["project_id"]) for r in storage._conn.execute("SELECT project_id FROM artwork_thumbs;").fetchall()})
    return {str(r["project_id"]): len(storage.list_bounces(str(r["project_id"]))) for r in rows}, {str(r["project_id"]): len(storage.list_als_versions(str(r["project_id"]))) for r in rows}, set()

def find_duplicate_project_groups(storage: Any) -> dict[str, Any]:
    """Detect probable duplicate Ableton projects sharing base title and song/artist context."""
    rows = storage.list_raw_project_rows()
    cfg = storage.get_settings() if hasattr(storage, "get_settings") else None
    b_cnt, a_cnt, thumbs = _load_counts(storage, rows)
    buckets: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        if base := normalize_duplicate_base_title(str(r.get("title") or "")):
            buckets[base].append(r)
    groups: list[dict[str, Any]] = []
    for base_title, bucket in sorted(buckets.items()):
        visited: set[int] = set()
        for start in (i for i in range(len(bucket)) if len(bucket) >= 2 and i not in visited):
            comp, q = [], deque([start])
            visited.add(start)
            while q:
                comp.append(cur := bucket[q.popleft()])
                for nxt in range(len(bucket)):
                    if nxt not in visited and _compat(cur, bucket[nxt]):
                        visited.add(nxt); q.append(nxt)
            if len(comp) < 2:
                continue
            ranked = []
            for r in comp:
                pid, rel, art = str(r["project_id"]), (r.get("release") if isinstance(r.get("release"), dict) else {}), (r.get("artwork") if isinstance(r.get("artwork"), dict) else {})
                als_n, b_n, m_s = max(a_cnt.get(pid, 0), len(discover_project_als_files(r))), b_cnt.get(pid, 0), _meta_score(r, pid in thumbs, cfg)
                summary = {
                    "project_id": pid, "title": str(r.get("title") or ""), "artist": r.get("artist"), "remixer": r.get("remixer"), "status": str(r.get("status") or "spark"), "project_type": str(r.get("project_type") or "original"),
                    "bpm": r.get("bpm"), "scale": r.get("scale"), "genre": r.get("genre") or rel.get("genre"), "label": rel.get("label"), "release_date": sanitize_release_date_for_status(r.get("status"), rel.get("release_date"), cfg),
                    "als_file": r.get("als_file"), "als_count": als_n, "bounce_count": b_n, "metadata_score": m_s, "has_artwork": bool(_ne(art.get("file")) or pid in thumbs),
                    "links_count": sum(1 for v in normalize_links_dict(rel.get("links")).values() if v), "project_dir_tilde": sanitize_tilde(r["project_dir"]), "song_folder_tilde": sanitize_tilde(r["song_folder"]), "updated_at": str(r.get("updated_at") or ""),
                }
                ranked.append((_rank_key(r, base_title, m_s, als_n, b_n), summary))
            ordered = [{**s, "is_primary_recommended": (i == 0)} for i, (_, s) in enumerate(sorted(ranked, key=lambda p: p[0]))]
            groups.append({"group_key": stable_id(base_title, *sorted(p["project_id"] for p in ordered)), "base_title": base_title, "primary": ordered[0], "secondaries": ordered[1:], "projects": ordered})
    return {"groups": groups, "duplicate_count": len(groups)}

def _load_json_or_row(row: Mapping[str, Any]) -> dict[str, Any]:
    meta_file = Path(str(row.get("meta_path") or (Path(str(row["project_dir"])) / "project.json")))
    if meta_file.is_file():
        try:
            if isinstance(loaded := json.loads(meta_file.read_text(encoding="utf-8")), dict):
                return loaded
        except (OSError, json.JSONDecodeError, ValueError):
            pass
    return {**dict(row), "additional_collaborators": list(row.get("collaborators") or [])}

def _dedup_seq(*groups: Sequence[Any]) -> list[str]:
    out, seen = [], set()
    for seq in groups:
        for raw in (seq or ()):
            if (clean := str(raw or "").strip()) and clean.lower() not in seen:
                seen.add(clean.lower()); out.append(clean)
    return out

def _sync_extra_feedback(storage: Any, pid: str, payloads: Sequence[Mapping[str, Any]]) -> None:
    cur_n, cur_m = storage.list_notes(pid), storage.list_markers(pid)
    n_ids, n_txt = {n.note_id for n in cur_n}, {n.content.strip().lower() for n in cur_n}
    m_ids, m_keys = {m.marker_id for m in cur_m}, {(round(m.timestamp_sec, 2), m.content.strip().lower()) for m in cur_m}
    for p in payloads:
        for it in (p.get("notes") if isinstance(p.get("notes"), list) else ()):
            if isinstance(it, dict) and (body := str(it.get("content") or "").strip()):
                nid = str(it.get("id") or it.get("note_id") or "").strip() or None
                if (nid and nid not in n_ids) or (not nid and body.lower() not in n_txt):
                    n_ids.add(storage.upsert_note(pid, body, str(it.get("category") or "general"), bool(it.get("pinned", False)), bool(it.get("resolved", False)), nid).note_id); n_txt.add(body.lower())
        for it in (p.get("feedback_markers") if isinstance(p.get("feedback_markers"), list) else ()):
            if isinstance(it, dict) and (body := str(it.get("content") or "").strip()):
                mid, ts = (str(it.get("id") or it.get("marker_id") or "").strip() or None), float(it.get("timestamp_sec") or 0.0)
                if (mid and mid not in m_ids) or (not mid and (round(ts, 2), body.lower()) not in m_keys):
                    m_ids.add(storage.upsert_marker(pid, str(it.get("bounce_file") or ""), ts, body, str(it.get("mix_version") or "Original Mix"), str(it.get("category") or "mix"), resolved=bool(it.get("resolved", False)), marker_id=mid).marker_id); m_keys.add((round(ts, 2), body.lower()))

def _union_secondary(data: dict[str, Any], prim_dir: Path, sdata: Mapping[str, Any], sdir: Path, settings: Any = None) -> None:
    _fill_missing(data, sdata, ("artist", "remixer", "bpm", "scale", "camelot", "genre", "bounce_date", "engine"), zero_bpm=True)
    if data.get("scale") and not data.get("camelot"):
        data["camelot"] = camelot_for_scale(str(data["scale"]))
    if _status_rank(sdata.get("status"), settings) > _status_rank(data.get("status"), settings):
        data["status"] = str(sdata.get("status")).strip().lower()
    rel, srel = (dict(data["release"]) if isinstance(data.get("release"), dict) else {}), (sdata.get("release") if isinstance(sdata.get("release"), dict) else {})
    _fill_missing(rel, srel, ("label", "album", "release_date", "catalog_number", "isrc", "upc", "genre"))
    rel["release_date"] = sanitize_release_date_for_status(data.get("status"), rel.get("release_date"), settings)
    p_links, s_links = normalize_links_dict(rel.get("links")), normalize_links_dict(srel.get("links"))
    rel["links"], data["release"] = {lk: (p_links.get(lk) or s_links.get(lk)) for lk in p_links}, rel
    art, sart = (dict(data["artwork"]) if isinstance(data.get("artwork"), dict) else {}), (sdata.get("artwork") if isinstance(sdata.get("artwork"), dict) else {})
    if not _ne(art.get("file")) and _ne(sart.get("file")):
        art["file"] = _rel_or_tilde(_resolve_rel(str(sart["file"]), sdir), prim_dir)
        _fill_missing(art, sart, ("original_source", "copied_at")); data["artwork"] = art
    mast, smast = (dict(data["mastering"]) if isinstance(data.get("mastering"), dict) else {}), (sdata.get("mastering") if isinstance(sdata.get("mastering"), dict) else {})
    _fill_missing(mast, smast, ("target_lufs", "engineer", "notes"))
    if (not _ne(mast.get("type")) or str(mast.get("type")).lower() == "unmastered") and _ne(smast.get("type")):
        mast["type"] = smast["type"]
    mfiles = [dict(f) for f in (mast.get("files") or []) if isinstance(f, dict)]
    seen_mf = {str(_resolve_rel(str(f["file"]), prim_dir)) for f in mfiles if f.get("file")}
    for sf_e in (smast.get("files") or [] if isinstance(smast.get("files"), list) else []):
        if isinstance(sf_e, dict) and sf_e.get("file") and str(abs_f := _resolve_rel(str(sf_e["file"]), sdir)) not in seen_mf:
            seen_mf.add(str(abs_f)); mfiles.append({**sf_e, "file": _rel_or_tilde(abs_f, prim_dir)})
    mast["files"], data["mastering"] = mfiles, mast
    data["featured_artists"] = _dedup_seq(data.get("featured_artists") or [], sdata.get("featured_artists") or [])
    data["additional_collaborators"] = _dedup_seq(data.get("additional_collaborators") or [], data.get("collaborators") or [], sdata.get("additional_collaborators") or [], sdata.get("collaborators") or [])
    data.pop("collaborators", None)

def _refresh_after_edit(storage: Any, bounce_indexer: Any, git_queue: Any, song_folder: Any, proj_dir: Any, git_dir: Any, reason: str) -> str:
    pid = ProjectJsonSync.ingest_project_json(storage, str(song_folder), str(proj_dir), git_dir, force=True)
    if bounce_indexer is not None:
        bounce_indexer.index_project_bounces(pid)
    if git_queue is not None:
        git_queue.schedule(pid, reason)
    return pid

def merge_duplicate_projects(storage: Any, bounce_indexer: Any, git_queue: Any, primary_id: str, secondary_ids: Sequence[str]) -> dict[str, Any]:
    """Non-destructively merge duplicate sibling project folders into primary_id via merged_project_dirs."""
    if (prim_row := storage.get_project_row(primary_id)) is None:
        raise KeyError(f"Primary project not found: {primary_id}")
    if not (clean_sec_ids := list(dict.fromkeys(str(s).strip() for s in (secondary_ids or ()) if s and str(s).strip() and str(s).strip() != primary_id))):
        raise ValueError("At least one secondary project_id is required.")
    if len(sec_rows := [sr for sid in clean_sec_ids if (sr := storage.get_project_row(sid)) is not None]) != len(clean_sec_ids):
        raise KeyError(f"Secondary project not found: {next(s for s in clean_sec_ids if storage.get_project_row(s) is None)}")
    prim_proj_dir, now_iso = expand_path(str(prim_row["project_dir"])), utc_now_iso()
    cfg = storage.get_settings() if hasattr(storage, "get_settings") else None
    sec_bundles = [(sr, _load_json_or_row(sr), expand_path(str(sr["project_dir"]))) for sr in sec_rows]
    with storage.transaction():
        for sr, _, _ in sec_bundles:
            sid = str(sr["project_id"])
            storage._conn.execute("UPDATE OR IGNORE track_notes SET project_id = ? WHERE project_id = ?;", (primary_id, sid))
            storage._conn.execute("UPDATE OR IGNORE feedback_markers SET project_id = ? WHERE project_id = ?;", (primary_id, sid))
            for tbl in ("als_versions", "bounces", "artwork_thumbs", "git_commits_cache", "projects"):
                storage._conn.execute(f"DELETE FROM {tbl} WHERE project_id = ?;", (sid,))
    _sync_extra_feedback(storage, primary_id, [sd for _, sd, _ in sec_bundles])
    for sr, sec_data, sec_dir in sec_bundles:
        write_json_atomic(Path(str(sr.get("meta_path") or (sec_dir / "project.json"))), {**sec_data, "merged_into": primary_id, "updated_at": now_iso})

    def _mutate_primary(data: dict[str, Any]) -> None:
        merged_dirs = list(data.get("merged_project_dirs") or []) if isinstance(data.get("merged_project_dirs"), list) else []
        seen_dirs = {prim_proj_dir, *(expand_path(str(p)) for p in merged_dirs if p and str(p).strip())}
        sources = [dict(s) for s in (data.get("merged_sources") or []) if isinstance(s, dict)] if isinstance(data.get("merged_sources"), list) else []
        seen_src = {str(s.get("project_id") or "") for s in sources}
        for sr, sdata, sdir in sec_bundles:
            _union_secondary(data, prim_proj_dir, sdata, sdir, settings=cfg)
            if sdir not in seen_dirs:
                seen_dirs.add(sdir); merged_dirs.append(sanitize_tilde(sdir))
            if (sid := str(sr["project_id"])) not in seen_src:
                seen_src.add(sid); sources.append({"project_id": sid, "project_dir": sanitize_tilde(sdir), "title": str(sdata.get("title") or sr.get("title") or sdir.name), "merged_at": now_iso})
            for sub_raw in (sdata.get("merged_project_dirs") or ()):
                if sub_raw and str(sub_raw).strip() and (sub_dir := _resolve_rel(str(sub_raw), sdir)).is_dir() and sub_dir not in seen_dirs:
                    seen_dirs.add(sub_dir); merged_dirs.append(sanitize_tilde(sub_dir))
            for sub_src in (sdata.get("merged_sources") or ()):
                if isinstance(sub_src, dict) and (sub_id := str(sub_src.get("project_id") or "")) and sub_id not in seen_src:
                    seen_src.add(sub_id); sources.append(dict(sub_src))
        data["merged_project_dirs"], data["merged_sources"] = merged_dirs, sources
        path_to_key = {p.resolve(): k for k, p in resolve_als_disk_map({"project_dir": str(prim_proj_dir), "merged_project_dirs": merged_dirs}).items()}
        extra_pins, vmap = [], (dict(data["versions"]) if isinstance(data.get("versions"), dict) else {})
        for sr, sdata, sdir in sec_bundles:
            sec_als = str(sdata.get("als_file") or sr.get("als_file") or "").strip() or (next((p.name for p in sorted(sdir.iterdir()) if p.is_file() and p.suffix.lower() == ".als" and not p.name.startswith(".") and ".bak" not in p.name.lower()), "") if sdir.is_dir() else "")
            for raw_fn in _dedup_seq(sdata.get("pinned_files") or [], [sec_als] if sec_als else []):
                key = path_to_key.get((sdir / Path(raw_fn).name).resolve()) or (Path(raw_fn).name if Path(raw_fn).name != str(data.get("als_file") or "") else f"{sdir.name}/{Path(raw_fn).name}")
                extra_pins.append(key); vmap[key] = {**(vmap.get(key) if isinstance(vmap.get(key), dict) else {}), "pinned": True, "mix_type": classify_als_mix_type(key)}
        data["pinned_files"], data["versions"] = _dedup_seq(data.get("pinned_files") or [], extra_pins), vmap

    titles_note = ", ".join(str(sd.get("title") or sr.get("title") or sdir.name) for sr, sd, sdir in sec_bundles)
    ProjectJsonSync.write_project_json(storage, primary_id, mutator_fn=_mutate_primary, status_note=f"Merged duplicate(s): {titles_note}")
    _refresh_after_edit(storage, bounce_indexer, git_queue, prim_row["song_folder"], prim_proj_dir, prim_row.get("git_dir"), f"merged duplicate(s): {titles_note}")
    return {"ok": True, "primary_id": primary_id, "merged_ids": clean_sec_ids, "duplicate_count": find_duplicate_project_groups(storage)["duplicate_count"]}

def unmerge_project_dir(storage: Any, bounce_indexer: Any, git_queue: Any, primary_id: str, merged_dir: str) -> dict[str, Any]:
    """Restore a previously merged sibling project directory as its own independent project."""
    if (prim_row := storage.get_project_row(primary_id)) is None:
        raise KeyError(f"Primary project not found: {primary_id}")
    if not (raw_md := str(merged_dir or "").strip()):
        raise ValueError("merged_dir is required.")
    prim_proj_dir = expand_path(str(prim_row["project_dir"]))
    target_path = _resolve_rel(raw_md, prim_proj_dir)
    if not target_path.is_dir():
        raise FileNotFoundError(f"Merged directory missing on disk: {sanitize_tilde(target_path)}")
    curr_dirs = _load_json_or_row(prim_row).get("merged_project_dirs")
    if not isinstance(curr_dirs, list) or not any(_resolve_rel(str(d), prim_proj_dir) == target_path for d in curr_dirs if d and str(d).strip()):
        raise ValueError(f"Merged directory not found in project: {sanitize_tilde(target_path)}")

    def _mutate_unmerge(data: dict[str, Any]) -> None:
        raw_d = data.get("merged_project_dirs") if isinstance(data.get("merged_project_dirs"), list) else []
        data["merged_project_dirs"] = [d for d in raw_d if d and str(d).strip() and _resolve_rel(str(d), prim_proj_dir) != target_path]
        if isinstance(data.get("merged_sources"), list):
            tsid = stable_id(str(target_path))
            data["merged_sources"] = [s for s in data["merged_sources"] if isinstance(s, dict) and str(s.get("project_id") or "") != tsid and (not s.get("project_dir") or _resolve_rel(str(s["project_dir"]), prim_proj_dir) != target_path)]
        keep_low = {k.lower() for k in resolve_als_disk_map({"project_dir": str(prim_proj_dir), "merged_project_dirs": data["merged_project_dirs"]})}
        keep_fn = lambda k: k.strip().lower() in keep_low or (not k.startswith(f"{target_path.name}/") and not (target_path / Path(k).name).is_file())
        if isinstance(data.get("pinned_files"), list):
            data["pinned_files"] = [pf for pf in data["pinned_files"] if pf and keep_fn(str(pf))]
        if isinstance(data.get("versions"), dict):
            data["versions"] = {k: v for k, v in data["versions"].items() if keep_fn(str(k))}

    ProjectJsonSync.write_project_json(storage, primary_id, mutator_fn=_mutate_unmerge, status_note=f"Unmerged {sanitize_tilde(target_path)}")
    if (sec_meta := target_path / "project.json").is_file():
        try:
            if isinstance(sec_data := json.loads(sec_meta.read_text(encoding="utf-8")), dict):
                sec_data.pop("merged_into", None); sec_data["updated_at"] = utc_now_iso(); write_json_atomic(sec_meta, sec_data)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            raise OSError(f"Failed restoring {sanitize_tilde(sec_meta)}: {exc}") from exc
    watched = [expand_path(r) for r in storage.get_settings().watched_library_dirs if r] if hasattr(storage, "get_settings") else []
    sec_song, _, sec_git = resolve_project_dirs(target_path, next((w for w in watched if w in target_path.parents), None))
    prim_sf = expand_path(str(prim_row["song_folder"]))
    sec_song = prim_sf if (sec_song == target_path and prim_sf != prim_proj_dir and target_path.parent == prim_sf) else sec_song
    _refresh_after_edit(storage, bounce_indexer, git_queue, prim_row["song_folder"], prim_proj_dir, prim_row.get("git_dir"), f"unmerged {target_path.name}")
    return {"ok": True, "primary_id": primary_id, "restored_id": _refresh_after_edit(storage, bounce_indexer, git_queue, sec_song, target_path, sec_git, f"restored {target_path.name}"), "restored_dir": sanitize_tilde(target_path)}
