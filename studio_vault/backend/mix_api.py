"""Radio Show & DJ Mix planned-mix creation, mix metadata helper, and promo material attachments."""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Any

from studio_vault.backend.promo_api import _copy_apfs_or_standard, _unique_dest_path
from studio_vault.config.paths import expand_path, sanitize_tilde, stable_id, write_json_atomic
from studio_vault.core.safe_fs import move_to_trash
from studio_vault.storage.connection import utc_now_iso
from studio_vault.storage.json_sync import ProjectJsonSync

if TYPE_CHECKING:
    from studio_vault.config.settings import AppSettings
    from studio_vault.storage import GitSyncQueue, StudioStorage

_MIX_PROJECT_TYPES: frozenset[str] = frozenset({"dj_mix", "radio_show"})
_PROMO_MATERIALS_DIR = "Promo Materials"
_SAFE_FOLDER_RE = re.compile(r'[/:\\*?"<>|]+')


def merge_mix_meta_patch(data: dict[str, Any], patch: dict[str, Any]) -> None:
    """Merge Radio Show / DJ Mix metadata fields into project.json data while keeping promo_materials."""
    raw_mix = patch.get("mix_meta")
    if not isinstance(raw_mix, dict):
        return
    mix_meta = dict(data["mix_meta"]) if isinstance(data.get("mix_meta"), dict) else {}
    mix_meta.setdefault("promo_materials", [])
    for key in ("guest_mix", "due_date", "aired_date", "tracklist", "promo_materials_url"):
        if key in raw_mix:
            val = raw_mix[key]
            mix_meta[key] = str(val).strip() if val is not None and str(val).strip() else None
    data["mix_meta"] = mix_meta


