"""Standalone Ableton .als XML snapshot/diff engine, Save auto-commit, and Finder color tagging."""

from __future__ import annotations

import gzip, io, logging, math, os, plistlib, subprocess
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from studio_vault.config.paths import sanitize_tilde, write_json_atomic
from studio_vault.config.settings import load_static_defaults
from studio_vault.config.statuses import FINDER_TAG_IDS

logger = logging.getLogger("studio_vault.core.standalone")
_NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


def read_als_xml(als_path: str | Path) -> ET.Element:
    """Parse a gzip-compressed Ableton .als file into an XML ElementTree root."""
    with gzip.open(als_path, "rb") as handle:
        return ET.parse(handle).getroot()


def _format_pan(pan_raw: Any) -> str:
    try:
        val = float(pan_raw)
    except (TypeError, ValueError):
        return str(pan_raw)
    if abs(val) < 0.01:
        return "C"
    pct = int(round(abs(val) * 50))
    return f"{pct}L" if val < 0 else f"{pct}R"


def _scale_name(root_num: str | None, scale_val: str | None) -> str:
    if root_num is None or scale_val is None or not str(scale_val).strip():
        return ""
    try:
        note = _NOTE_NAMES[int(root_num) % 12]
        raw = str(scale_val).strip()
        scales = load_static_defaults().get("scale_types") or {}
        if raw in scales:
            kind = str(scales[raw])
        elif not raw.lstrip("-").isdigit():
            kind = raw
        else:
            kind = f"Scale#{raw}"
        return f"{note} {kind}"
    except (TypeError, ValueError):
        return ""


def _first_elem(parent: ET.Element, *paths: str) -> ET.Element | None:
    for p in paths:
        if (el := parent.find(p)) is not None:
            return el
    return None


def _device_label(dev_elem: ET.Element, *, master: bool = False) -> str:
    user_el = dev_elem.find("./UserName")
    u_label = user_el.attrib.get("Value", "").strip() if user_el is not None else ""
    plug = _first_elem(
        dev_elem,
        ".//PluginDesc/VstPluginInfo/PlugName",
        ".//PluginDesc/Vst3PluginInfo/Name",
        ".//PluginDesc/AuPluginInfo/Name",
    )
    if plug is not None and plug.attrib.get("Value"):
        p_val = plug.attrib["Value"].strip()
        return f"Plugin: {p_val}" if master else f"Plugin '{p_val}'"
    if u_label:
        return f"{dev_elem.tag} ({u_label})"
    return dev_elem.tag


def parse_als_snapshot(xml_root: ET.Element) -> dict[str, Any]:
    """Extract lightweight musical state snapshot (tempo, scale, plugins, mixer, automation)."""
    snap: dict[str, Any] = {
        "tempo": None, "scale": "", "engine": xml_root.attrib.get("Creator", "Ableton Live"),
        "master_devices": [], "tracks": {},
    }
    liveset = xml_root.find("LiveSet")
    if liveset is None:
        return snap
    main_track = _first_elem(liveset, "MainTrack", "MasterTrack")
    if main_track is not None:
        tempo_el = main_track.find(".//Tempo/Manual")
        if tempo_el is not None and tempo_el.attrib.get("Value"):
            try:
                snap["tempo"] = round(float(tempo_el.attrib["Value"]), 1)
            except ValueError:
                pass
        snap["master_devices"] = [
            _device_label(d, master=True) for d in main_track.findall("./DeviceChain/DeviceChain/Devices/*")
        ]
    if (scale_el := liveset.find("ScaleInformation")) is not None:
        r_el, n_el = scale_el.find("Root"), scale_el.find("Name")
        if r_el is not None and n_el is not None:
            snap["scale"] = _scale_name(r_el.attrib.get("Value"), n_el.attrib.get("Value"))

    for track in liveset.findall("./Tracks/*"):
        name_el = track.find("./Name/EffectiveName")
        t_name = name_el.attrib.get("Value", "Unnamed") if name_el is not None else "Unnamed"
        devices, bufs = [], {}
        for idx, dev in enumerate(track.findall("./DeviceChain/DeviceChain/Devices/*")):
            lbl = _device_label(dev, master=False)
            devices.append(lbl)
            buf = dev.find(".//Buffer")
            if buf is not None and buf.text:
                bufs[f"{idx}:{lbl}"] = len(buf.text)
        vol_db = None
        vol_el = track.find("./DeviceChain/Mixer/Volume/Manual")
        if vol_el is not None and vol_el.attrib.get("Value"):
            try:
                v = float(vol_el.attrib["Value"])
                vol_db = round(20.0 * math.log10(v), 1) if v > 0.0001 else -999.0
            except ValueError:
                pass
        pan_el = track.find("./DeviceChain/Mixer/Pan/Manual")
        spk_el = track.find("./DeviceChain/Mixer/Speaker/Manual")
        solo_el = track.find("./DeviceChain/Mixer/SoloSink")
        clips_count = sum(
            1 for c in track.findall(".//ArrangerAutomation/Events/*")
            if (cn := c.find("./Name")) is not None and cn.attrib.get("Value")
        )
        active_envs = sum(
            1 for env in track.findall(".//AutomationEnvelope")
            if env.findall(".//FloatEvent") or env.findall(".//BoolEvent") or env.findall(".//EnumEvent")
        )
        snap["tracks"][t_name] = {
            "type": track.tag, "devices": devices, "device_buffers": bufs, "vol_db": vol_db,
            "pan": pan_el.attrib.get("Value", "0") if pan_el is not None else "0",
            "muted": spk_el is not None and spk_el.attrib.get("Value") == "false",
            "solo": solo_el is not None and solo_el.attrib.get("Value") == "true",
            "clips_count": clips_count, "automation_count": active_envs,
        }
    return snap


