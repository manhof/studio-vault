"""Integration tests for v0.7.0 Songstats MCP OAuth, Multi-SoundCloud, bootleg isolation, and ownership/cover audit."""

from __future__ import annotations

import base64, hashlib, json, sys, threading
from pathlib import Path
from typing import Any
from urllib import error as url_err, parse as url_parse, request as url_req
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from studio_vault.backend import AppBackend  # noqa: E402
from studio_vault.config.settings import AppSettings  # noqa: E402
from studio_vault.core import catalog_audit, lookup_service as lookup_mod, songstats_mcp, store_connectors  # noqa: E402
from studio_vault.core.catalog_audit import audit_project_pollution, is_protected_artwork, prefetch_link_ownership_map  # noqa: E402
from studio_vault.core.catalog_crawlers import fetch_soundcloud_catalog_index  # noqa: E402
from studio_vault.core.release_enricher import enrich_single_project  # noqa: E402
from studio_vault.core.songstats_mcp import SONGSTATS_OAUTH, SongstatsMcpClient, SongstatsOAuthManager, lookup_project_via_songstats  # noqa: E402
from studio_vault.core.store_connectors import KeychainSecrets, clean_sc_track_title, expand_smart_link_urls, is_download_gate_url, titles_match_strict  # noqa: E402
from studio_vault.storage import ProjectJsonSync, StudioStorage  # noqa: E402


class _FakeResp:
    def __init__(self, payload: dict[str, Any]) -> None: self._raw = json.dumps(payload).encode("utf-8")
    def read(self) -> bytes: return self._raw
    def __enter__(self) -> _FakeResp: return self
    def __exit__(self, *args: object) -> bool: return False


def _make_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[StudioStorage, AppBackend]:
    monkeypatch.setenv("STUDIO_VAULT_KEYCHAIN_FAKE_FILE", str(tmp_path / "fake_keychain.json"))
    monkeypatch.setattr(KeychainSecrets, "_run_security", staticmethod(lambda _a: (_ for _ in ()).throw(AssertionError("Real /usr/bin/security blocked"))))
    storage = StudioStorage(tmp_path / "studio_vault_v07.db")
    storage.save_settings(AppSettings(primary_artist="Producer Alpha", primary_artist_aliases=["Alpha Studio"], ableton_skill_dir=str(tmp_path / "isolated_skill"), watcher_enabled=False, spotlight_discovery_enabled=False))
    return storage, AppBackend(storage, auto_start_background=False)


