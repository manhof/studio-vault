"""Latest project activity synthesis for Track Drawer spotlight and Kanban/Table cards."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any

from studio_vault.config.paths import sanitize_tilde
from studio_vault.types import (
    BounceTrackDTO,
    FeedbackMarkerDTO,
    GitCommitDTO,
    LatestChangeDTO,
    TrackNoteDTO,
    format_timestamp,
)

DIRTY_GIT_NOTICE = "Uncommitted Studio Vault edits pending auto-commit"
_CONVENTIONAL_PREFIX_RE = re.compile(r"^([a-zA-Z_]+)(?:\([^)]*\))?:\s*(.*)$")
_ALS_BRACKET_RE = re.compile(r"^\[([^\]]+\.als)\]\s*(.*)$", re.IGNORECASE)
_COMMIT_KIND_TO_DTO: dict[str, str] = {
    "auto": "als_save", "checkpoint": "checkpoint", "status": "status", "notes": "note",
    "audio": "bounce", "chore": "metadata", "meta": "metadata", "asset": "metadata", "other": "metadata",
}


@dataclass(frozen=True)
class _Candidate:
    epoch: float
    priority: int
    iso_ts: str
    kind: str
    headline: str
    summary: str
    bullets: tuple[str, ...]


def _clean_line(value: Any) -> str:
    if value is None:
        return ""
    raw = str(value)
    return " ".join((sanitize_tilde(raw) if "/" in raw else raw).split())


def _clip(text: str, limit: int = 72) -> str:
    clean = _clean_line(text)
    return clean if len(clean) <= limit else clean[: max(1, limit - 1)].rstrip(" ,;:-•") + "…"


_FRAC_SEC_RE = re.compile(r"\.(\d+)")


@lru_cache(maxsize=4096)
def normalize_iso_timestamp(raw: str | None) -> tuple[float, str]:
    """Parse an ISO-8601 string into (utc_epoch_seconds, canonical_utc_iso)."""
    text = str(raw or "").strip()
    if not text:
        return 0.0, ""
    cand = f"{text[:-1]}+00:00" if text.endswith(("Z", "z")) else text
    if len(cand) == 10 and cand[4] == "-" and cand[7] == "-":
        cand = f"{cand}T00:00:00+00:00"
    elif "." in cand:
        cand = _FRAC_SEC_RE.sub(lambda m: f".{m.group(1)[:6]:0<6}", cand, count=1)
    try:
        dt_utc = datetime.fromisoformat(cand).astimezone(timezone.utc)
        return dt_utc.timestamp(), dt_utc.isoformat(timespec="seconds")
    except (TypeError, ValueError, OverflowError):
        return 0.0, _clean_line(text)


def _parse_commit_subject(subject: str) -> tuple[str, str]:
    clean = _clean_line(subject)
    match = _CONVENTIONAL_PREFIX_RE.match(clean)
    return (match.group(1).lower(), match.group(2).strip()) if match else ("other", clean)


def _strip_als_bracket(line: str) -> tuple[str | None, str]:
    clean = _clean_line(line)
    match = _ALS_BRACKET_RE.match(clean)
    return (match.group(1).strip(), match.group(2).strip()) if match else (None, clean)


def _field(obj: Any, name: str, default: Any = None) -> Any:
    return obj.get(name, default) if isinstance(obj, dict) else getattr(obj, name, default)


def _history_candidate(entry: dict[str, Any], default_als: str, default_status: str) -> _Candidate | None:
    epoch, iso_ts = normalize_iso_timestamp(entry.get("timestamp"))
    raw_als = entry.get("als_changes")
    als_items = [_clean_line(x) for x in raw_als if _clean_line(x)] if isinstance(raw_als, (list, tuple)) else []
    note_txt, st_txt = _clean_line(entry.get("note")), _clean_line(entry.get("status") or default_status)

    if als_items or note_txt.lower().startswith("auto-save:"):
        als_label = (_strip_als_bracket(als_items[0])[0] if als_items else None) or default_als
        headline = f"Ableton Save ({als_label})" if als_label else "Ableton Save"
        bullets = tuple(s for it in als_items[:4] if (s := _strip_als_bracket(it)[1]))
        if not bullets and note_txt:
            rest = note_txt[10:].strip() if note_txt.lower().startswith("auto-save:") else note_txt
            bullets = tuple(p.strip() for p in rest.split(";") if p.strip())[:4]
        lead = bullets[0] if bullets else "Saved project changes"
        return _Candidate(epoch, 1, iso_ts, "als_save", headline, _clip(f"Ableton save: {lead}", 72), bullets)

    if not note_txt and not st_txt:
        return None
    if note_txt:
        headline = note_txt if note_txt.lower().startswith("status") else (
            f"Status -> {st_txt}: {note_txt}" if st_txt else note_txt
        )
        bullets = (note_txt,)
    else:
        headline, bullets = f"Status -> {st_txt}", ()
    return _Candidate(epoch, 1, iso_ts, "status", headline, _clip(headline, 72), bullets)


def _commit_candidate(commit: GitCommitDTO | dict[str, Any], default_als: str) -> _Candidate | None:
    committed_at = str(_field(commit, "committed_at", "") or "")
    subject = _clean_line(_field(commit, "subject", ""))
    bullets_clean = tuple(_clean_line(b) for b in (_field(commit, "bullets", ()) or ()) if _clean_line(b))
    if not committed_at and not subject and not bullets_clean:
        return None

    epoch, iso_ts = normalize_iso_timestamp(committed_at)
    subj_prefix, detail = _parse_commit_subject(subject)
    raw_kind = str(_field(commit, "commit_kind", "") or "").lower()
    dto_kind = _COMMIT_KIND_TO_DTO.get(raw_kind if raw_kind and raw_kind != "other" else subj_prefix, "metadata")

    if not bullets_clean and detail:
        bullets_clean = tuple(p.strip() for p in detail.split(";") if p.strip())[:4] if ";" in detail else (detail,)
    else:
        bullets_clean = bullets_clean[:4]

    if dto_kind == "als_save":
        headline = f"Ableton Save ({default_als})" if default_als else (
            f"Ableton Save: {detail}" if detail else "Ableton Save"
        )
        summary = _clip(f"Ableton save: {bullets_clean[0] if bullets_clean else (detail or 'Saved changes')}", 72)
    elif dto_kind == "checkpoint":
        headline = f"Checkpoint: {detail}" if detail else "Session Checkpoint"
        summary = _clip(f"Checkpoint: {detail or (bullets_clean[0] if bullets_clean else 'Saved')}", 72)
    elif dto_kind == "status":
        headline = detail if detail.lower().startswith("status") else (f"Status: {detail}" if detail else "Status Update")
        summary = _clip(headline, 72)
    elif dto_kind == "note":
        headline = f"Studio Notes: {detail}" if detail else "Studio Notes Updated"
        summary = _clip(detail or headline, 72)
    elif dto_kind == "bounce":
        headline = f"Bounce Commit: {detail}" if detail else "Audio Bounce Committed"
        summary = _clip(f"Bounce: {detail}" if detail else headline, 72)
    else:
        headline = detail or subject or "Metadata Update"
        summary = _clip(headline, 72)

    return _Candidate(epoch, 2, iso_ts, dto_kind, headline, summary, bullets_clean)


def _resolve_last_als(history: list[Any], commits: list[GitCommitDTO]) -> tuple[str | None, str | None, str | None]:
    best_commit: tuple[float, str, str, str | None] | None = None
    for c in commits:
        subj_prefix, detail = _parse_commit_subject(str(_field(c, "subject", "") or ""))
        ckind = str(_field(c, "commit_kind", "") or "").lower()
        if (ckind if ckind and ckind != "other" else subj_prefix) not in ("auto", "checkpoint"):
            continue
        epoch, iso_ts = normalize_iso_timestamp(_field(c, "committed_at", ""))
        c_bullets = [_clean_line(b) for b in (_field(c, "bullets", ()) or ()) if _clean_line(b)]
        summary = _clip("; ".join(c_bullets[:2]) if c_bullets else (detail or "Ableton project snapshot"), 96)
        chash = str(_field(c, "commit_hash", "") or "").strip() or None
        if best_commit is None or epoch > best_commit[0]:
            best_commit = (epoch, iso_ts, summary, chash)

    best_hist: tuple[float, str, str] | None = None
    for item in reversed(history):
        if not isinstance(item, dict) or not isinstance(raw_als := item.get("als_changes"), (list, tuple)):
            continue
        als_lines = [s for x in raw_als if _clean_line(x) and (s := _strip_als_bracket(x)[1])]
        if als_lines:
            epoch, iso_ts = normalize_iso_timestamp(item.get("timestamp"))
            if best_hist is None or epoch > best_hist[0]:
                best_hist = (epoch, iso_ts, _clip("; ".join(als_lines[:2]), 96))

    if best_commit and best_hist:
        if best_commit[0] >= best_hist[0] - 5.0:
            return best_commit[2] or best_hist[2], best_commit[1] or best_hist[1], best_commit[3]
        return best_hist[2], best_hist[1], None
    if best_commit:
        return best_commit[2], best_commit[1], best_commit[3]
    return (best_hist[2], best_hist[1], None) if best_hist else (None, None, None)


def build_latest_change(
    row: dict[str, Any],
    commits: list[GitCommitDTO],
    notes: list[TrackNoteDTO],
    markers: list[FeedbackMarkerDTO],
    bounces: list[BounceTrackDTO],
) -> LatestChangeDTO:
    """Synthesize the newest studio activity plus dual musical .als delta visibility."""
    als_name = os.path.basename(str(row.get("als_file") or "")).strip()
    status_str = _clean_line(row.get("status") or "spark")
    history = row.get("history") if isinstance(row.get("history"), list) else []
    candidates: list[_Candidate] = []

    if commits and (c_cand := _commit_candidate(commits[0], als_name)) is not None:
        candidates.append(c_cand)

    if history:
        if isinstance(history[-1], dict) and (h_last := _history_candidate(history[-1], als_name, status_str)):
            candidates.append(h_last)
        for h_item in reversed(history[:-1]):
            if isinstance(h_item, dict) and h_item.get("als_changes"):
                if (h_als := _history_candidate(h_item, als_name, status_str)) is not None:
                    candidates.append(h_als)
                break

    if markers:
        m = max(markers, key=lambda it: normalize_iso_timestamp(it.updated_at or it.created_at)[0])
        m_epoch, m_iso = normalize_iso_timestamp(m.updated_at or m.created_at)
        m_head = f"Resolved @ {m.timestamp_fmt} [{m.category}]" if m.resolved else f"Feedback @ {m.timestamp_fmt} [{m.category}]"
        m_body, m_tag = _clean_line(m.content), (f"Resolved @ {m.timestamp_fmt}" if m.resolved else f"@ {m.timestamp_fmt}")
        candidates.append(_Candidate(
            m_epoch, 5, m_iso, "feedback", m_head,
            _clip(f"{m_tag}: {m_body}" if m_body else m_head, 72), (m_body,) if m_body else (),
        ))

    if notes:
        n = max(notes, key=lambda it: normalize_iso_timestamp(it.updated_at or it.created_at)[0])
        n_epoch, n_iso = normalize_iso_timestamp(n.updated_at or n.created_at)
        n_head, n_body = f"Track Note [{n.category}]", _clean_line(n.content)
        candidates.append(_Candidate(
            n_epoch, 4, n_iso, "note", n_head,
            _clip(f"Note [{n.category}]: {n_body}" if n_body else n_head, 72), (n_body,) if n_body else (),
        ))

    if bounces:
        b = max(bounces, key=lambda it: normalize_iso_timestamp(it.added_at)[0])
        b_epoch, b_iso = normalize_iso_timestamp(b.added_at)
        disp, spec_line = _clean_line(b.display_name), f"{_clean_line(b.format)} • {_clean_line(b.specs)}".strip(" •")
        candidates.append(_Candidate(
            b_epoch, 3, b_iso, "bounce", f"Bounce Ready: {disp}",
            _clip(f"Bounce: {disp}", 72), (spec_line,) if spec_line else (),
        ))

    _, fb_iso = normalize_iso_timestamp(row.get("updated_at") or row.get("created_at"))
    if candidates:
        dated = [c for c in candidates if c.epoch > 0.0]
        win = max(dated, key=lambda c: (c.epoch, c.priority)) if dated else max(candidates, key=lambda c: c.priority)
        kind, headline, summary, timestamp, bullets = win.kind, win.headline, win.summary, (win.iso_ts or fb_iso), win.bullets[:4]
    else:
        kind, headline = "metadata", f"Status -> {status_str}"
        summary, timestamp, bullets = _clip(headline, 72), fb_iso, ()

    if bool(row.get("dirty_git")):
        bullets = (DIRTY_GIT_NOTICE, *[b for b in bullets if b != DIRTY_GIT_NOTICE][:3])
        if not candidates:
            headline, summary = DIRTY_GIT_NOTICE, _clip(DIRTY_GIT_NOTICE, 72)

    als_sum, als_ts, als_commit = _resolve_last_als(history, commits)
    return LatestChangeDTO(
        kind=kind, headline=headline, summary=summary, timestamp=timestamp, bullets=bullets,
        last_als_summary=als_sum, last_als_timestamp=als_ts, last_als_commit=als_commit,
    )


def summarize_row_last_change(
    history_json: str | None,
    note_info: tuple[str, str] | None,
    marker_info: tuple[str, float, str, int] | None,
    bounce_info: tuple[str, str] | None,
    commit_info: tuple[str, str] | None,
    updated_at: str,
) -> tuple[str, str]:
    """Compute compact (last_change_summary <= 72 chars, last_change_at) for project cards."""
    scored: list[tuple[float, int, str, str]] = []

    if commit_info and commit_info[0]:
        c_epoch, c_iso = normalize_iso_timestamp(commit_info[0])
        c_prefix, c_detail = _parse_commit_subject(commit_info[1])
        c_raw = _clean_line(commit_info[1])
        if c_prefix == "auto":
            c_txt = f"Ableton save: {c_detail}" if c_detail else "Ableton save"
        elif c_prefix == "checkpoint":
            c_txt = f"Checkpoint: {c_detail}" if c_detail else "Session checkpoint"
        elif c_prefix == "audio":
            c_txt = f"Bounce: {c_detail}" if c_detail else "Bounce committed"
        elif c_prefix == "status":
            c_txt = c_detail if c_detail.lower().startswith("status") else f"Status: {c_detail}"
        else:
            c_txt = c_detail or c_raw
        if c_txt:
            scored.append((c_epoch, 2, c_iso, _clip(c_txt, 72)))

    if history_json:
        try:
            parsed_hist = json.loads(history_json)
        except (json.JSONDecodeError, TypeError, ValueError):
            parsed_hist = None
        if isinstance(parsed_hist, list) and parsed_hist and isinstance(parsed_hist[-1], dict):
            if (h_cand := _history_candidate(parsed_hist[-1], "", "")) is not None:
                scored.append((h_cand.epoch, 1, h_cand.iso_ts, h_cand.summary))

    if marker_info and marker_info[0]:
        m_at, m_sec, m_body, m_res = marker_info
        m_epoch, m_iso = normalize_iso_timestamp(m_at)
        prefix = f"Resolved @ {format_timestamp(m_sec)}" if bool(m_res) else f"@ {format_timestamp(m_sec)}"
        clean_m = _clean_line(m_body)
        scored.append((m_epoch, 5, m_iso, _clip(f"{prefix}: {clean_m}" if clean_m else prefix, 72)))

    if note_info and note_info[0]:
        n_epoch, n_iso = normalize_iso_timestamp(note_info[0])
        clean_n = _clean_line(note_info[1])
        scored.append((n_epoch, 4, n_iso, _clip(f"Note: {clean_n}" if clean_n else "Track note", 72)))

    if bounce_info and bounce_info[0]:
        b_epoch, b_iso = normalize_iso_timestamp(bounce_info[0])
        clean_b = _clean_line(bounce_info[1])
        scored.append((b_epoch, 3, b_iso, _clip(f"Bounce: {clean_b}" if clean_b else "Bounce ready", 72)))

    _, fb_iso = normalize_iso_timestamp(updated_at)
    dated = [item for item in scored if item[0] > 0.0]
    if dated:
        best = max(dated, key=lambda item: (item[0], item[1]))
        return best[3], best[2] or fb_iso
    if scored:
        best = max(scored, key=lambda item: item[1])
        return best[3], best[2] or fb_iso
    return ("Project updated", fb_iso) if fb_iso else ("", "")