def compare_snapshots(snap_old: Mapping[str, Any], snap_new: Mapping[str, Any]) -> list[str]:
    """Compare two Ableton snapshots into plain musical bullet points."""
    bullets: list[str] = []
    if snap_old.get("tempo") and snap_new.get("tempo") and snap_old["tempo"] != snap_new["tempo"]:
        bullets.append(f"Tempo: {snap_old['tempo']} BPM -> {snap_new['tempo']} BPM")
    if snap_old.get("scale") and snap_new.get("scale") and snap_old["scale"] != snap_new["scale"]:
        bullets.append(f"Scale: {snap_old['scale']} -> {snap_new['scale']}")

    old_m, new_m = snap_old.get("master_devices") or [], snap_new.get("master_devices") or []
    bullets.extend(f"Master: added device {d}" for d in new_m if d not in old_m)
    bullets.extend(f"Master: removed device {d}" for d in old_m if d not in new_m)

    old_t, new_t = snap_old.get("tracks") or {}, snap_new.get("tracks") or {}
    for name, t_new in new_t.items():
        if name not in old_t:
            bullets.append(f"Added track '{name}' ({t_new.get('type', 'Track')})")
            continue
        t_old = old_t[name]
        if not t_old.get("muted") and t_new.get("muted"):
            bullets.append(f"Muted '{name}'")
        elif t_old.get("muted") and not t_new.get("muted"):
            bullets.append(f"Unmuted '{name}'")
        if not t_old.get("solo") and t_new.get("solo"):
            bullets.append(f"Soloed '{name}'")
        if t_old.get("vol_db") is not None and t_new.get("vol_db") is not None:
            if abs(float(t_new["vol_db"]) - float(t_old["vol_db"])) >= 0.5:
                bullets.append(f"Volume '{name}': {t_old['vol_db']:+.1f}dB -> {t_new['vol_db']:+.1f}dB")
        try:
            p_old, p_new = float(t_old.get("pan", 0)), float(t_new.get("pan", 0))
            if abs(p_new - p_old) >= 0.02:
                bullets.append(f"Pan '{name}': {_format_pan(p_old)} -> {_format_pan(p_new)}")
        except (TypeError, ValueError):
            pass
        od_devs, nw_devs = t_old.get("devices") or [], t_new.get("devices") or []
        bullets.extend(f"Added {d} to '{name}'" for d in nw_devs if d not in od_devs)
        bullets.extend(f"Removed {d} from '{name}'" for d in od_devs if d not in nw_devs)
        old_bufs = t_old.get("device_buffers") or {}
        for dk, nlen in (t_new.get("device_buffers") or {}).items():
            if (olen := old_bufs.get(dk)) is not None and olen != nlen:
                bullets.append(f"Modified {dk.split(':', 1)[-1]} state on '{name}'")
        if (cdiff := int(t_new.get("clips_count", 0)) - int(t_old.get("clips_count", 0))) > 0:
            bullets.append(f"Added {cdiff} arrangement clip(s) to '{name}'")
        elif cdiff < 0:
            bullets.append(f"Removed {abs(cdiff)} arrangement clip(s) from '{name}'")
        if (adiff := int(t_new.get("automation_count", 0)) - int(t_old.get("automation_count", 0))) > 0:
            bullets.append(f"Added {adiff} automation curve(s) to '{name}'")
        elif adiff < 0:
            bullets.append(f"Removed {abs(adiff)} automation curve(s) from '{name}'")

    bullets.extend(f"Deleted track '{name}'" for name in old_t if name not in new_t)
    return bullets


def build_finder_tag_payload(tag_label: str, finder_tag_name: str) -> tuple[str, str]:
    """Encode macOS Finder UserTags binary plist hex and 32-byte FinderInfo hex."""
    color_num = FINDER_TAG_IDS.get(str(finder_tag_name or "Gray").strip().title(), 1)
    plist_hex = plistlib.dumps([f"{str(tag_label or 'Tagged').strip()}\n{color_num}"], fmt=plistlib.FMT_BINARY).hex()
    finfo = bytearray(32)
    finfo[9] = (color_num & 7) * 2
    return plist_hex, finfo.hex()


