"""Config-driven macOS AU/VST3/VST plugin catalog and pure-Python .als doctor engine."""

from __future__ import annotations

import gzip, json, os, plistlib, re, sqlite3, struct, threading
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path
from typing import Any, Mapping, Sequence
from xml.parsers import expat

from studio_vault.config.paths import expand_path, sanitize_tilde
from studio_vault.config.settings import load_static_defaults

_BUNDLE_EXTS: tuple[tuple[str, str], ...] = (("AU", ".component"), ("VST3", ".vst3"), ("VST", ".vst"))
_DEFAULT_PLUGIN_DIRS: dict[str, list[str]] = {"AU": ["/Library/Audio/Plug-Ins/Components", "~/Library/Audio/Plug-Ins/Components", "/System/Library/Components"], "VST3": ["/Library/Audio/Plug-Ins/VST3", "~/Library/Audio/Plug-Ins/VST3"], "VST": ["/Library/Audio/Plug-Ins/VST", "~/Library/Audio/Plug-Ins/VST"]}
_DEFAULT_ABLETON_DB_DIR = "~/Library/Application Support/Ableton/Live Database"
_CACHE_LOCK = threading.Lock()
_CATALOG_CACHE: dict[tuple[Any, ...], dict[str, Any]] = {}


def _load_doctor_config() -> tuple[dict[str, list[str]], str]:
    """Load doctor plugin dirs and Ableton plugin DB dir from static defaults."""
    defs = load_static_defaults()
    rdirs = defs.get("doctor_plugin_dirs") if isinstance(defs.get("doctor_plugin_dirs"), dict) else {}
    pdirs = {k: list(rdirs[k]) if isinstance(rdirs.get(k), list) else list(v) for k, v in _DEFAULT_PLUGIN_DIRS.items()}
    rdb = defs.get("ableton_plugin_db_dir")
    return pdirs, (rdb.strip() if isinstance(rdb, str) and rdb.strip() else _DEFAULT_ABLETON_DB_DIR)


def _attr_val(elem: ET.Element, path: str) -> str:
    """Return stripped XML Value attribute for child matching XPath, or empty string."""
    sub = elem.find(path)
    return sub.attrib.get("Value", "").strip() if sub is not None else ""


def norm_plugin_key(raw: str | None) -> str:
    """Normalize a plugin name to lowercase alphanumeric characters only."""
    return re.sub(r"[^a-z0-9]+", "", str(raw or "").lower())


def decode_au_fourcc(raw_val: str | int | None) -> str | None:
    """Decode a 32-bit integer AudioUnit FourCC attribute into a 4-char string."""
    if raw_val is None or isinstance(raw_val, bool) or (isinstance(raw_val, str) and not raw_val.strip()):
        return None
    try:
        return struct.pack(">I", int(raw_val) & 0xFFFFFFFF).decode("latin1")
    except (TypeError, ValueError, struct.error):
        return None


def decode_vst3_uid_fields(uid_elem: ET.Element | None) -> str | None:
    """Encode VST3 <Uid><Fields.0..3> integers into uppercase 32-hex UID."""
    if uid_elem is None:
        return None
    try:
        return "".join(f"{(int(_attr_val(uid_elem, f'./Fields.{i}')) & 0xFFFFFFFF):08X}" for i in range(4))
    except ValueError:
        return None


def _add_name(names_set: set[str], raw: str | None, vendor: str = "") -> None:
    """Index lowercase, normalized, colon-suffix, and vendor-stripped aliases."""
    s = raw.strip() if isinstance(raw, str) else ""
    if not s:
        return
    for part in (s, s.split(":", 1)[1].strip()) if ":" in s else (s,):
        if part:
            names_set.add(part.lower())
            if nk := norm_plugin_key(part):
                names_set.add(nk)
    if vendor and isinstance(vendor, str):
        n, vn = norm_plugin_key(s), norm_plugin_key(vendor)
        if vn and n.startswith(vn) and len(n) > len(vn):
            names_set.add(n[len(vn):])