class MixApiMixin:
    """RPC endpoints for planned mixes and Radio Show / DJ Mix promo materials."""

    storage: StudioStorage
    _settings: AppSettings
    git_queue: GitSyncQueue

    def api_create_planned_mix(
        self,
        title: str,
        project_type: str = "dj_mix",
        due_date: str = "",
        aired_date: str = "",
        guest_mix: str = "",
        tracklist: str = "",
        promo_materials_url: str = "",
        stream_url: str = "",
    ) -> dict[str, Any]:
        """Create a planned DJ Mix / Radio Show project.json before an Ableton .als file exists."""
        clean_title = str(title or "").strip()
        if not clean_title:
            raise ValueError("Mix title cannot be empty.")
        clean_type = str(project_type or "dj_mix").strip().lower()
        if clean_type not in _MIX_PROJECT_TYPES:
            raise ValueError(f"Unsupported mix project_type '{project_type}'.")

        roots = [expand_path(r) for r in getattr(self._settings, "watched_library_dirs", ()) if str(r).strip()]
        if not roots:
            raise ValueError("Configure at least one Studio Folder before creating a planned mix.")
        lib_root = roots[0]
        lib_root.mkdir(parents=True, exist_ok=True)

        folder_base = re.sub(r"\s+", " ", _SAFE_FOLDER_RE.sub("-", clean_title)).strip(" .") or "Planned Mix"
        song_folder = lib_root / folder_base
        idx = 2
        while song_folder.exists():
            song_folder = lib_root / f"{folder_base} ({idx})"
            idx += 1
        song_folder.mkdir(parents=True, exist_ok=True)

        now_iso = utc_now_iso()
        clean_stream = str(stream_url or "").strip() or None
        payload = {
            "title": clean_title,
            "artist": None,
            "remixer": None,
            "project_type": clean_type,
            "status": "dj_mix_planned",
            "bpm": None,
            "scale": "",
            "als_file": None,
            "versions": {},
            "pinned_files": [],
            "release": {"links": {"soundcloud": clean_stream}},
            "mastering": {},
            "artwork": {},
            "mix_meta": {
                "guest_mix": str(guest_mix or "").strip() or None,
                "due_date": str(due_date or "").strip() or None,
                "aired_date": str(aired_date or "").strip() or None,
                "tracklist": str(tracklist or "").strip() or None,
                "promo_materials_url": str(promo_materials_url or "").strip() or None,
                "promo_materials": [],
            },
            "history": [{"status": "dj_mix_planned", "timestamp": now_iso, "note": "Planned mix created"}],
            "created_at": now_iso,
            "updated_at": now_iso,
        }
        write_json_atomic(song_folder / "project.json", payload)
        pid = ProjectJsonSync.ingest_project_json(self.storage, str(song_folder), str(song_folder), None, force=True)
        return self.api_get_project_detail(pid)  # type: ignore[attr-defined]

    def api_attach_promo_material(self, project_id: str, source_path: str, notes: str = "") -> dict[str, Any]:
        """Copy a promo material asset into <Song_Folder>/Promo Materials/ and record it in mix_meta."""
        row = self.storage.get_project_row(project_id)
        if row is None:
            raise KeyError(f"Project not found: {project_id}")
        src = expand_path(source_path)
        if not src.is_file():
            raise FileNotFoundError(f"Promo material file not found: {sanitize_tilde(src)}")

        song_folder = expand_path(str(row["song_folder"]))
        mat_dir = song_folder / _PROMO_MATERIALS_DIR
        mat_dir.mkdir(parents=True, exist_ok=True)
        dest = _unique_dest_path(mat_dir, src.name)
        _copy_apfs_or_standard(src, dest)

        entry = {
            "id": f"pmt_{uuid.uuid4().hex[:8]}",
            "filename": dest.name,
            "rel_path": f"{_PROMO_MATERIALS_DIR}/{dest.name}",
            "uploaded_at": utc_now_iso(),
            "notes": str(notes or "").strip(),
        }

        def _mutate(data: dict[str, Any]) -> None:
            mix_meta = data.setdefault("mix_meta", {})
            if not isinstance(mix_meta, dict):
                mix_meta = {}
                data["mix_meta"] = mix_meta
            items = mix_meta.setdefault("promo_materials", [])
            if not isinstance(items, list):
                items = []
                mix_meta["promo_materials"] = items
            items.append(entry)

        ProjectJsonSync.write_project_json(self.storage, project_id, mutator_fn=_mutate)
        self.git_queue.schedule(project_id, f"Attached promo material {dest.name}")
        return self.api_get_project_detail(project_id)  # type: ignore[attr-defined]

    def api_delete_promo_material(
        self, project_id: str, material_id: str, delete_file: bool = False
    ) -> dict[str, Any]:
        """Detach a promo material record from mix_meta and optionally remove the bundled file."""
        clean_id = str(material_id or "").strip()
        row = self.storage.get_project_row(project_id)
        if row is None:
            raise KeyError(f"Project not found: {project_id}")
        removed_rel: list[str] = []

        def _mutate(data: dict[str, Any]) -> None:
            mix_meta = data.get("mix_meta")
            if not isinstance(mix_meta, dict) or not isinstance(mix_meta.get("promo_materials"), list):
                return
            kept = []
            for item in mix_meta["promo_materials"]:
                if isinstance(item, dict) and str(item.get("id")) == clean_id:
                    if item.get("rel_path"):
                        removed_rel.append(str(item["rel_path"]))
                else:
                    kept.append(item)
            mix_meta["promo_materials"] = kept

        ProjectJsonSync.write_project_json(self.storage, project_id, mutator_fn=_mutate)
        if delete_file and removed_rel:
            song_folder = expand_path(str(row["song_folder"])).resolve()
            for rel in removed_rel:
                cand = (song_folder / rel).resolve()
                if song_folder in cand.parents and cand.is_file():
                    move_to_trash(cand)
        self.git_queue.schedule(project_id, "Removed promo material")
        return self.api_get_project_detail(project_id)  # type: ignore[attr-defined]
