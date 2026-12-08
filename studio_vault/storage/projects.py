"""Project cards, .als version rows, health state, and cached Git commits CRUD."""

from __future__ import annotations

import json
import sqlite3
import threading
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

from studio_vault.config.paths import expand_path, sanitize_tilde, stable_id
from studio_vault.config.settings import camelot_for_scale
from studio_vault.core.activity_summary import summarize_row_last_change
from studio_vault.core.credit_normalizer import (
    build_sibling_credit_map, filter_cards_by_collaborators,
    infer_primary_artist_from_rows, normalize_project_credits,
)
from studio_vault.core.release_and_mixes import sanitize_release_date_for_status, summarize_row_mixes
from studio_vault.storage.connection import utc_now_iso
from studio_vault.types import AlsVersionDTO, ProjectCardSummary

_PROJECT_COLS = (
    "project_id, song_folder, project_dir, git_dir, meta_path, "
    "title, artist, remixer, project_type, status, bpm, scale, camelot, "
    "genre, bounce_date, als_file, iteration, engine, "
    "featured_artists_json, collaborators_json, pinned_files_json, "
    "release_json, mastering_meta_json, artwork_json, history_json, "
    "demo_submissions_json, promo_reports_json, mix_meta_json, lyrics_json, is_bootleg, "
    "meta_mtime_ns, meta_sha256, health_status, health_json, dirty_git, "
    "created_at, updated_at"
)
_PROJECT_UPDATE_SET = ", ".join(
    f"{c.strip()} = excluded.{c.strip()}" for c in _PROJECT_COLS.split(",") if c.strip() != "project_id"
)
_SEARCH_COLS = (
    "p.title", "p.artist", "p.remixer", "p.genre", "p.scale", "p.camelot",
    "p.featured_artists_json", "p.collaborators_json", "p.release_json", "p.lyrics_json",
)


def _parse_json(raw: str | None, fallback: Any) -> Any:
    try:
        return json.loads(raw) if raw else fallback
    except (json.JSONDecodeError, TypeError, ValueError):
        return fallback


def _dump_json(val: Any, fallback: Any) -> str:
    if isinstance(val, str):
        try:
            json.loads(val)
            return val
        except (json.JSONDecodeError, TypeError, ValueError):
            pass
    return json.dumps(val if val is not None else fallback, ensure_ascii=False)


def _to_float_or_none(val: Any) -> float | None:
    try:
        return float(val) if val not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _row_to_als_dto(r: sqlite3.Row) -> AlsVersionDTO:
    return AlsVersionDTO(
        filename=str(r["filename"]), mix_type=str(r["mix_type"] or "Main / Original Mix"),
        iteration=r["iteration"], bpm=r["bpm"], scale=r["scale"],
        is_active=bool(r["is_active"]), is_pinned=bool(r["is_pinned"]),
        previous_iterations=tuple(str(x) for x in _parse_json(r["prev_iterations_json"], [])),
        last_modified=r["last_modified"],
    )


def _decode_project_row(row: sqlite3.Row) -> dict[str, Any]:
    return {
        **dict(row),
        "featured_artists": list(_parse_json(row["featured_artists_json"], [])),
        "collaborators": list(_parse_json(row["collaborators_json"], [])),
        "pinned_files": list(_parse_json(row["pinned_files_json"], [])),
        "release": dict(_parse_json(row["release_json"], {})),
        "mastering": dict(_parse_json(row["mastering_meta_json"], {})),
        "artwork": dict(_parse_json(row["artwork_json"], {})),
        "history": list(_parse_json(row["history_json"], [])),
        "demo_submissions": list(_parse_json(row["demo_submissions_json"], [])) if "demo_submissions_json" in row.keys() else [],
        "promo_reports": list(_parse_json(row["promo_reports_json"], [])) if "promo_reports_json" in row.keys() else [],
        "mix_meta": dict(_parse_json(row["mix_meta_json"], {})) if "mix_meta_json" in row.keys() else {},
        "lyrics": dict(_parse_json(row["lyrics_json"], {})) if "lyrics_json" in row.keys() else {},
        "is_bootleg": bool(row["is_bootleg"]) if "is_bootleg" in row.keys() else (str(row["project_type"] or "").strip().lower() == "bootleg"),
        "health": dict(_parse_json(row["health_json"], {})),
        "dirty_git": bool(row["dirty_git"]),
        "project_dir_tilde": sanitize_tilde(str(row["project_dir"])),
        "song_folder_tilde": sanitize_tilde(str(row["song_folder"])),
    }