def set_finder_color_tag(path: str | Path, tag_label: str, finder_tag_name: str) -> bool:
    """Apply a native macOS Finder label + color tag attribute on a file or folder."""
    target = str(path)
    if not os.path.exists(target):
        return False
    plist_hex, finfo_hex = build_finder_tag_payload(tag_label, finder_tag_name)
    try:
        r1 = subprocess.run(["/usr/bin/xattr", "-w", "-x", "com.apple.metadata:_kMDItemUserTags", plist_hex, target], capture_output=True, check=False, timeout=5.0)
        r2 = subprocess.run(["/usr/bin/xattr", "-w", "-x", "com.apple.FinderInfo", finfo_hex, target], capture_output=True, check=False, timeout=5.0)
        return r1.returncode == 0 and r2.returncode == 0
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("Finder xattr update skipped for %s: %s", sanitize_tilde(target), exc)
        return False


def commit_saved_als_standalone(als_path: str | Path, skill_bridge: Any) -> str | None:
    """Standalone musical diff + auto-commit when an .als file is saved inside a Git repo."""
    from studio_vault.core.rename_sync import _is_alt_mix_cut, append_previous_title, clean_als_title, norm_title_key, reconcile_als_versions_and_title
    from studio_vault.core.skill_bridge import ensure_git_identity

    als_file = Path(als_path)
    if not als_file.is_file():
        return None
    hier = skill_bridge.find_hierarchy(als_file)
    git_dir = str((hier or {}).get("git_dir") or "").strip()
    if not hier or not git_dir or os.path.exists(os.path.join(git_dir, ".git", "index.lock")):
        return None
    try:
        snap_new = parse_als_snapshot(read_als_xml(als_file))
    except (OSError, gzip.BadGzipFile, ET.ParseError, ValueError):
        return None

    meta_path_str, data = skill_bridge.sync_project_metadata(hier["project_dir"])
    prev_als, prev_title, fname = str(data.get("als_file") or ""), str(data.get("title") or ""), als_file.name
    rel_als = os.path.relpath(str(als_file), git_dir)
    show = subprocess.run(["git", "-C", git_dir, "show", f"HEAD:{rel_als}"], capture_output=True, check=False)
    is_new_als = show.returncode != 0
    if is_new_als:
        cands = ([os.path.join(str(als_file.parent), os.path.basename(prev_als))] if prev_als else []) + [
            str(p) for p in (hier.get("als_files") or ()) if os.path.basename(str(p)) != fname
        ]
        for cp in cands:
            alt = subprocess.run(["git", "-C", git_dir, "show", f"HEAD:{os.path.relpath(cp, git_dir)}"], capture_output=True, check=False)
            if alt.returncode == 0 and alt.stdout:
                show = alt; break

    snap_old: dict[str, Any] = {}
    if show.returncode == 0 and show.stdout:
        try:
            with gzip.open(io.BytesIO(show.stdout), "rb") as gz:
                snap_old = parse_als_snapshot(ET.parse(gz).getroot())
        except (OSError, gzip.BadGzipFile, ET.ParseError, ValueError):
            if not is_new_als:
                return None

    bullets = compare_snapshots(snap_old, snap_new) if snap_old else []
    if is_new_als:
        note = f"Saved Live Set as '{fname}' (from '{prev_als}')" if (prev_als and prev_als != fname) else f"Saved new Live Set '{fname}'"
        bullets = [note, *bullets]
        if not _is_alt_mix_cut(fname, prev_title):
            data.pop("active_als_locked", None)
            new_t, nk, tk = clean_als_title(fname), norm_title_key(fname), norm_title_key(prev_title)
            ok_key, fk = norm_title_key(prev_als), norm_title_key(os.path.basename(hier.get("parent_folder") or hier["project_dir"]))
            if nk and nk != tk and (not tk or tk in (ok_key, fk)):
                data["title"] = new_t; append_previous_title(data, prev_title, new_t)
            elif ok_key and ok_key != norm_title_key(data.get("title")):
                append_previous_title(data, clean_als_title(prev_als), data.get("title"))
    elif not bullets:
        return None

    pref = fname if (is_new_als and not _is_alt_mix_cut(fname, str(data.get("title") or ""))) else None
    reconcile_als_versions_and_title(Path(hier["project_dir"]), data, prefer_als=pref)
    title, now_iso = str(data.get("title") or als_file.stem), datetime.now().isoformat()
    summary = "; ".join(bullets[:3]) + (f" (+{len(bullets) - 3} more)" if len(bullets) > 3 else "")
    subject = f"auto({title}): {summary}"
    data.setdefault("history", []).append({"status": data.get("status", "wip"), "timestamp": now_iso, "note": f"Auto-save: {summary}", "als_changes": [f"[{fname}] {b}" for b in bullets]})
    data["updated_at"] = now_iso
    write_json_atomic(meta_path_str, data)
    try:
        ensure_git_identity(git_dir)
        subprocess.run(["git", "add", "."], cwd=git_dir, capture_output=True, check=True)
        subprocess.run(["git", "commit", "-m", subject + "\n\n" + "\n".join(f"• {b}" for b in bullets)], cwd=git_dir, capture_output=True, check=True)
        return subject
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("Standalone commit_saved_als failed for %s: %s", sanitize_tilde(fname), sanitize_tilde(str(exc)))
        return None
