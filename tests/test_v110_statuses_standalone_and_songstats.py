"""Integration tests for v1.1.0: Songstats OAuth+REST, custom statuses, standalone engine & UX."""

from __future__ import annotations

import gzip, io, json, plistlib, subprocess, sys, threading, xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any
from urllib import error as url_err, parse as url_parse, request as url_req
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from studio_vault.backend import AppBackend  # noqa: E402
from studio_vault.config.settings import AppSettings, load_static_defaults  # noqa: E402
from studio_vault.config.statuses import effective_status_lifecycle, nearest_finder_tag, resolve_status_key  # noqa: E402
from studio_vault.core import als_standalone, batch_lookup_jobs, duplicate_merger, songstats_mcp, songstats_rest, store_connectors  # noqa: E402
from studio_vault.core.readonly_api import ReadOnlyVaultService  # noqa: E402
from studio_vault.core.release_and_mixes import is_signed_status  # noqa: E402
from studio_vault.core.songstats_mcp import SONGSTATS_OAUTH, SongstatsOAuthManager  # noqa: E402
from studio_vault.core.songstats_rest import SongstatsRestClient, songstats_connection_info  # noqa: E402
from studio_vault.core.store_connectors import KeychainSecrets  # noqa: E402
from studio_vault.storage import ProjectJsonSync, StudioStorage  # noqa: E402


class _FakeResp:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._raw = json.dumps(payload).encode("utf-8")
    def read(self) -> bytes:
        return self._raw
    def __enter__(self) -> _FakeResp:
        return self
    def __exit__(self, *args: object) -> bool:
        return False


def _setup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, skill_dir: Path | None = None) -> tuple[StudioStorage, AppBackend]:
    monkeypatch.setenv("STUDIO_VAULT_KEYCHAIN_FAKE_FILE", str(tmp_path / "fake_kc.json"))
    monkeypatch.setattr(KeychainSecrets, "_run_security", staticmethod(lambda _a: (_ for _ in ()).throw(AssertionError("Real security blocked"))))
    storage = StudioStorage(tmp_path / "vault_v110.db")
    storage.save_settings(AppSettings(
        primary_artist="Producer Alpha",
        ableton_skill_dir=str(skill_dir or (tmp_path / "missing_skill_dir")),
        watcher_enabled=False,
        spotlight_discovery_enabled=False,
    ))
    return storage, AppBackend(storage, auto_start_background=False)


def _make_als_bytes(*, tempo: float = 126.0, scale_root: int = 9, scale_name: int = 1, plugin: str = "Serum", vst2: str = "", vst3: str = "", vol: float = 1.0, auto_pts: int = 1) -> bytes:
    buf = io.BytesIO()
    events = "".join(f'<FloatEvent Id="{i}" Time="{i}" Value="0.5" />' for i in range(auto_pts))
    plug_xml = f'<AuPluginDevice Id="1"><PluginDesc><AuPluginInfo><Name Value="{plugin}" /></AuPluginInfo></PluginDesc><Buffer>{"A" * (10 + auto_pts)}</Buffer></AuPluginDevice>' if plugin else ""
    if vst2:
        plug_xml += f'<PluginDevice Id="2"><PluginDesc><VstPluginInfo><PlugName Value="{vst2}" /></VstPluginInfo></PluginDesc></PluginDevice>'
    if vst3:
        plug_xml += f'<PluginDevice Id="3"><PluginDesc><Vst3PluginInfo><Name Value="{vst3}" /></Vst3PluginInfo></PluginDesc></PluginDevice>'
    xml = (
        f'<Ableton Creator="Ableton Live 12.1">'
        f'<LiveSet><MainTrack><DeviceChain><Mixer><Tempo><Manual Value="{tempo}" /></Tempo></Mixer></DeviceChain></MainTrack>'
        f'<ScaleInformation><Root Value="{scale_root}" /><Name Value="{scale_name}" /></ScaleInformation>'
        f'<Tracks><AudioTrack Id="1"><Name><EffectiveName Value="Lead Synth" /></Name>'
        f'<DeviceChain><DeviceChain><Devices>{plug_xml}</Devices></DeviceChain>'
        f'<Mixer><Volume><Manual Value="{vol}" /></Volume><Pan><Manual Value="0" /></Pan><Speaker><Manual Value="true" /></Speaker></Mixer>'
        f'<AutomationEnvelopes><Envelopes><AutomationEnvelope Id="1"><Automation><Events>{events}</Events></Automation></AutomationEnvelope></Envelopes></AutomationEnvelopes>'
        f'</DeviceChain></AudioTrack></Tracks></LiveSet></Ableton>'
    ).encode("utf-8")
    with gzip.GzipFile(fileobj=buf, mode="wb") as gz:
        gz.write(xml)
    return buf.getvalue()


