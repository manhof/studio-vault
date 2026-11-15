"""Audio player bounces, SQLite waveform peaks cache, and APFS CoW bounce import RPC mixin."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from studio_vault.config.paths import expand_path, sanitize_tilde
from studio_vault.types import BounceTrackDTO
from studio_vault.waveform import extract_pcm_peaks

if TYPE_CHECKING:
    from studio_vault.core import BounceIndexer
    from studio_vault.storage import GitSyncQueue, StudioStorage

logger = logging.getLogger("studio_vault.backend")


class PlayerApiMixin:
    """RPC endpoints for listing bounces, reading/caching waveform peaks, and importing audio."""

    storage: StudioStorage
    bounce_indexer: BounceIndexer
    git_queue: GitSyncQueue

    def api_list_project_bounces(
        self, project_id: str, refresh: bool = False
    ) -> list[BounceTrackDTO]:
        if self.storage.get_project_row(project_id) is None:
            raise KeyError(f"Project not found: {project_id}")
        if refresh:
            return self.bounce_indexer.index_project_bounces(project_id)
        return self.storage.list_bounces(project_id)

    def api_peaks_get(self, bounce_id: str, bins: int = 800) -> dict[str, Any]:
        safe_bins = max(16, min(4096, int(bins or 800)))
        row = self.storage.get_bounce_row(bounce_id)
        if row is None:
            raise KeyError(f"Bounce not found: {bounce_id}")

        content_key = str(row["content_key"])
        is_pcm = bool(row["pcm"])
        cached = self.storage.get_peaks(content_key)
        if cached is not None and (len(cached) == safe_bins or not is_pcm):
            return {"hit": True, "pcm": is_pcm, "peaks": list(cached)}

        if is_pcm:
            audio_path = expand_path(str(row["file_path"]))
            if audio_path.is_file():
                try:
                    extracted = extract_pcm_peaks(audio_path, bins=safe_bins)
                    self.storage.put_peaks(content_key, extracted, bin_count=len(extracted))
                    return {"hit": True, "pcm": True, "peaks": list(extracted)}
                except (OSError, ValueError) as exc:
                    logger.warning(
                        "PCM peak extraction failed for %s: %s",
                        sanitize_tilde(audio_path),
                        exc,
                    )

        return {"hit": False, "pcm": is_pcm, "peaks": []}

    def api_peaks_put(self, bounce_id: str, peaks: list[int]) -> dict[str, Any]:
        row = self.storage.get_bounce_row(bounce_id)
        if row is None:
            raise KeyError(f"Bounce not found: {bounce_id}")
        if not isinstance(peaks, (list, tuple)) or not peaks:
            raise ValueError("peaks must be a non-empty list of integers")
        clamped = bytes(max(0, min(255, int(round(float(val))))) for val in peaks)
        self.storage.put_peaks(str(row["content_key"]), clamped, bin_count=len(clamped))
        return {"ok": True, "bounce_id": bounce_id, "bins": len(clamped)}

    def api_import_bounce(
        self,
        project_id: str,
        src_path: str,
        mix_version: str = "Original Mix",
        master_type: str = "pre-master",
    ) -> BounceTrackDTO:
        dto = self.bounce_indexer.import_bounce_apfs(
            project_id,
            src_path,
            mix_version=mix_version,
            master_type=master_type,
        )
        self.git_queue.schedule(project_id, f"imported {master_type} ({mix_version})")
        return dto