def _scan_plist(bundle_path: str, kind: str, catalog: dict[str, Any]) -> None:
    """Read Contents/Info.plist for CFBundle* names and AudioComponents FourCC records."""
    try:
        with open(os.path.join(bundle_path, "Contents", "Info.plist"), "rb") as handle:
            pl = plistlib.load(handle)
    except (OSError, ValueError, plistlib.InvalidFileException, expat.ExpatError, EOFError, struct.error):
        return
    if not isinstance(pl, dict):
        return
    names_set = catalog["names_by_kind"][kind]
    for key in ("CFBundleName", "CFBundleDisplayName", "CFBundleExecutable"):
        _add_name(names_set, pl.get(key))
    raw_acs = pl.get("AudioComponents")
    for ac in (x for x in (raw_acs if isinstance(raw_acs, list) else ()) if isinstance(x, dict)):
        _add_name(names_set, ac.get("name"))
        _add_name(names_set, ac.get("description"))
        if kind == "AU":
            t4, s4, m4 = ac.get("type"), ac.get("subtype"), ac.get("manufacturer")
            if isinstance(s4, str) and isinstance(m4, str) and len(s4) == 4 and len(m4) == 4:
                catalog["au_pairs"].add((s4, m4))
                if isinstance(t4, str) and len(t4) == 4:
                    catalog["au_triples"].add((t4, s4, m4))


def _scan_vst3_moduleinfo(bundle_path: str, catalog: dict[str, Any]) -> None:
    """Parse Steinberg VST3 moduleinfo.json (tolerating trailing commas) for Audio Module Class CIDs."""
    mdata = None
    for rel in (("Contents", "Resources", "moduleinfo.json"), ("Contents", "moduleinfo.json")):
        try:
            raw = Path(bundle_path, *rel).read_text(encoding="utf-8", errors="ignore")
            mdata = json.loads(re.sub(r",\s*([\]}])", r"\1", raw))
            break
        except (OSError, json.JSONDecodeError, ValueError):
            continue
    if not isinstance(mdata, dict):
        return
    raw_cls = mdata.get("Classes")
    for cls in (raw_cls if isinstance(raw_cls, list) else ()):
        if isinstance(cls, dict) and cls.get("Category") == "Audio Module Class":
            if isinstance(cls.get("CID"), str) and len(cid_hex := re.sub(r"[^0-9A-Fa-f]", "", cls["CID"]).upper()) == 32:
                catalog["vst3_uids"].add(cid_hex)
            _add_name(catalog["names_by_kind"]["VST3"], cls.get("Name"), str(cls.get("Vendor") or ""))


def _scan_ableton_db(db_path: str, catalog: dict[str, Any]) -> None:
    """Read live plugin rows from an Ableton Live-plugins-*.db in read-only URI mode."""
    try:
        db_uri = f"{Path(db_path).resolve().as_uri()}?mode=ro"
        with closing(sqlite3.connect(db_uri, uri=True)) as con:
            rows = con.execute("SELECT p.dev_identifier, p.name, p.vendor, m.path FROM plugins p LEFT JOIN plugin_modules m ON p.module_id = m.module_id").fetchall()
    except (sqlite3.Error, OSError, ValueError):
        return
    for dev_id, pname, vendor, mpath in rows:
        if mpath and not os.path.exists(str(mpath)):
            continue
        dev_s = str(dev_id or "")
        if dev_s.startswith("device:vst3:"):
            kind = "VST3"
            if len(uid_hex := re.sub(r"[^0-9A-Fa-f]", "", dev_s.rsplit(":", 1)[-1].split("?", 1)[0]).upper()) == 32:
                catalog["vst3_uids"].add(uid_hex)
        elif dev_s.startswith("device:vst:"):
            kind = "VST"
            if m := re.search(r":(-?\d+)(?:\?|$)", dev_s):
                catalog["vst2_ids"].add(int(m.group(1)))
        elif dev_s.startswith("device:au:"):
            kind = "AU"
        else:
            continue
        _add_name(catalog["names_by_kind"][kind], pname, str(vendor or ""))


def _walk_plugin_dir(base: str, kind: str, ext: str, catalog: dict[str, Any]) -> None:
    """Recursively index plugin bundles under base, pruning descent at bundle boundaries."""
    names_set = catalog["names_by_kind"][kind]
    for root_dir, subdirs, files in os.walk(base):
        kept = []
        for d in subdirs:
            if not d.startswith(".") and d.lower().endswith(ext):
                bpath = os.path.join(root_dir, d)
                _add_name(names_set, d[:-len(ext)])
                _scan_plist(bpath, kind, catalog)
                if kind == "VST3":
                    _scan_vst3_moduleinfo(bpath, catalog)
            elif not d.startswith("."):
                kept.append(d)
        subdirs[:] = kept
        for fn in files:
            if not fn.startswith(".") and fn.lower().endswith(ext):
                _add_name(names_set, fn[:-len(ext)])


def _safe_mtime_ns(path_str: str) -> int | None:
    try: return os.stat(path_str).st_mtime_ns
    except OSError: return None

def _list_live_db_files(db_dir: str) -> tuple[str, ...]:
    if not db_dir: return ()
    try: entries = sorted(os.listdir(db_dir))
    except OSError: return ()
    return tuple(fp for f in entries if f.startswith("Live-plugins-") and f.endswith(".db") and os.path.isfile(fp := os.path.join(db_dir, f)))