def test_songstats_oauth_resource_and_rest_api_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage, backend = _setup_env(tmp_path, monkeypatch)
    seen_tok_resources: list[str] = []

    def _mock_post(url: str, body: bytes, _hdrs: dict[str, str], _timeout: float) -> tuple[dict[str, str], bytes]:
        if url.endswith("/oauth/register"):
            return {}, json.dumps({"client_id": "cid_v110"}).encode("utf-8")
        if url.endswith("/oauth/token"):
            qs = url_parse.parse_qs(body.decode("utf-8"))
            seen_tok_resources.extend(qs.get("resource") or [])
            return {}, json.dumps({"access_token": "oa_tok_1", "refresh_token": "oa_ref_1"}).encode("utf-8")
        raise AssertionError(f"Unexpected MCP/OAuth POST: {url}")

    def _open_browser(auth_url: str) -> bool:
        qs = url_parse.parse_qs(url_parse.urlsplit(auth_url).query)
        cb = f"{qs['redirect_uri'][0]}?code=code_110&state={url_parse.quote(qs['state'][0])}"
        threading.Thread(target=lambda: url_req.urlopen(cb, timeout=3.0).read(), daemon=True).start()
        return True

    real_urlopen = url_req.urlopen

    def _mock_urlopen(req: Any, timeout: float = 10.0, context: Any = None) -> Any:
        url = getattr(req, "full_url", str(req))
        if "127.0.0.1" in url:
            return real_urlopen(req, timeout=timeout, context=context)
        if "songstats.com" in url:
            hdrs = {k.lower(): v for k, v in req.header_items()}
            assert hdrs.get("apikey") == "ent_api_secret_key"
            if url.endswith("/status"):
                return _FakeResp({"result": "success", "status": {"current_month_total_requests": 1}})
            if "/tracks/search" in url:
                return _FakeResp({"result": "success", "results": [{
                    "songstats_track_id": "ss_rest_9", "title": "Solar Echo", "release_date": "2026-09-01",
                    "avatar": "https://i.scdn.co/image/restart9", "artists": [{"name": "Producer Alpha"}],
                    "labels": [{"name": "Vault Imprint"}], "site_url": "https://songstats.com/track/ss_rest_9/solar-echo",
                }]})
            if "/tracks/info" in url:
                raise url_err.HTTPError(url, 404, "Not Found", {}, None)
        return _FakeResp({"results": [], "data": []})

    monkeypatch.setattr(songstats_mcp, "_post_http", _mock_post)
    monkeypatch.setattr(store_connectors, "curl_fetch_text", lambda _u, timeout=8.0: "")
    monkeypatch.setattr(songstats_rest.url_req, "urlopen", _mock_urlopen)

    try:
        # 1. API Key saved alone MUST NOT leak into OAuth get_bearer_token() for /mcp
        backend.dispatch_rpc("catalog_credentials_save", {"songstats_api_key": "ent_api_secret_key"})
        mgr = SongstatsOAuthManager(issuer="https://oauth.example.test", mcp_url="https://mcp.example.test/mcp")
        assert mgr.get_bearer_token() == ""
        assert songstats_connection_info()["mode"] == "api_key"
        assert backend.dispatch_rpc("songstats_connection_info")["mode"] == "api_key"

        # 2. Songstats REST API test & lookup (tolerates 404 on /tracks/info cleanly)
        cred_test = backend.dispatch_rpc("catalog_credentials_test")
        assert cred_test["ok"] is True and cred_test["songstats_valid"] is True
        rest_hit = SongstatsRestClient().lookup_track("Solar Echo", "Producer Alpha")
        assert rest_hit["label"] == "Vault Imprint" and rest_hit["release_date"] == "2026-09-01" and rest_hit["artwork_url"] == "https://i.scdn.co/image/restart9"

        # 3. OAuth PKCE exchange & refresh BOTH include RFC 8707 resource parameter
        assert mgr.start_flow(_open_browser)["ok"] is True
        for _ in range(100):
            if mgr.status()["state"] == "connected":
                break
            threading.Event().wait(0.02)
        assert mgr.status()["state"] == "connected"
        assert mgr.refresh_access_token() == "oa_tok_1"
        assert seen_tok_resources == ["https://mcp.example.test/mcp", "https://mcp.example.test/mcp"]
        assert songstats_connection_info()["mode"] == "both"

        # 4. Unified lookup merges OAuth MCP partial fields with REST API fallback
        monkeypatch.setattr(songstats_rest, "lookup_project_via_songstats", lambda *_a, **_k: {
            "sources": ["Songstats"], "spotify": "https://open.spotify.com/track/sp1",
            "links": {"spotify": "https://open.spotify.com/track/sp1"},
        })
        unified = songstats_rest.lookup_songstats_unified(None, "Solar Echo", "Producer Alpha")
        assert unified["spotify"] == "https://open.spotify.com/track/sp1"
        assert unified["label"] == "Vault Imprint" and unified["release_date"] == "2026-09-01"

        # 5. REST test_connection reports ok=False cleanly on HTTP 401
        monkeypatch.setattr(songstats_rest.url_req, "urlopen", lambda req, **_kw: (_ for _ in ()).throw(url_err.HTTPError(getattr(req, "full_url", ""), 401, "Unauthorized", {}, None)))
        assert SongstatsRestClient().test_connection()["ok"] is False
    finally:
        SONGSTATS_OAUTH.disconnect()
        backend.shutdown()
        storage.close()


