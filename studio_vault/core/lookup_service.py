"""Online music catalog metadata lookup (iTunes/Deezer/MusicBrainz/Discogs) and artwork bundler."""

from __future__ import annotations

import logging
import os
import shutil
import ssl
import subprocess
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from studio_vault.config.paths import expand_path, sanitize_tilde
from studio_vault.config.settings import load_static_defaults
from studio_vault.core.release_and_mixes import should_allow_lookup_release_date
from studio_vault.core.skill_bridge import SkillBridge
from studio_vault.storage.json_sync import ProjectJsonSync

logger = logging.getLogger("studio_vault.core")

_ARTWORK_EXTENSIONS: frozenset[str] = frozenset({".jpg", ".jpeg", ".png", ".webp", ".tiff"})


def _sanitize_lookup_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Recursively sanitize any filesystem path strings in a lookup response."""
    out: dict[str, Any] = {}
    for key, val in payload.items():
        if isinstance(val, str):
            out[key] = val if val.startswith(("http://", "https://")) else sanitize_tilde(val)
        elif isinstance(val, dict):
            out[key] = _sanitize_lookup_payload(val)
        elif isinstance(val, list):
            out[key] = [sanitize_tilde(x) if isinstance(x, str) and not x.startswith(("http://", "https://")) else x for x in val]
        else:
            out[key] = val
    return out


def _download_image_fallback(url: str, dest_path: Path, timeout: float = 12.0) -> bool:
    ctx = ssl.create_default_context()
    req = urllib.request.Request(url, headers={"User-Agent": "StudioVault/0.1.0"})
    try:
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            raw = resp.read()
        if len(raw) > 512:
            with open(dest_path, "wb") as handle:
                handle.write(raw)
            return True
    except (OSError, ValueError) as exc:
        logger.warning("Artwork download failed from %s: %s", url, exc)
    return False


class LookupService:
    """Queries public catalog APIs via lib.track_lookup and bundles cover artwork."""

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
    ) -> dict[str, Any]:
        """Lookup catalog metadata for a project, passing explicit artist to prevent fallback PII."""
        row = self._storage.get_project_row(project_id)
        if row is None:
            raise KeyError(f"Project not found: {project_id}")

        query_title = (title or row.get("title") or "").strip()
        if not query_title:
            raise ValueError("Track title is required for online lookup.")
        # Always pass a non-empty artist string so skill fallback identity is only triggered appropriately
        query_artist = (artist or row.get("artist") or "").strip() or "Unknown Artist"

        tl = self._skill_bridge.get_lib("track_lookup")
        if tl is None:
            return {
                "found": False,
                "title": query_title,
                "artist": query_artist,
                "sources": [],
                "links": {k: None for k in load_static_defaults().get("supported_links", [])},
            }

        raw_res = dict(tl.lookup_track_info(query_title, query_artist))
        if raw_res.get("label"):
            raw_res["label"] = self._skill_bridge.normalize_label(str(raw_res["label"]))
        sanitized = _sanitize_lookup_payload(raw_res)

        allow_date, skip_reason = should_allow_lookup_release_date(row.get("status"), row.get("project_type"))
        if not allow_date and sanitized.get("release_date"):
            sanitized["catalog_release_date"] = sanitized["release_date"]
            sanitized["release_date"] = None
            sanitized["release_date_skipped_reason"] = skip_reason

        if apply and sanitized.get("found"):
            artwork_rel: str | None = None
            art_url = sanitized.get("artwork_url")
            if download_cover and isinstance(art_url, str) and art_url.startswith(("http://", "https://")):
                art_res = self.set_project_artwork(project_id, art_url)
                artwork_rel = art_res.get("artwork_file")

            supported_links = load_static_defaults().get("supported_links", [])

            def _apply_mutation(payload: dict[str, Any]) -> None:
                rel = payload.get("release")
                if not isinstance(rel, dict):
                    rel = {}
                for field_name in ("label", "release_date", "catalog_number", "isrc", "upc", "album"):
                    if field_name == "release_date" and not allow_date:
                        continue
                    if sanitized.get(field_name) and not rel.get(field_name):
                        rel[field_name] = sanitized[field_name]
                links = rel.get("links")
                if not isinstance(links, dict):
                    links = {k: None for k in supported_links}
                for plat, url_val in dict(sanitized.get("links") or {}).items():
                    if url_val and not links.get(plat):
                        links[plat] = url_val
                rel["links"] = links
                payload["release"] = rel

            srcs = ", ".join(sanitized.get("sources") or []) or "Catalog"
            note = f"Online metadata applied ({srcs})"
            ProjectJsonSync.write_project_json(self._storage, project_id, mutator_fn=_apply_mutation, status_note=note)
            sanitized["applied"] = True
            if artwork_rel:
                sanitized["bundled_artwork"] = sanitize_tilde(artwork_rel)
        return sanitized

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
            tl = self._skill_bridge.get_lib("track_lookup")
            ok = bool(tl.download_artwork(src_raw, str(dest_path))) if tl is not None else _download_image_fallback(src_raw, dest_path)
            if not ok:
                raise RuntimeError("Failed to download remote cover artwork.")
            source_record = src_raw
        else:
            src_file = expand_path(src_raw)
            if not src_file.is_file():
                raise FileNotFoundError(f"Artwork file not found: {sanitize_tilde(src_file)}")
            ext = src_file.suffix.lower() or ".jpg"
            if ext not in _ARTWORK_EXTENSIONS:
                raise ValueError(f"Unsupported image extension: {ext}")
            dest_path = (art_dir / f"cover{ext}").resolve()
            if src_file.resolve() != dest_path:
                cp = subprocess.run(["cp", "-c", "-f", str(src_file), str(dest_path)], capture_output=True, check=False)
                if cp.returncode != 0:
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