def _seed(storage: StudioStorage, base: Path, name: str, meta: dict[str, Any]) -> tuple[str, Path]:
    song_dir = base / name; proj_dir = song_dir / f"{name} Project"; proj_dir.mkdir(parents=True, exist_ok=True)
    als_name = str(meta.get("als_file") or f"{name}.als"); (proj_dir / als_name).write_bytes(b"ALS_DATA")
    payload: dict[str, Any] = {
        "schema_version": "2.0.0", "title": meta.get("title", name), "artist": meta.get("artist", "Producer Alpha"),
        "remixer": meta.get("remixer"), "project_type": meta.get("project_type", "original"), "status": meta.get("status", "signed/released"),
        "als_file": als_name, "release": dict(meta.get("release", {})), "artwork": dict(meta.get("artwork", {})), "history": [],
    }
    if payload["artwork"].get("file"):
        art_p = proj_dir / str(payload["artwork"]["file"]); art_p.parent.mkdir(parents=True, exist_ok=True); art_p.write_bytes(b"IMG" * 200)
    (proj_dir / "project.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return ProjectJsonSync.ingest_project_json(storage, str(song_dir), str(proj_dir), None, force=True), proj_dir


def _disk_json(proj_dir: Path) -> dict[str, Any]:
    return json.loads((proj_dir / "project.json").read_text(encoding="utf-8"))


def _poll_connected(fn: Any) -> dict[str, Any]:
    st: dict[str, Any] = {}
    for _ in range(100):
        st = fn()
        if st.get("state") == "connected":
            break
        threading.Event().wait(0.02)
    return st


def test_songstats_oauth_pkce_loopback_and_keychain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage, backend = _make_env(tmp_path, monkeypatch)
    seen_challenges: list[str] = []

    def _mock_post(url: str, body: bytes, _hdrs: dict[str, str], _timeout: float) -> tuple[dict[str, str], bytes]:
        if url.endswith("/oauth/register"):
            reg = json.loads(body.decode("utf-8"))
            assert "authorization_code" in reg["grant_types"] and reg["redirect_uris"][0].startswith("http://127.0.0.1:")
            return {}, json.dumps({"client_id": "dyn_cid_42"}).encode("utf-8")
        if url.endswith("/oauth/token"):
            qs = url_parse.parse_qs(body.decode("utf-8"))
            assert qs["grant_type"] == ["authorization_code"] and qs["client_id"] == ["dyn_cid_42"] and qs["code"] == ["auth_code_99"]
            computed = base64.urlsafe_b64encode(hashlib.sha256(qs["code_verifier"][0].encode("ascii")).digest()).rstrip(b"=").decode("ascii")
            assert seen_challenges and computed == seen_challenges[-1]
            return {}, json.dumps({"access_token": "ss_tok_secret", "refresh_token": "ss_ref_secret"}).encode("utf-8")
        raise AssertionError(f"Unexpected OAuth POST: {url}")

    def _open_browser(auth_url: str) -> bool:
        qs = url_parse.parse_qs(url_parse.urlsplit(auth_url).query)
        assert qs["code_challenge_method"] == ["S256"] and qs["client_id"] == ["dyn_cid_42"] and qs["scope"] == ["mcp:read"]
        seen_challenges.append(qs["code_challenge"][0])
        bad_url = f"{qs['redirect_uri'][0]}?error=access_denied&state=forged_state"
        good_url = f"{qs['redirect_uri'][0]}?code=auth_code_99&state={url_parse.quote(qs['state'][0])}"
        def _hit() -> None:
            try: url_req.urlopen(bad_url, timeout=2.0).read()
            except url_err.HTTPError as exc: assert exc.code == 400
            url_req.urlopen(good_url, timeout=3.0).read()
        threading.Thread(target=_hit, daemon=True).start()
        return True

    monkeypatch.setattr(songstats_mcp, "_post_http", _mock_post)
    try:
        mgr = SongstatsOAuthManager(issuer="https://oauth.example.test", mcp_url="https://mcp.example.test/mcp")
        assert mgr.start_flow(_open_browser)["ok"] is True
        st = _poll_connected(mgr.status)
        assert st == {"state": "connected", "songstats_configured": True, "error": ""}
        assert "ss_tok_secret" not in json.dumps(st) and "ss_ref_secret" not in json.dumps(st)
        assert KeychainSecrets.get_secret("songstats_client_id") == "dyn_cid_42" and KeychainSecrets.get_secret("songstats_access_token") == "ss_tok_secret"
        assert KeychainSecrets.get_secret("songstats_refresh_token") == "ss_ref_secret" and KeychainSecrets.credentials_status()["songstats_configured"] is True

        mgr.disconnect()
        backend._native_callbacks["open_external_url"] = _open_browser
        assert backend.dispatch_rpc("songstats_connect_start")["ok"] is True
        assert _poll_connected(lambda: backend.dispatch_rpc("songstats_auth_status")) == {"state": "connected", "songstats_configured": True, "error": ""}
        assert backend.dispatch_rpc("songstats_disconnect") == {"ok": True, "state": "idle", "songstats_configured": False, "error": ""}
        assert KeychainSecrets.get_secret("songstats_access_token") == ""

        saved = backend.dispatch_rpc("catalog_credentials_save", {"songstats_api_key": "ss_api_secret"})
        assert saved["songstats_configured"] is True and "ss_api_secret" not in json.dumps(saved) and KeychainSecrets.get_secret("songstats_api_key") == "ss_api_secret"
        cleared = backend.dispatch_rpc("catalog_credentials_clear", {"provider": "songstats"})
        assert cleared["songstats_configured"] is False and KeychainSecrets.get_secret("songstats_api_key") == ""
    finally:
        SONGSTATS_OAUTH.disconnect(); backend.shutdown(); storage.close()


def test_songstats_mcp_json_sse_refresh_and_multi_sc_lookup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage, backend = _make_env(tmp_path, monkeypatch)
    for k, v in (("songstats_client_id", "cid_ss"), ("songstats_access_token", "expired_tok"), ("songstats_refresh_token", "refresh_tok_1")):
        KeychainSecrets.set_secret(k, v)
    seen_sids: list[str] = []; refresh_calls = 0

    def _mock_post(url: str, body: bytes, hdrs: dict[str, str], _timeout: float) -> tuple[dict[str, str], bytes]:
        nonlocal refresh_calls
        if url.endswith("/oauth/token"):
            refresh_calls += 1; assert url_parse.parse_qs(body.decode("utf-8"))["grant_type"] == ["refresh_token"]
            return {}, json.dumps({"access_token": "fresh_tok", "refresh_token": "refresh_tok_2"}).encode("utf-8")
        rpc = json.loads(body.decode("utf-8")); method, req_id = rpc["method"], rpc.get("id")
        if method != "initialize":
            seen_sids.append(hdrs.get("Mcp-Session-Id", ""))
        if method == "initialize":
            return {"Content-Type": "application/json", "Mcp-Session-Id": "sess-42"}, json.dumps({"jsonrpc": "2.0", "id": req_id, "result": {"protocolVersion": "2025-03-26"}}).encode("utf-8")
        if method == "notifications/initialized":
            return {"Content-Type": "application/json"}, b""
        if method == "tools/list":
            tools = [{"name": "search_tracks", "inputSchema": {"properties": {"q": {"type": "string"}}}}, {"name": "get_track_info", "inputSchema": {"properties": {"songstats_track_id": {"type": "string"}}}}]
            return {"Content-Type": "text/event-stream"}, f"event: message\ndata: {json.dumps({'jsonrpc': '2.0', 'id': req_id, 'result': {'tools': tools}})}\n\n".encode("utf-8")
        if method == "tools/call":
            if hdrs.get("Authorization") == "Bearer expired_tok":
                raise url_err.HTTPError(url, 401, "Unauthorized", {}, None)
            assert hdrs.get("Authorization") == "Bearer fresh_tok"
            if rpc["params"]["name"] == "search_tracks":
                q = str(rpc["params"]["arguments"].get("q") or "").lower()
                items = ([{"title": "Ghost Song", "artist_name": "Wrong DJ", "links": [{"url": "https://www.beatport.com/track/ghost-song/1"}]}] if "ghost" in q
                         else [{"title": "Midnight Horizon", "artist_name": "Wrong DJ", "songstats_track_id": "ss_bad"}, {"title": "Midnight Horizon", "artist_name": "Producer Alpha", "songstats_track_id": "ss_good"}])
                return {"Content-Type": "text/event-stream"}, f"data: {json.dumps({'jsonrpc': '2.0', 'id': req_id, 'result': {'structuredContent': {'results': items}}})}\n\n".encode("utf-8")
            det = {
                "title": "Midnight Horizon", "artist_name": "Producer Alpha", "songstats_track_id": "ss_good",
                "isrc": "USALP2600100", "label": "Vault Label", "release_date": "2026-09-18",
                "artwork_url": "https://geo-media.beatport.com/image_size/500x500/cover77.jpg",
                "links": [{"url": u} for u in (
                    "https://www.beatport.com/track/midnight-horizon/4455?utm_source=ss", "https://www.traxsource.com/track/7788/midnight-horizon?ref=ss",
                    "https://open.spotify.com/track/spHorizon1?si=x", "https://music.apple.com/us/album/midnight-horizon/1122?i=3344&uo=4",
                    "https://soundcloud.com/vaultlabel/midnight-horizon?si=1", "https://soundcloud.com/produceralpha/midnight-horizon?utm_medium=2",
                )],
            }
            return {"Content-Type": "application/json"}, json.dumps({"jsonrpc": "2.0", "id": req_id, "result": {"structuredContent": det}}).encode("utf-8")
        raise AssertionError(f"Unexpected RPC: {method}")

    monkeypatch.setattr(songstats_mcp, "_post_http", _mock_post)
    monkeypatch.setattr(store_connectors, "curl_fetch_text", lambda _u, timeout=8.0: "")
    monkeypatch.setattr(store_connectors.url_req, "urlopen", lambda _r, timeout=8.0, context=None: _FakeResp({"results": [], "data": []}))
    try:
        client = SongstatsMcpClient(oauth_mgr=SongstatsOAuthManager(issuer="https://oauth.example.test", mcp_url="https://mcp.example.test/mcp"))
        hit = lookup_project_via_songstats(client, "Midnight Horizon", "Producer Alpha", ("Alpha Studio",))
        assert refresh_calls == 1 and KeychainSecrets.get_secret("songstats_access_token") == "fresh_tok" and seen_sids and all(s == "sess-42" for s in seen_sids)
        assert hit["beatport"] == "https://www.beatport.com/track/midnight-horizon/4455" and hit["traxsource"] == "https://www.traxsource.com/track/7788/midnight-horizon"
        assert hit["spotify"] == "https://open.spotify.com/track/spHorizon1" and hit["apple_music"] == "https://music.apple.com/us/album/midnight-horizon/1122?i=3344"
        assert hit["soundcloud_links"] == ["https://soundcloud.com/vaultlabel/midnight-horizon", "https://soundcloud.com/produceralpha/midnight-horizon"]
        assert hit["artwork_url"] == "https://geo-media.beatport.com/image_size/1400x1400/cover77.jpg" and lookup_project_via_songstats(client, "Ghost Song", "Producer Alpha") == {}

        pid, pdir = _seed(storage, tmp_path / "SSLib", "Midnight Horizon", {"status": "signed/released"})
        res = enrich_single_project(storage, backend.skill_bridge, pid, apply=True, songstats_client=client)
        rel = _disk_json(pdir)["release"]
        assert res["applied"] is True and "Songstats" in res["sources"] and rel["isrc"] == "USALP2600100" and rel["label"] == "Vault Label" and rel["release_date"] == "2026-09-18"
        assert rel["links"]["beatport"].endswith("/track/midnight-horizon/4455") and rel["links"]["traxsource"].endswith("/track/7788/midnight-horizon")
        assert rel["soundcloud_links"] == ["https://soundcloud.com/vaultlabel/midnight-horizon", "https://soundcloud.com/produceralpha/midnight-horizon"]
        assert client.test_connection()["ok"] is True and backend.dispatch_rpc("catalog_credentials_test")["songstats_valid"] is True
        jstart = backend.dispatch_rpc("batch_lookup_start", {"dry_run": True})
        jsnap = next(s for _ in range(100) if (s := backend.dispatch_rpc("batch_lookup_status", {"job_id": jstart["job_id"]}))["state"] != "running" or threading.Event().wait(0.02))
        assert jsnap["state"] == "completed" and jsnap["result"]["buckets"]["original"][0]["sources"] == ["Songstats"]
    finally:
        backend.shutdown(); storage.close()


def test_sc_api_v2_hydration_no_rest_and_multi_sc_persistence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage, backend = _make_env(tmp_path, monkeypatch)
    batch_sizes: list[int] = []
    hydration = json.dumps([{"hydratable": "apiClient", "data": {"id": "sc_cid_123"}}, {"hydratable": "user", "data": {"id": 5500}}, {"hydratable": "playlist", "data": {"tracks": [{"id": i} for i in range(1001, 1071)]}}])

    def _sc_trk(tid: int, title: str, slug: str, handle: str = "produceralpha") -> dict[str, Any]:
        return {"id": tid, "title": title, "permalink_url": f"https://soundcloud.com/{handle}/{slug}", "artwork_url": f"https://i1.sndcdn.com/artworks-{tid}-large.jpg", "release_date": "2026-07-01T00:00:00Z", "user": {"id": 5500, "username": handle}}

    def _mock_curl(url: str, timeout: float = 8.0) -> str:
        assert "soundcloud.com/oembed" not in url
        if "soundcloud.com/produceralpha/" in url:
            return f"<script>window.__sc_hydration = {hydration};</script>"
        if "/users/5500/playlists_without_albums" in url:
            return json.dumps({"collection": [{"tracks": [_sc_trk(1001, "Vault Label - No Rest", "no-rest", "vaultlabel"), *(_sc_trk(i, f"Track {i}", f"trk-{i}") for i in range(1002, 1011))]}]})
        if "/users/5500/tracks" in url:
            return json.dumps({"collection": [_sc_trk(1011, "Producer Alpha - No Rest Feat. Guest Vocalist", "no-rest", "produceralpha"), *(_sc_trk(i, f"Track {i}", f"trk-{i}") for i in range(1012, 1021))], "next_href": ""})
        if "api-v2.soundcloud.com/tracks?ids=" in url:
            ids = [int(x) for x in url_parse.parse_qs(url_parse.urlsplit(url).query)["ids"][0].split(",")]
            batch_sizes.append(len(ids)); return json.dumps([_sc_trk(i, f"Hydrated {i}", f"hyd-{i}") for i in ids])
        return ""

    monkeypatch.setattr(store_connectors, "curl_fetch_text", _mock_curl)
    try:
        idx = fetch_soundcloud_catalog_index("https://soundcloud.com/produceralpha")
        nr_rows = [r for r in idx if "no-rest" in str(r.get("soundcloud") or "")]
        assert len(idx) == 70 and batch_sizes == [45, 5] and all(str(r["artwork_url"]).endswith("-t500x500.jpg") for r in nr_rows)
        assert {r["soundcloud"] for r in nr_rows} == {"https://soundcloud.com/vaultlabel/no-rest", "https://soundcloud.com/produceralpha/no-rest"}

        cleaned_nr = clean_sc_track_title("Producer Alpha - No Rest Feat. Guest Vocalist", "Producer Alpha")
        assert cleaned_nr == "No Rest" and titles_match_strict("No Rest", cleaned_nr) is True and titles_match_strict("To Be Mine", "Meant To Be") is False
        assert titles_match_strict("Runaway Reindeer (Mashup)", clean_sc_track_title("Runaway Reindeer - Mashup", "Producer Alpha")) is True
        assert titles_match_strict("Runaway Reindeer (Mashup)", clean_sc_track_title("Runaway Reindeer - Producer Alpha Mashup", "Producer Alpha")) is True

        pid, pdir = _seed(storage, tmp_path / "MultiSCLib", "No Rest", {})
        sc_two = ["https://soundcloud.com/vaultlabel/no-rest", "https://soundcloud.com/produceralpha/no-rest"]
        det2 = backend.dispatch_rpc("update_project_metadata", {"project_id": pid, "fields": {"release": {"links": {"soundcloud": sc_two[0]}, "soundcloud_links": sc_two}}})
        assert det2["release"]["soundcloud_links"] == sc_two and _disk_json(pdir)["release"]["soundcloud_links"] == sc_two

        det1 = backend.dispatch_rpc("update_project_metadata", {"project_id": pid, "fields": {"release": {"links": {"soundcloud": sc_two[1]}, "soundcloud_links": []}}})
        assert det1["release"]["links"]["soundcloud"] == sc_two[1] and det1["release"]["soundcloud_links"] == [sc_two[1]] and "soundcloud_links" not in _disk_json(pdir)["release"]
    finally:
        backend.shutdown(); storage.close()


def test_download_gate_guard_and_hypeddit_carousel_isolation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for gate in ("https://promo.example.com/track", "https://music.boostdj.co/x", "https://www.toneden.io/x"):
        assert is_download_gate_url(gate) is True and expand_smart_link_urls(gate) == {}
    assert is_download_gate_url("https://smartlink.example.com/song") is False

    fetched: list[str] = []
    hy_other = '<a href="https://open.spotify.com/track/MAINSP1">S</a><div id="other-tracks"><a href="https://www.beatport.com/track/bad-carousel/99">BP</a></div>'
    hy_more = '<a href="https://soundcloud.com/produceralpha/real-one">SC</a><section class="more-tracks"><a href="https://open.spotify.com/track/BADSP9">Bad</a></section>'
    monkeypatch.setattr(store_connectors, "curl_fetch_text", lambda u, timeout=8.0: fetched.append(u) or (hy_other if "gate1" in u else hy_more))

    assert expand_smart_link_urls("https://promo.example.com/track") == {} and fetched == []
    assert expand_smart_link_urls("https://hypeddit.com/gate1") == {"spotify": "https://open.spotify.com/track/MAINSP1"}
    assert expand_smart_link_urls("https://hypeddit.com/gate2") == {"soundcloud": "https://soundcloud.com/produceralpha/real-one"}

    storage, backend = _make_env(tmp_path, monkeypatch)
    monkeypatch.setattr(store_connectors.url_req, "urlopen", lambda _r, timeout=8.0, context=None: _FakeResp({"results": [], "data": []}))
    try:
        pid, _ = _seed(storage, tmp_path / "GateLib", "Gate Track", {"project_type": "bootleg"})
        sc_cache = [{"title": "Gate Track", "artist": "Producer Alpha", "soundcloud": "https://soundcloud.com/produceralpha/gate-track", "purchase_url": "https://promo.example.com/track", "embedded_links": {}}]
        out = enrich_single_project(storage, backend.skill_bridge, pid, catalog_caches={"soundcloud": sc_cache, "bandcamp": []})
        assert out["suggested_smart_link"] == "https://promo.example.com/track" and "https://promo.example.com/track" not in fetched
    finally:
        backend.shutdown(); storage.close()


def test_bootleg_strict_isolation_and_commercial_purge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage, backend = _make_env(tmp_path, monkeypatch)
    KeychainSecrets.set_secret("songstats_api_key", "ss_secret_unused")
    polluted_rel = {"album": "Commercial 1978 Comp", "isrc": "USBAD7800001", "upc": "999999999999", "release_date": "1978-01-01",
                    "links": {"apple_music": "https://music.apple.com/us/album/wrong/999?i=888", "spotify": "https://open.spotify.com/track/badsp", "beatport": "https://www.beatport.com/track/bad/111"}}
    pop_art = {"file": "Artwork/cover.jpg", "original_source": "https://is1-ssl.mzstatic.com/image/thumb/Music/bad/1400x1400bb.jpg", "copied_at": "2026-11-09T00:00:00Z"}
    b1_id, b1_dir = _seed(storage, tmp_path / "BootLib", "Night Bootleg", {"project_type": "bootleg", "release": polluted_rel, "artwork": pop_art})
    b2_id, b2_dir = _seed(storage, tmp_path / "BootLib", "Orphan Bootleg", {"project_type": "bootleg", "release": polluted_rel, "artwork": pop_art})

    class _FailSongstats(SongstatsMcpClient):
        def ensure_initialized(self) -> list[dict[str, Any]]: raise AssertionError("Songstats must never run for bootlegs")

    monkeypatch.setattr(catalog_audit, "_http_get_json", lambda _u, headers=None, timeout=8.0: (_ for _ in ()).throw(AssertionError("Ownership HTTP blocked")))
    monkeypatch.setattr(store_connectors.url_req, "urlopen", lambda _r, timeout=8.0, context=None: (_ for _ in ()).throw(AssertionError("Commercial urlopen blocked")))
    monkeypatch.setattr(lookup_mod, "_download_image_fallback", lambda url, dest, timeout=12.0: bool(dest.write_bytes(b"SC_IMG" * 120)) if "t500x500" in url else False)

    sc_cache = [{"title": "Night Bootleg", "artist": "Producer Alpha", "soundcloud": "https://soundcloud.com/produceralpha/night-bootleg", "artwork_url": "https://i1.sndcdn.com/artworks-nb-large.jpg", "release_date": "2026-08-20", "embedded_links": {}}]
    try:
        r1 = enrich_single_project(storage, backend.skill_bridge, b1_id, apply=True, download_cover=True, repair_polluted=True, lookup_service=backend.lookup_service, catalog_caches={"soundcloud": sc_cache, "bandcamp": []}, songstats_client=_FailSongstats())
        d1 = _disk_json(b1_dir)
        assert r1["applied"] is True and r1["repaired_artwork"] is True and "apple_music" in r1["cleared_links"]
        assert d1["release"]["links"]["soundcloud"] == "https://soundcloud.com/produceralpha/night-bootleg" and d1["release"]["links"]["apple_music"] is None
        assert d1["release"]["isrc"] is None and d1["release"]["upc"] is None and d1["release"]["album"] is None and d1["release"]["release_date"] == "2026-08-20"
        assert d1["artwork"]["original_source"] == "https://i1.sndcdn.com/artworks-nb-t500x500.jpg"

        r2 = enrich_single_project(storage, backend.skill_bridge, b2_id, apply=True, download_cover=True, repair_polluted=True, lookup_service=backend.lookup_service, catalog_caches={"soundcloud": sc_cache, "bandcamp": []}, songstats_client=_FailSongstats())
        d2 = _disk_json(b2_dir)
        assert r2["applied"] is True and r2["cleared_artwork"] is True and d2["artwork"] == {} and d2["release"]["links"]["apple_music"] is None and d2["release"]["isrc"] is None and d2["release"]["release_date"] is None
    finally:
        backend.shutdown(); storage.close()


def test_ownership_audit_and_protected_artwork_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage, backend = _make_env(tmp_path, monkeypatch)
    lib = tmp_path / "AuditLib"
    p_fix, dir_fix = _seed(storage, lib, "Neon Horizon", {"release": {"links": {"apple_music": "https://music.apple.com/us/album/wrong/999?i=55501"}}, "artwork": {"file": "Artwork/cover.jpg", "original_source": "https://is1-ssl.mzstatic.com/image/thumb/Wrong/1400x1400bb.jpg", "copied_at": "2026-11-09T12:00:00Z"}})
    p_bp, dir_bp = _seed(storage, lib, "Velvet Pulse", {"release": {"links": {"apple_music": "https://music.apple.com/us/album/wrong/999?i=55502"}}, "artwork": {"file": "Artwork/cover.jpg", "original_source": "https://geo-media.beatport.com/image_size/1400x1400/bp-keep.jpg", "copied_at": "2026-11-09T12:00:00Z"}})
    p_loc, dir_loc = _seed(storage, lib, "Manual Art", {"project_type": "remix", "remixer": "Producer Alpha", "artwork": {"file": "Artwork/cover.png", "original_source": "~/Downloads/custom.png", "copied_at": "2026-11-09T12:00:00Z"}})

    def _mock_urlopen(req: Any, timeout: float = 8.0, context: Any = None) -> _FakeResp:
        u = getattr(req, "full_url", str(req))
        if "itunes.apple.com/lookup" in u:
            return _FakeResp({"results": [{"trackId": tid, "artistName": "Unrelated Act", "trackName": f"Wrong {tid}", "artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/Wrong/100x100bb.jpg"} for tid in (55501, 55502)]})
        if "itunes.apple.com/search" in u and "neon" in u.lower():
            return _FakeResp({"results": [{"trackId": 77701, "trackName": "Neon Horizon", "artistName": "Producer Alpha", "trackViewUrl": "https://music.apple.com/us/album/neon-horizon/88801?i=77701", "collectionName": "Neon EP", "releaseDate": "2026-10-01T00:00:00Z", "artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/RealAlpha/100x100bb.jpg"}]})
        if "itunes.apple.com/search" in u and "manual" in u.lower():
            return _FakeResp({"results": [{"trackId": 77703, "trackName": "Manual Art", "artistName": "Producer Alpha", "trackViewUrl": "https://music.apple.com/us/album/manual-art/88803?i=77703", "artworkUrl100": "https://is1-ssl.mzstatic.com/image/thumb/ManualOnline/100x100bb.jpg"}]})
        return _FakeResp({"results": [], "data": []})

    dl_urls: list[str] = []
    def _mock_dl(url: str, dest: Path, timeout: float = 12.0) -> bool:
        dl_urls.append(url)
        if "1400x1400/cdn99" in url:
            return False
        dest.parent.mkdir(parents=True, exist_ok=True); dest.write_bytes(b"COVER_OK" * 120); return True

    monkeypatch.setattr(store_connectors.url_req, "urlopen", _mock_urlopen)
    monkeypatch.setattr(store_connectors, "curl_fetch_text", lambda _u, timeout=8.0: "")
    monkeypatch.setattr(lookup_mod, "_download_image_fallback", _mock_dl)
    try:
        rows = [storage.get_project_row(pid) for pid in (p_fix, p_bp, p_loc)]
        omap = prefetch_link_ownership_map([r for r in rows if r is not None])
        assert is_protected_artwork(rows[0]["artwork"]) is False and is_protected_artwork(rows[1]["artwork"]) is True and is_protected_artwork(rows[2]["artwork"]) is True  # type: ignore[index]
        a_fix, a_bp = audit_project_pollution(rows[0], "Neon Horizon", "Producer Alpha", (), omap), audit_project_pollution(rows[1], "Velvet Pulse", "Producer Alpha", (), omap)  # type: ignore[arg-type]
        assert "apple_music" in a_fix["bad_links"] and a_fix["polluted_artwork"] is True and "apple_music" in a_bp["bad_links"] and a_bp["polluted_artwork"] is False

        res_fix = enrich_single_project(storage, backend.skill_bridge, p_fix, apply=True, download_cover=True, repair_polluted=True, lookup_service=backend.lookup_service, ownership_map=omap)
        assert "apple_music" in res_fix["repaired_links"] and res_fix["repaired_artwork"] is True
        assert _disk_json(dir_fix)["release"]["links"]["apple_music"] == "https://music.apple.com/us/album/neon-horizon/88801?i=77701"
        assert _disk_json(dir_fix)["artwork"]["original_source"] == "https://is1-ssl.mzstatic.com/image/thumb/RealAlpha/1400x1400bb.jpg"

        res_bp = enrich_single_project(storage, backend.skill_bridge, p_bp, apply=True, download_cover=True, repair_polluted=True, lookup_service=backend.lookup_service, ownership_map=omap)
        assert "apple_music" in res_bp["cleared_links"] and res_bp["repaired_artwork"] is False and _disk_json(dir_bp)["artwork"]["original_source"] == "https://geo-media.beatport.com/image_size/1400x1400/bp-keep.jpg"

        res_loc = enrich_single_project(storage, backend.skill_bridge, p_loc, apply=True, download_cover=True, repair_polluted=True, lookup_service=backend.lookup_service, ownership_map=omap)
        assert res_loc["new_artwork_available"] is False and res_loc["repaired_artwork"] is False and _disk_json(dir_loc)["artwork"]["original_source"] == "~/Downloads/custom.png"

        backend.lookup_service.set_project_artwork(p_loc, "https://geo-media.beatport.com/image_size/1400x1400/cdn99.jpg")
        assert dl_urls[-2:] == ["https://geo-media.beatport.com/image_size/1400x1400/cdn99.jpg", "https://geo-media.beatport.com/image_size/500x500/cdn99.jpg"]
        assert _disk_json(dir_loc)["artwork"]["original_source"] == "https://geo-media.beatport.com/image_size/500x500/cdn99.jpg"
        assert "spotify" in audit_project_pollution({"project_type": "original", "release": {"links": {"spotify": "https://open.spotify.com/track/spWrong"}}}, "Velvet Pulse", "Producer Alpha", (), {"apple": {}, "spotify": {"spWrong": {"artist": "Other Artist", "title": "Wrong"}}})["bad_links"]
        ov = enrich_single_project(storage, backend.skill_bridge, p_loc, apply=True, download_cover=True, overwrite_existing=True, lookup_service=backend.lookup_service)
        assert ov["new_artwork_available"] is True and "Real" not in _disk_json(dir_loc)["artwork"]["original_source"] and "mzstatic.com" in _disk_json(dir_loc)["artwork"]["original_source"]
    finally:
        backend.shutdown(); storage.close()