def test_custom_statuses_roles_demos_taxonomy_and_delete_reassign(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage, backend = _setup_env(tmp_path, monkeypatch)
    real_run = subprocess.run
    xattr_calls: list[list[str]] = []
    monkeypatch.setattr(als_standalone.subprocess, "run", lambda cmd, **kw: (xattr_calls.append(list(cmd)) or subprocess.CompletedProcess(cmd, 0, b"", b"")) if (cmd and "/usr/bin/xattr" in str(cmd[0])) else real_run(cmd, **kw))

    lib = tmp_path / "CustomStatusLib"
    for idx, (title, st, rdate) in enumerate((
        ("Unsigned Custom Track", "radio promo", None),
        ("Signed Custom Track", "released single", "2026-10-15"),
    ), 1):
        sf = lib / title
        pd = sf / f"{title} Project"
        (sf / "Masters").mkdir(parents=True, exist_ok=True)
        pd.mkdir(parents=True, exist_ok=True)
        (pd / f"{title}.als").write_bytes(_make_als_bytes())
        wav = sf / "Masters" / f"{title}.wav"
        wav.write_bytes(b"RIFF" + b"\x00" * 120)
        (pd / "project.json").write_text(json.dumps({
            "schema_version": "2.0.0", "title": title, "artist": "Producer Alpha",
            "status": st, "als_file": f"{title}.als",
            "release": {"label": "Test", "release_date": rdate, "links": {}},
        }), encoding="utf-8")
        pid = ProjectJsonSync.ingest_project_json(storage, str(sf), str(pd), None, force=True)
        backend.bounce_indexer.index_project_bounces(pid)

    try:
        # DemoExporter separates 'unsigned' demos from 'signed_unreleased' promos cleanly
        custom_list = [
            {"key": "radio promo", "label": "Radio Promo", "color": "#ec4899", "role": "unsigned"},
            {"key": "signed promo", "label": "Signed Promo", "color": "#a78bfa", "role": "signed_unreleased"},
            {"key": "released single", "label": "Released Single", "color": "#22c55e", "role": "signed"},
            {"key": "vaulted", "label": "Vaulted", "color": "#64748b", "role": "archived"},
        ]
        updated = backend.dispatch_rpc("settings_update", {"patch": {"status_lifecycle": custom_list}})
        assert len(updated["status_lifecycle"]) == 4
        cfg = storage.get_settings()
        assert is_signed_status("released single", cfg) is True and is_signed_status("signed promo", cfg) is True
        assert is_signed_status("radio promo", cfg) is False
        assert nearest_finder_tag("#22c55e") == "Green"

        cands = backend.dispatch_rpc("export_demos_preview")
        assert [c.title for c in cands] == ["Unsigned Custom Track"]
        assert backend.dispatch_rpc("export_demos_preview", {"mode": "signed_unreleased"}) == []
        signed_pid = next(r["project_id"] for r in storage.list_raw_project_rows() if r["title"] == "Signed Custom Track")
        backend.dispatch_rpc("update_project_status", {"project_id": signed_pid, "status": "signed promo"})
        promo_cands = backend.dispatch_rpc("export_demos_preview", {"mode": "signed_unreleased"})
        assert [c.title for c in promo_cands] == ["Signed Custom Track"]
        promo_run = backend.dispatch_rpc("export_demos_run", {"dest_dir": str(tmp_path / "PromoOut"), "mode": "signed_unreleased"})
        assert promo_run["exported_count"] == 1 and (tmp_path / "PromoOut" / promo_cands[0].dest_filename).is_file()
        backend.dispatch_rpc("update_project_status", {"project_id": signed_pid, "status": "released single"})

        # Custom role="signed" preserves release_date across cards, /v1 API, duplicate merger, batch jobs, and blocks deleted alias
        cards = backend.dispatch_rpc("list_projects")
        assert next(c for c in cards if c.title == "Signed Custom Track").release_date == "2026-10-15"
        assert resolve_status_key("released", cfg, {"signed/released": ["released"]}) == ""
        ro_svc = ReadOnlyVaultService(storage, lambda: storage.get_settings())
        ro_proj = ro_svc.list_projects({"signed_only": ["true"]})
        ro_rel = ro_svc.list_releases({"signed_only": ["true"]})
        assert ro_proj["total"] == 1 and ro_proj["items"][0]["release_date"] == "2026-10-15"
        assert ro_rel["total"] == 1 and ro_rel["items"][0]["release"]["release_date"] == "2026-10-15"
        merged_d: dict[str, Any] = {"status": "radio promo", "release": {}}
        duplicate_merger._union_secondary(merged_d, lib, {"status": "released single", "release": {"release_date": "2026-10-15"}}, lib, settings=cfg)
        assert merged_d["status"] == "released single" and merged_d["release"]["release_date"] == "2026-10-15"
        assert duplicate_merger._meta_score({"status": "released single", "release": {"release_date": "2026-10-15"}}, False, cfg) > duplicate_merger._meta_score({"status": "radio promo", "release": {}}, False, cfg)
        monkeypatch.setattr(batch_lookup_jobs, "batch_enrich_released_projects", lambda *_a, **_k: {"ok": True, "results": [], "matched_count": 0, "actionable_count": 0, "credentials": {}})
        job = backend.batch_lookup_jobs.start_job(storage, backend.skill_bridge, backend.git_queue, backend.lookup_service)
        assert job["total"] == 1
        backend.batch_lookup_jobs._jobs[job["job_id"]]["thread"].join(timeout=2.0)

        # ReadOnly /v1/taxonomy exposes custom statuses & roles
        tax = ro_svc.get_taxonomy()
        assert [s["label"] for s in tax["status_lifecycle"]] == ["Radio Promo", "Signed Promo", "Released Single", "Vaulted"]

        # Reassign & delete "released single" -> moves track to "signed promo" and preserves signed release_date, then move to unsigned clears it!
        del_res = backend.dispatch_rpc("status_delete_reassign", {
            "deleted_key": "released single",
            "reassign_to": "radio promo",
            "status_lifecycle": updated["status_lifecycle"],
        })
        assert del_res["ok"] is True and del_res["moved_count"] == 1
        assert len(del_res["settings"]["status_lifecycle"]) == 3
        assert all(c.status == "radio promo" for c in del_res["projects"])
        moved_row = next(r for r in storage.list_raw_project_rows() if r["title"] == "Signed Custom Track")
        assert (moved_row.get("release") or {}).get("release_date") is None
        assert any("/usr/bin/xattr" in cmd[0] and "com.apple.metadata:_kMDItemUserTags" in cmd for cmd in xattr_calls)
    finally:
        backend.shutdown()
        storage.close()


def test_standalone_als_autocommit_rich_diff_and_finder_tags_without_skill(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage, backend = _setup_env(tmp_path, monkeypatch, skill_dir=tmp_path / "does_not_exist")
    song_dir = tmp_path / "StandaloneLib" / "Midnight Drive"
    proj_dir = song_dir / "Midnight Drive Project"
    proj_dir.mkdir(parents=True, exist_ok=True)
    als_path = proj_dir / "Midnight Drive.als"
    als_path.write_bytes(_make_als_bytes(tempo=124.0, scale_root=9, scale_name=1, plugin="Serum", vol=1.0, auto_pts=1))

    try:
        # Scaffold & set Finder tags without ableton-manager
        assert backend.skill_bridge.scaffold_new_project(song_dir, proj_dir, [str(als_path)]) is True
        assert (song_dir / ".git").is_dir() and (proj_dir / "project.json").is_file()

        plist_hex, finfo_hex = als_standalone.build_finder_tag_payload("Ready to Send", "Green")
        assert plistlib.loads(bytes.fromhex(plist_hex)) == ["Ready to Send\n2"]
        assert bytes.fromhex(finfo_hex)[9] == 4

        # Modify .als (tempo, scale, AU + VST2 + VST3 plugins, volume, automation) -> auto-commit standalone + diff_als
        als_path.write_bytes(_make_als_bytes(tempo=128.0, scale_root=0, scale_name=0, plugin="FabFilter Pro-Q 3", vst2="LittleAlterBoy", vst3="FabFilter Pro-L 2", vol=0.5, auto_pts=3))
        assert backend.skill_bridge.commit_saved_als(als_path) is True

        pid = ProjectJsonSync.ingest_project_json(storage, str(song_dir), str(proj_dir), str(song_dir), force=True)
        diff = backend.git_timeline.diff_als(pid, rev_old="HEAD~1", rev_new="HEAD")
        joined = " | ".join(diff["bullets"])
        assert "124.0 BPM -> 128.0 BPM" in joined
        assert "A Minor -> C Major" in joined
        assert "FabFilter Pro-Q 3" in joined and "LittleAlterBoy" in joined and "FabFilter Pro-L 2" in joined
        assert "Volume 'Lead Synth'" in joined
        assert als_standalone.parse_als_snapshot(ET.fromstring('<Ableton><LiveSet><MasterTrack><DeviceChain><Mixer><Tempo><Manual Value="122" /></Tempo></Mixer></DeviceChain></MasterTrack></LiveSet></Ableton>'))["tempo"] == 122.0
    finally:
        backend.shutdown()
        storage.close()


def test_plain_english_ux_four_hub_cards_settings_tabs_and_tooltips() -> None:
    defs = load_static_defaults()
    tips = defs.get("help_tooltips") or {}
    expected_keys = {
        "hub_tracks", "hub_folders", "hub_demos", "hub_releases", "watcher_auto", "inbox_section",
        "demos_drawer", "status_editor", "external_bounces", "doctor_section", "cleanup_tools",
        "db_diagnostics", "error_logs", "release_section", "smart_link", "isrc", "upc", "catalog_number",
        "musical_scale", "bounce_date", "mastering_section", "target_lufs", "mix_cuts_section",
        "git_diff_section", "catalog_api_keys", "songstats_mcp", "soundcloud_links", "rename_folder",
        "combine_duplicates", "local_api", "status_roles", "status_counts", "status_colors_finder",
    }
    assert expected_keys <= set(tips.keys())
    wip_healed = next(s for s in effective_status_lifecycle(AppSettings(status_colors={"wip": "#000000"})) if s["key"] == "wip")
    assert wip_healed["finder_tag"] == "Yellow" and wip_healed["color"] == "#facc15"
    forbidden_jargon = ("sqlite", "kqueue", "pkce", "dns rebinding", "cors", "apfs cow")
    for k, val in tips.items():
        low = str(val).lower()
        for j in forbidden_jargon:
            assert j not in low, f"Tooltip '{k}' still contains developer jargon '{j}'"

    index_html = (REPO_ROOT / "studio_vault" / "web" / "index.html").read_text(encoding="utf-8")
    assert index_html.count('<article class="welcome-card">') == 4
    assert "Copy your latest unsigned demos or signed unreleased promos to a clean folder to make it easier to share." in index_html
    assert "Share Unsigned Demos" in index_html and "Share Signed Promos" in index_html and "Find Release Info &amp; Links" in index_html

    settings_js = (REPO_ROOT / "studio_vault" / "web" / "js" / "settings_and_logs.js").read_text(encoding="utf-8")
    assert '"General"' in settings_js and '"Advanced"' in settings_js
    assert "renderStatusEditorSection" in settings_js
    watcher_js = (REPO_ROOT / "studio_vault" / "web" / "js" / "watcher_and_demos.js").read_text(encoding="utf-8")
    assert "showLaunchd" in watcher_js

    jsc = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")
    if jsc.is_file():
        js_dir = str(REPO_ROOT / "studio_vault" / "web" / "js")
        probe = f"""
const mk = (tag) => ({{ tagName: tag, className: "", style: {{ _p: {{}}, setProperty(k, v){{ this._p[k] = v; }} }}, dataset: {{}}, children: [], _ev: {{}}, _at: {{}}, classList: {{ toggle(){{}}, add(){{}}, remove(){{}} }}, setAttribute(k, v){{ this._at[k] = v; }}, append(...a){{ a.flat().forEach((c) => c && typeof c === "object" && this.children.push(c)); }}, appendChild(c){{ this.children.push(c); return c; }}, addEventListener(k, f){{ this._ev[k] = f; }}, remove(){{}}, querySelector(){{ return null; }}, querySelectorAll(){{ return []; }}, set innerHTML(v){{ if (!v) this.children = []; }}, textContent: "", value: "" }});
globalThis.window = globalThis; globalThis.location = {{ search: "?t=tok" }}; globalThis.Audio = function(){{ return {{ addEventListener(){{}}, pause(){{}} }}; }};
globalThis.URLSearchParams = class {{ get(){{ return "tok"; }} }}; globalThis.navigator = {{}}; globalThis.localStorage = {{ getItem(){{ return null; }}, setItem(){{}} }};
globalThis.document = {{ body: mk("body"), documentElement: mk("html"), createElement: mk, createTextNode: (t) => ({{ textContent: t }}), getElementById: () => mk("div"), querySelector: () => ({{ content: "tok" }}), querySelectorAll: () => [], addEventListener(){{}} }};
globalThis.setTimeout ??= () => 0; globalThis.clearTimeout ??= () => {{}};
const tx = (n) => [n.textContent || "", n._at?.value || "", ...(n.children || []).map(tx)].join(" ");
const btns = (n) => [...(n.tagName === "button" ? [n] : []), ...(n.children || []).flatMap(btns)];
globalThis.fetch = async (u, o) => ({{ ok: true, json: async () => u.includes("settings_update") ? ({{ ok: true, result: {{ status_lifecycle: JSON.parse(o.body).patch.status_lifecycle, status_colors: {{}} }} }}) : ({{ ok: true, result: {{ ok: true, mode: "none", oauth_configured: false, api_key_configured: false, songstats_configured: false }} }}) }});
import {{ S, isSignedStatus, snapToFinderTag }} from "{js_dir}/state.js"; import {{ renderStatusEditorSection }} from "{js_dir}/status_editor_ui.js"; import {{ renderSongstatsConnectBar }} from "{js_dir}/songstats_and_art_ui.js";
(async () => {{
  const {{ renderWorkspaceView }} = await import("{js_dir}/board.js");
  if (snapToFinderTag("#000000", "Yellow").color !== "#facc15") throw new Error("Black WIP did not heal to Yellow");
  S.settings = {{ status_lifecycle: [{{ key: "spark", label: "Spark", color: "#38bdf8", finder_tag: "Blue", role: "unsigned" }}] }};
  const ed = renderStatusEditorSection();
  if (ed.children[3]?.children?.[0]?.style?._p?.["--status-color"] !== "#38bdf8") throw new Error("Status row missing --status-color");
  btns(ed).find((b) => tx(b).includes("Add Status"))._ev.click();
  await btns(ed).find((b) => tx(b).includes("Save Statuses"))._ev.click();
  if (S.settings.status_lifecycle.length !== 2 || !tx(ed).includes("Stage 2") || !tx(ed).includes("Song") || !tx(ed).includes("Count") || tx(ed).includes("0 songs")) throw new Error("Status editor layout or draft failed");
  const tblHost = mk("div"); globalThis.document.getElementById = (id) => id === "board-container" ? tblHost : mk("div");
  S.viewMode = "table"; S.filteredProjects = [{{ project_id: "p1", title: "Demo", status: "spark" }}]; renderWorkspaceView();
  if (tblHost.children[0]?.children?.[0]?.children?.[1]?.children?.[0]?.style?._p?.["--status-color"] !== "#38bdf8") throw new Error("Table row missing --status-color");
  S.settings.status_lifecycle.push({{ key: "promo id", label: "Promo ID", color: "#a78bfa", role: "signed_unreleased" }});
  if (!isSignedStatus("promo id") || isSignedStatus("spark")) throw new Error("isSignedStatus role check failed");
  const bar = renderSongstatsConnectBar({{ songstats_configured: true, oauth_configured: true, mode: "oauth" }});
  await btns(bar).find((b) => tx(b).includes("Disconnect"))._ev.click();
  if (tx(bar).includes("Reconnect Account")) throw new Error("Disconnect left oauth_configured set");
  print("UI_STATE_OK");
}})().catch((e) => {{ print("ERR:" + e); quit(1); }});"""
        res = subprocess.run([str(jsc), "-m", "-e", probe], cwd=str(REPO_ROOT), capture_output=True, text=True, check=False)
        assert res.returncode == 0 and "UI_STATE_OK" in res.stdout, res.stdout + res.stderr