def build_plugin_catalog(plugin_dirs: Mapping[str, Sequence[str]] | None = None, ableton_db_dir: str | Path | None = None, use_cache: bool = True) -> dict[str, Any]:
    """Build (and optionally mtime-cache) the system audio plugin catalog."""
    eff_dirs, eff_db_raw = _load_doctor_config() if (plugin_dirs is None and ableton_db_dir is None) else (plugin_dirs or {}, ableton_db_dir or "")
    norm_dirs = tuple((k, tuple(str(expand_path(s)) for d in (eff_dirs.get(k) or []) if (s := str(d or "").strip()))) for k, _ in _BUNDLE_EXTS)
    db_dir = str(expand_path(s)) if (s := str(eff_db_raw or "").strip()) else ""
    db_files = _list_live_db_files(db_dir)
    top_paths = tuple(dict.fromkeys([p for _k, paths in norm_dirs for p in paths] + ([db_dir] if db_dir else [])))
    cache_key = (norm_dirs, tuple((f, _safe_mtime_ns(f)) for f in db_files), tuple((p, _safe_mtime_ns(p)) for p in top_paths))
    def _clone(c: dict[str, Any]) -> dict[str, Any]:
        return {k: ({ik: set(iv) for ik, iv in v.items()} if isinstance(v, dict) else set(v)) for k, v in c.items()}
    if use_cache:
        with _CACHE_LOCK:
            if (hit := _CATALOG_CACHE.get(cache_key)) is not None:
                return _clone(hit)

    catalog: dict[str, Any] = {"au_triples": set(), "au_pairs": set(), "vst3_uids": set(), "vst2_ids": set(), "names_by_kind": {"AU": set(), "VST3": set(), "VST": set()}, "all_names": set()}
    ext_map = dict(_BUNDLE_EXTS)
    for kind, paths in norm_dirs:
        for base in paths:
            if os.path.isdir(base):
                _walk_plugin_dir(base, kind, ext_map[kind], catalog)
    for db_file in db_files:
        _scan_ableton_db(db_file, catalog)
    catalog["all_names"] = set().union(*catalog["names_by_kind"].values())
    if use_cache:
        with _CACHE_LOCK:
            if len(_CATALOG_CACHE) >= 64:
                _CATALOG_CACHE.clear()
            _CATALOG_CACHE[cache_key] = _clone(catalog)
    return catalog


def _name_matches(p_name: str, kind_names: set[str], manuf: str = "") -> bool:
    """Match plugin name via exact lowercase, normalized key, colon suffix, or vendor combination."""
    p_norm = norm_plugin_key(p_name)
    if p_name.lower() in kind_names or (p_norm and p_norm in kind_names):
        return True
    if ":" in p_name and (suf := p_name.split(":", 1)[1].strip()) and (suf.lower() in kind_names or norm_plugin_key(suf) in kind_names):
        return True
    if manuf:
        mn, comb = norm_plugin_key(manuf), norm_plugin_key(f"{manuf} {p_name}")
        return bool((comb and comb in kind_names) or (mn and p_norm.startswith(mn) and len(p_norm) > len(mn) and p_norm[len(mn):] in kind_names))
    return False


def _probe_plugin_desc(pdesc: ET.Element, catalog: dict[str, Any], allow_path_probe: bool) -> tuple[str, str, str, bool] | None:
    """Extract (name, format, manufacturer, is_installed) from one <PluginDesc> element."""
    nbk = catalog.get("names_by_kind") or {}
    if (au := pdesc.find("./AuPluginInfo")) is not None and (p_name := _attr_val(au, "./Name")):
        manuf = _attr_val(au, "./Manufacturer")
        t4, s4, m4 = decode_au_fourcc(_attr_val(au, "./ComponentType")), decode_au_fourcc(_attr_val(au, "./ComponentSubType")), decode_au_fourcc(_attr_val(au, "./ComponentManufacturer"))
        return p_name, "AU", manuf, (bool(t4 and s4 and m4) and (t4, s4, m4) in catalog.get("au_triples", ())) or (bool(s4 and m4) and (s4, m4) in catalog.get("au_pairs", ())) or _name_matches(p_name, nbk.get("AU", set()), manuf)
    if (vst3 := pdesc.find("./Vst3PluginInfo")) is not None and (p_name := _attr_val(vst3, "./Name")):
        manuf, uid = _attr_val(vst3, "./Manufacturer"), decode_vst3_uid_fields(vst3.find("./Uid"))
        return p_name, "VST3", manuf, (uid is not None and uid in catalog.get("vst3_uids", ())) or _name_matches(p_name, nbk.get("VST3", set()), manuf)
    if (vst := pdesc.find("./VstPluginInfo")) is not None and (p_name := _attr_val(vst, "./PlugName") or _attr_val(vst, "./Name")):
        manuf, raw_uid, vst_path = _attr_val(vst, "./Manufacturer"), _attr_val(vst, "./UniqueId"), _attr_val(vst, "./Path")
        uid_int = int(raw_uid) if raw_uid and raw_uid.lstrip("-").isdigit() else None
        vst2_ids = catalog.get("vst2_ids", ())
        return p_name, "VST", manuf, (uid_int is not None and (uid_int in vst2_ids or (uid_int & 0xFFFFFFFF) in vst2_ids)) or _name_matches(p_name, nbk.get("VST", set()), manuf) or (allow_path_probe and bool(vst_path) and os.path.exists(vst_path))
    return None