def _add_lower_filter(clauses: list[str], params: list[Any], col: str, scalar: str | None, seq: Sequence[str] | None) -> None:
    vals = [str(v).strip().lower() for v in (seq or ()) if v and str(v).strip()]
    if scalar and scalar.strip() and scalar.strip().lower() not in vals:
        vals.append(scalar.strip().lower())
    if vals:
        clauses.append(f"LOWER({col}) IN ({', '.join('?' for _ in vals)})")
        params.extend(vals)


class ProjectStorageMixin:
    """Mixin for projects, als_versions, and git_commits_cache tables."""

    _conn: sqlite3.Connection
    _lock: threading.RLock

    def upsert_project_record(self, record: dict[str, Any], versions: list[dict[str, Any]]) -> None:
        proj_dir = str(expand_path(record["project_dir"]))
        song_folder = str(expand_path(record.get("song_folder") or proj_dir))
        git_dir = str(expand_path(record["git_dir"])) if record.get("git_dir") else None
        meta_path = str(expand_path(record.get("meta_path") or (Path(proj_dir) / "project.json")))
        project_id = str(record.get("project_id") or stable_id(proj_dir))
        now_iso, scale = utc_now_iso(), (record.get("scale") or None)
        camelot = record.get("camelot") or camelot_for_scale(scale)
        rel_obj = record.get("release") if isinstance(record.get("release"), dict) else _parse_json(record.get("release_json"), {})
        genre = record.get("genre") or (rel_obj.get("genre") if isinstance(rel_obj, dict) else None)
        als_file = record.get("als_file") or record.get("active_als") or None
        collab_raw = record.get("collaborators", record.get("additional_collaborators", record.get("collaborators_json")))

        with self.transaction():  # type: ignore[attr-defined]
            ex = self._conn.execute(
                "SELECT health_status, health_json, dirty_git, created_at FROM projects WHERE project_id = ?;", (project_id,)
            ).fetchone()
            health_status = record.get("health_status") or (ex["health_status"] if ex else "unknown")
            health_json = (
                _dump_json(record["health"], {}) if "health" in record
                else record.get("health_json") or (ex["health_json"] if ex else None)
            )
            final_dirty = int(bool(record["dirty_git"])) if "dirty_git" in record else (int(ex["dirty_git"]) if ex else 0)
            created_at = str(record.get("created_at") or (ex["created_at"] if ex and ex["created_at"] else now_iso))
            updated_at = str(record.get("updated_at") or now_iso)

            self._conn.execute(
                f"INSERT INTO projects ({_PROJECT_COLS}) VALUES ({', '.join(['?'] * 37)}) "
                f"ON CONFLICT(project_id) DO UPDATE SET {_PROJECT_UPDATE_SET};",
                (
                    project_id, song_folder, proj_dir, git_dir, meta_path,
                    str(record.get("title") or Path(song_folder).name), record.get("artist"), record.get("remixer"),
                    str(record.get("project_type") or "original"), str(record.get("status") or "spark"),
                    _to_float_or_none(record.get("bpm")), scale, camelot,
                    genre, record.get("bounce_date"), als_file, record.get("iteration"), record.get("engine"),
                    _dump_json(record.get("featured_artists", record.get("featured_artists_json")), []),
                    _dump_json(collab_raw, []), _dump_json(record.get("pinned_files", record.get("pinned_files_json")), []),
                    _dump_json(rel_obj, {}), _dump_json(record.get("mastering", record.get("mastering_meta_json")), {}),
                    _dump_json(record.get("artwork", record.get("artwork_json")), {}),
                    _dump_json(record.get("history", record.get("history_json")), []),
                    _dump_json(record.get("demo_submissions", record.get("demo_submissions_json")), []),
                    _dump_json(record.get("promo_reports", record.get("promo_reports_json")), []),
                    _dump_json(record.get("mix_meta", record.get("mix_meta_json")), {}),
                    _dump_json(record.get("lyrics", record.get("lyrics_json")), {}),
                    int(bool(record.get("is_bootleg")) or str(record.get("project_type") or "").strip().lower() == "bootleg"),
                    record.get("meta_mtime_ns"), record.get("meta_sha256"),
                    health_status, health_json, final_dirty, created_at, updated_at,
                ),
            )
            self._conn.execute("DELETE FROM als_versions WHERE project_id = ?;", (project_id,))
            for ver in versions:
                if not (fname := str(ver.get("filename") or "").strip()):
                    continue
                prev_list = ver.get("previous_iterations", ver.get("prev_iterations"))
                self._conn.execute(
                    "INSERT INTO als_versions (project_id, filename, mix_type, iteration, bpm, scale, "
                    "is_active, is_pinned, prev_iterations_json, last_modified) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);",
                    (
                        project_id, fname, str(ver.get("mix_type") or "Main / Original Mix"), ver.get("iteration"),
                        str(ver["bpm"]) if ver.get("bpm") is not None else None, ver.get("scale"),
                        int(bool(ver.get("is_active", fname == als_file))),
                        int(bool(ver.get("is_pinned", ver.get("pinned", False)))),
                        _dump_json(list(prev_list) if prev_list else [], []), ver.get("last_modified"),
                    ),
                )

    def list_project_cards(
        self, status: str | None = None, project_type: str | None = None,
        search: str | None = None, only_open_feedback: bool = False,
        statuses: Sequence[str] | None = None, project_types: Sequence[str] | None = None,
        collaborators: Sequence[str] | None = None, collab_mode: str = "any",
    ) -> list[ProjectCardSummary]:
        clauses, params = ["1=1"], []
        _add_lower_filter(clauses, params, "p.status", status, statuses)
        _add_lower_filter(clauses, params, "p.project_type", project_type, project_types)
        if search and search.strip():
            like_q = f"%{search.strip().lower()}%"
            clauses.append("(" + " OR ".join(f"LOWER(COALESCE({c}, '')) LIKE ?" for c in _SEARCH_COLS) + ")")
            params.extend([like_q] * len(_SEARCH_COLS))
        if only_open_feedback:
            clauses.append("EXISTS (SELECT 1 FROM feedback_markers fm0 WHERE fm0.project_id = p.project_id AND fm0.resolved = 0)")

        query = (
            "WITH ln AS (SELECT project_id, updated_at, content, ROW_NUMBER() OVER (PARTITION BY project_id "
            " ORDER BY updated_at DESC, created_at DESC) AS rn FROM track_notes), "
            "lm AS (SELECT project_id, updated_at, timestamp_sec, content, resolved, ROW_NUMBER() OVER ("
            " PARTITION BY project_id ORDER BY updated_at DESC, created_at DESC) AS rn FROM feedback_markers), "
            "lb AS (SELECT project_id, added_at, COALESCE(NULLIF(display_name, ''), bounce_file_key, '') AS b_name, "
            " ROW_NUMBER() OVER (PARTITION BY project_id ORDER BY added_at DESC, mtime_ns DESC) AS rn "
            " FROM bounces WHERE COALESCE(added_at, '') != ''), "
            "lc AS (SELECT project_id, committed_at, subject, ROW_NUMBER() OVER (PARTITION BY project_id "
            " ORDER BY seq_order ASC, committed_at DESC) AS rn FROM git_commits_cache WHERE COALESCE(committed_at, '') != '') "
            "SELECT p.*, (SELECT COUNT(*) FROM bounces b WHERE b.project_id = p.project_id) AS bounce_count, "
            "(SELECT b2.bounce_id FROM bounces b2 WHERE b2.project_id = p.project_id "
            " ORDER BY CASE b2.source_kind WHEN 'managed_master' THEN 0 WHEN 'project_demo' THEN 1 ELSE 2 END ASC, "
            " b2.pcm DESC, b2.mtime_ns DESC LIMIT 1) AS primary_bounce_id, "
            "(SELECT COUNT(*) FROM feedback_markers fm WHERE fm.project_id = p.project_id AND fm.resolved = 0) AS open_feedback_count, "
            "(SELECT COUNT(*) FROM feedback_markers fm2 WHERE fm2.project_id = p.project_id) AS total_feedback_count, "
            "(SELECT COUNT(*) FROM track_notes tn WHERE tn.project_id = p.project_id) AS note_count, "
            "EXISTS (SELECT 1 FROM artwork_thumbs at WHERE at.project_id = p.project_id) AS has_thumb, "
            "ln.updated_at AS ln_at, ln.content AS ln_body, lm.updated_at AS lm_at, lm.timestamp_sec AS lm_sec, "
            "lm.content AS lm_body, lm.resolved AS lm_res, lb.added_at AS lb_at, lb.b_name AS lb_name, "
            "lc.committed_at AS lc_at, lc.subject AS lc_subj FROM projects p "
            "LEFT JOIN ln ON ln.project_id = p.project_id AND ln.rn = 1 "
            "LEFT JOIN lm ON lm.project_id = p.project_id AND lm.rn = 1 "
            "LEFT JOIN lb ON lb.project_id = p.project_id AND lb.rn = 1 "
            "LEFT JOIN lc ON lc.project_id = p.project_id AND lc.rn = 1 "
            f"WHERE {' AND '.join(clauses)} ORDER BY COALESCE(p.updated_at, '') DESC, LOWER(COALESCE(p.title, '')) ASC;"
        )
        with self._lock:
            rows = self._conn.execute(query, tuple(params)).fetchall()
            credit_rows = rows if len(clauses) == 1 else self._conn.execute(
                "SELECT song_folder, artist, remixer, featured_artists_json, collaborators_json FROM projects;"
            ).fetchall()
            ver_rows = self._conn.execute("SELECT * FROM als_versions ORDER BY is_active DESC, is_pinned DESC, filename ASC;").fetchall() if rows else []

        vers_by_pid: dict[str, list[AlsVersionDTO]] = defaultdict(list)
        for vr in ver_rows:
            vers_by_pid[str(vr["project_id"])].append(_row_to_als_dto(vr))

        cfg = get_cfg() if callable(get_cfg := getattr(self, "get_settings", None)) else None
        prim, aliases = (cfg.primary_artist.strip() if cfg else ""), (tuple(cfg.primary_artist_aliases) if cfg else ())
        if cfg is not None and not prim and credit_rows and (inferred := infer_primary_artist_from_rows(credit_rows)):
            prim = cfg.primary_artist = inferred
            if not getattr(self, "read_only", False) and callable(save_cfg := getattr(self, "save_settings", None)):
                save_cfg(cfg)
        sib_map = build_sibling_credit_map(credit_rows)

        cards: list[ProjectCardSummary] = []
        for r in rows:
            pid, status_str = str(r["project_id"]), str(r["status"] or "spark")
            rel, art = _parse_json(r["release_json"], {}), _parse_json(r["artwork_json"], {})
            rel_d = rel if isinstance(rel, dict) else {}
            norm = normalize_project_credits(r, prim, aliases, sib_map.get(str(r["song_folder"] or "")))
            mix_count, pinned_mixes = summarize_row_mixes(r, vers_by_pid.get(pid, ()))
            last_sum, last_at = summarize_row_last_change(
                r["history_json"], (str(r["ln_at"]), str(r["ln_body"] or "")) if r["ln_at"] else None,
                (str(r["lm_at"]), float(r["lm_sec"] or 0.0), str(r["lm_body"] or ""), int(r["lm_res"] or 0)) if r["lm_at"] else None,
                (str(r["lb_at"]), str(r["lb_name"] or "")) if r["lb_at"] else None,
                (str(r["lc_at"]), str(r["lc_subj"] or "")) if r["lc_at"] else None, str(r["updated_at"] or ""),
            )
            cards.append(ProjectCardSummary(
                project_id=pid, title=norm.title, artist=norm.artist,
                featured_artists=norm.featured_artists, collaborators=norm.collaborators, remixer=norm.remixer,
                project_type=str(r["project_type"] or "original"), status=status_str,
                bpm=norm.bpm, scale=norm.scale, camelot=norm.camelot, genre=r["genre"] or rel_d.get("genre"),
                album=rel_d.get("album"), label=rel_d.get("label"),
                release_date=sanitize_release_date_for_status(status_str, rel_d.get("release_date"), cfg),
                bounce_date=r["bounce_date"], active_als=r["als_file"], iteration=r["iteration"], engine=r["engine"],
                mix_count=mix_count, bounce_count=int(r["bounce_count"] or 0), primary_bounce_id=r["primary_bounce_id"],
                has_artwork=bool((isinstance(art, dict) and art.get("file")) or r["has_thumb"]),
                open_feedback_count=int(r["open_feedback_count"] or 0), total_feedback_count=int(r["total_feedback_count"] or 0),
                note_count=int(r["note_count"] or 0), health_status=str(r["health_status"] or "unknown"),
                dirty_git=bool(r["dirty_git"]), project_dir_tilde=sanitize_tilde(str(r["project_dir"])),
                song_folder_tilde=sanitize_tilde(str(r["song_folder"])), updated_at=str(r["updated_at"] or ""),
                last_change_summary=last_sum, last_change_at=last_at,
                user_role=norm.user_role, collaborator_pool=norm.collaborator_pool, pinned_mixes=pinned_mixes,
                is_bootleg=bool(("is_bootleg" in r.keys() and r["is_bootleg"]) or str(r["project_type"] or "").strip().lower() == "bootleg"),
            ))
        return filter_cards_by_collaborators(cards, collaborators, collab_mode) if collaborators else cards

    def list_raw_project_rows(self) -> list[dict[str, Any]]:
        with self._lock:
            return [_decode_project_row(r) for r in self._conn.execute("SELECT * FROM projects ORDER BY project_id ASC;").fetchall()]

    def get_project_row(self, project_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM projects WHERE project_id = ?;", (project_id,)).fetchone()
        return _decode_project_row(row) if row is not None else None

    def get_project_by_dir(self, project_dir: str) -> dict[str, Any] | None:
        resolved = str(expand_path(project_dir))
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM projects WHERE project_dir = ? OR song_folder = ? ORDER BY CASE WHEN project_dir = ? THEN 0 ELSE 1 END ASC LIMIT 1;",
                (resolved, resolved, resolved),
            ).fetchone()
        return _decode_project_row(row) if row is not None else None

    def list_als_versions(self, project_id: str) -> list[AlsVersionDTO]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM als_versions WHERE project_id = ? ORDER BY is_active DESC, is_pinned DESC, filename ASC;", (project_id,)).fetchall()
        return [_row_to_als_dto(r) for r in rows]

    def set_project_dirty_git(self, project_id: str, dirty: bool) -> None:
        with self.transaction():  # type: ignore[attr-defined]
            self._conn.execute("UPDATE projects SET dirty_git = ? WHERE project_id = ?;", (int(bool(dirty)), project_id))

    def update_project_health(self, project_id: str, health_status: str, health_payload: dict[str, Any]) -> None:
        with self.transaction():  # type: ignore[attr-defined]
            self._conn.execute("UPDATE projects SET health_status = ?, health_json = ? WHERE project_id = ?;", (str(health_status), _dump_json(health_payload, {}), project_id))

    def cache_git_commits(self, project_id: str, commits: list[dict[str, Any]]) -> None:
        with self.transaction():  # type: ignore[attr-defined]
            self._conn.execute("DELETE FROM git_commits_cache WHERE project_id = ?;", (project_id,))
            for idx, raw in enumerate(commits):
                item = asdict(raw) if is_dataclass(raw) and not isinstance(raw, type) else dict(raw)
                if not (chash := str(item.get("commit_hash") or "").strip()):
                    continue
                bullets = item.get("bullets")
                diff_payload = list(bullets) if bullets is not None else (item.get("semantic_diff") or [])
                self._conn.execute(
                    "INSERT INTO git_commits_cache (project_id, commit_hash, committed_at, author, subject, body, commit_kind, semantic_diff_json, seq_order) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);",
                    (project_id, chash, str(item.get("committed_at") or ""), str(item.get("author") or ""), str(item.get("subject") or ""), str(item.get("body") or ""), str(item.get("commit_kind") or "other"), _dump_json(diff_payload, []), idx),
                )

    def get_cached_git_commits(self, project_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM git_commits_cache WHERE project_id = ? ORDER BY seq_order ASC, committed_at DESC;", (project_id,)).fetchall()
        return [
            {
                "commit_hash": str(r["commit_hash"]), "short_hash": str(r["commit_hash"])[:7],
                "committed_at": str(r["committed_at"] or ""), "author": str(r["author"] or ""),
                "subject": str(r["subject"] or ""), "body": str(r["body"] or ""), "commit_kind": str(r["commit_kind"] or "other"),
                "bullets": list(b) if isinstance(b := _parse_json(r["semantic_diff_json"], []), list) else [],
            }
            for r in rows
        ]

    def delete_missing_projects(self, valid_ids: set[str]) -> int:
        with self.transaction():  # type: ignore[attr-defined]
            cur = self._conn.execute("DELETE FROM projects;") if not valid_ids else self._conn.execute(f"DELETE FROM projects WHERE project_id NOT IN ({', '.join('?' for _ in valid_ids)});", tuple(valid_ids))
            return int(cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0)
