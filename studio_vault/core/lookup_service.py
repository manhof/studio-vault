"""Online music catalog metadata lookup and artwork bundler."""

from __future__ import annotations

import http.client
import logging
import os
import shutil
import ssl
import subprocess
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from studio_vault import __version__
from studio_vault.config.paths import expand_path, sanitize_tilde
from studio_vault.core.release_enricher import enrich_single_project
from studio_vault.core.safe_fs import atomic_write_bytes, move_to_trash
from studio_vault.core.skill_bridge import SkillBridge
from studio_vault.storage.json_sync import ProjectJsonSync

logger = logging.getLogger("studio_vault.core")

_ARTWORK_EXTENSIONS: frozenset[str] = frozenset({".jpg", ".jpeg", ".png", ".webp", ".tiff"})


def _download_image_fallback(url: str, dest_path: Path, timeout: float = 12.0) -> bool:
    ctx = ssl.create_default_context()
    req = urllib.request.Request(url, headers={"User-Agent": f"StudioVault/{__version__}"})
    try:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read()
        if len(raw) > 512:
            atomic_write_bytes(dest_path, raw)
            return True
    except (OSError, http.client.HTTPException, ValueError) as exc:
        logger.warning("Artwork download failed from %s: %s", url, exc)
    return False


class LookupService:
    """Queries multi-store public/Keychain catalog APIs and bundles cover artwork."""

    def __init__(self, storage: Any, skill_bridge: SkillBridge) -> None:
        self._storage = storage
        self._skill_bridge = skill_bridge

    def _asset_root(self, row: dict[str, Any]) -> Path:
        proj_dir = Path(str(row["project_dir"])).resolve()
        song_folder = Path(str(row["song_folder"])).resolve()
        watched_roots = {expand_path(r) for r in self._skill_bridge.settings().watched_library_dirs if r}
        return proj_dir if song_folder in watched_roots else song_folder

    def lookup_project(
        self,
        project_id: str,
        title: str | None = None,
        artist: str | None = None,
        apply: bool = False,
        download_cover: bool = False,
        fill_smart_link: bool = False,
        overwrite_existing: bool = False,
        repair_polluted: bool = True,
    ) -> dict[str, Any]:
        """Lookup and optionally apply multi-store catalog metadata for a project."""
        return enrich_single_project(
            self._storage,
            self._skill_bridge,
            project_id,
            title=title,
            artist=artist,
            apply=apply,
            download_cover=download_cover,
            fill_smart_link=fill_smart_link,
            overwrite_existing=overwrite_existing,
            repair_polluted=repair_polluted,
            lookup_service=self,
        )

    def set_project_artwork(self, project_id: str, image_source: str) -> dict[str, Any]:
        """Bundle a local image (APFS CoW) or remote artwork URL into <AssetRoot>/Artwork/."""
        row = self._storage.get_project_row(project_id)
        if row is None:
            raise KeyError(f"Project not found: {project_id}")
        src_raw = (image_source or "").strip()
        if not src_raw:
            raise ValueError("Image path or URL is required.")

        proj_dir = Path(str(row["project_dir"])).resolve()
        art_dir = self._asset_root(row) / "Artwork"
        art_dir.mkdir(parents=True, exist_ok=True)
        is_remote = src_raw.startswith(("http://", "https://"))

        if is_remote:
            dest_path = (art_dir / "cover.jpg").resolve()
            tmp_dest = (art_dir / f".cover_download_{os.getpid()}.jpg").resolve()
            tl = self._skill_bridge.get_lib("track_lookup")
            dl_fn = (lambda u: bool(tl.download_artwork(u, str(tmp_dest)))) if (tl is not None and callable(getattr(tl, "download_artwork", None))) else (lambda u: _download_image_fallback(u, tmp_dest))
            used_src = src_raw
            ok = dl_fn(used_src)
            if not ok and "geo-media.beatport.com/image_size/1400x1400/" in src_raw:
                used_src = src_raw.replace("/image_size/1400x1400/", "/image_size/500x500/")
                ok = dl_fn(used_src)
            if not ok or not tmp_dest.is_file():
                tmp_dest.unlink(missing_ok=True)
                raise RuntimeError("Failed to download remote cover artwork.")
            if dest_path.exists():
                move_to_trash(dest_path)
            os.replace(tmp_dest, dest_path)
            source_record = used_src
        else:
            src_file = expand_path(src_raw)
            if not src_file.is_file():
                raise FileNotFoundError(f"Artwork file not found: {sanitize_tilde(src_file)}")
            ext = src_file.suffix.lower() or ".jpg"
            if ext not in _ARTWORK_EXTENSIONS:
                raise ValueError(f"Unsupported image extension: {ext}")
            dest_path = (art_dir / f"cover{ext}").resolve()
            if src_file.resolve() != dest_path:
                if dest_path.exists():
                    move_to_trash(dest_path)
                cp = subprocess.run(["cp", "-c", str(src_file), str(dest_path)], capture_output=True, check=False)
                if cp.returncode != 0 or not dest_path.is_file():
                    shutil.copy2(src_file, dest_path)
            source_record = sanitize_tilde(src_file)

        rel_art = os.path.relpath(str(dest_path), str(proj_dir))
        now_iso = datetime.now(tz=timezone.utc).isoformat()

        def _mutate_art(payload: dict[str, Any]) -> None:
            payload["artwork"] = {
                "file": rel_art,
                "original_source": source_record,
                "copied_at": now_iso,
            }

        ProjectJsonSync.write_project_json(
            self._storage, project_id, mutator_fn=_mutate_art, status_note=f"Updated cover artwork -> {rel_art}"
        )
        return {"ok": True, "artwork_file": sanitize_tilde(rel_art), "dest_tilde": sanitize_tilde(dest_path)}

    def clear_project_artwork_ref(self, project_id: str) -> dict[str, Any]:
        """Clear artwork metadata reference in project.json without deleting on-disk user files."""
        if self._storage.get_project_row(project_id) is None:
            raise KeyError(f"Project not found: {project_id}")

        def _clear_art(payload: dict[str, Any]) -> None:
            payload["artwork"] = {}

        ProjectJsonSync.write_project_json(
            self._storage, project_id, mutator_fn=_clear_art, status_note="Cleared stale remote artwork reference"
        )
        return {"ok": True, "project_id": project_id, "artwork": {}}