def inspect_als_plugins(root: ET.Element, catalog: dict[str, Any], *, allow_path_probe: bool = True) -> dict[str, Any]:
    """Scan all nested <PluginDesc> elements in an Ableton XML root against the plugin catalog."""
    nbk, seen, installed_list, missing_list = catalog.get("names_by_kind") or {}, set(), [], []
    for pdesc in root.findall(".//PluginDesc"):
        if (probed := _probe_plugin_desc(pdesc, catalog, allow_path_probe)) is None:
            continue
        p_name, p_kind, manuf, matched = probed
        if (dedup := (p_name.lower(), p_kind)) in seen:
            continue
        seen.add(dedup)
        rec: dict[str, Any] = {"name": p_name, "format": p_kind, "alt_formats": [k for k in ("AU", "VST3", "VST") if k != p_kind and _name_matches(p_name, nbk.get(k, set()), manuf)]}
        if manuf:
            rec["manufacturer"] = manuf
        (installed_list if matched else missing_list).append(rec)
    return {"total": len(installed_list) + len(missing_list), "installed": len(installed_list), "missing": len(missing_list), "installed_list": installed_list, "missing_list": missing_list}


def _scan_sample_refs(root: ET.Element, proj_root: Path | None) -> dict[str, Any]:
    """Categorize all <SampleRef> entries as local, external uncollected, or missing."""
    seen, local_cnt, ext_list, miss_list = set(), 0, [], []
    for fref in root.findall(".//SampleRef/FileRef"):
        rel_v, abs_v, name_v = _attr_val(fref, "./RelativePath"), _attr_val(fref, "./Path"), _attr_val(fref, "./Name")
        if not (disp := name_v or os.path.basename(rel_v or abs_v)) or disp in seen:
            continue
        seen.add(disp)
        if rel_v and proj_root is not None and (proj_root / rel_v).resolve().is_file():
            local_cnt += 1
        elif abs_v and os.path.isfile(abs_v):
            try:
                inside = proj_root is not None and os.path.commonpath([str(proj_root), os.path.abspath(abs_v)]) == str(proj_root)
            except ValueError:
                inside = False
            local_cnt += 1 if inside else 0
            if not inside:
                ext_list.append({"name": disp, "external_path": sanitize_tilde(abs_v)})
        else:
            miss_list.append({"name": disp, "expected_path": sanitize_tilde(abs_v or rel_v or disp)})
    return {"total": len(seen), "local_collected": local_cnt, "external_uncollected": len(ext_list), "missing": len(miss_list), "missing_list": miss_list, "external_list": ext_list}


def check_als_samples_and_plugins(als_path: str | Path, project_dir: str | Path | None, plugin_dirs: Mapping[str, Sequence[str]] | None = None, ableton_db_dir: str | Path | None = None) -> dict[str, Any]:
    """Pure-Python v2 .als sample & deep FourCC/VST3/Rack/LiveDB plugin inspector."""
    target = Path(als_path)
    if not target.is_file():
        raise FileNotFoundError(f"Project file not found: {sanitize_tilde(target)}")
    with gzip.open(target, "rb") as handle:
        root = ET.parse(handle).getroot()
    samples = _scan_sample_refs(root, Path(project_dir).resolve() if project_dir else None)
    plugins = inspect_als_plugins(root, build_plugin_catalog(plugin_dirs=plugin_dirs, ableton_db_dir=ableton_db_dir), allow_path_probe=(plugin_dirs is None and ableton_db_dir is None))
    status = "critical" if (samples["missing"] or plugins["missing"]) else ("warning" if samples["external_uncollected"] else "healthy")
    return {"schema_version": 2, "als_file": target.name, "status": status, "samples": samples, "plugins": plugins}
