"""Integration tests for v0.6.0 store connectors, batch lookup jobs, and duplicate project merge."""

from __future__ import annotations

import html, json, sys, threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib import parse as url_parse
import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from studio_vault.backend import AppBackend  # noqa: E402
from studio_vault.config.paths import expand_path, sanitize_tilde, stable_id  # noqa: E402
from studio_vault.config.settings import AppSettings  # noqa: E402
from studio_vault.core import store_connectors  # noqa: E402
from studio_vault.core.catalog_crawlers import fetch_bandcamp_catalog_index, fetch_soundcloud_catalog_index, inspect_bandcamp_release_url, query_apple_and_deezer, query_discogs_mb_traxsource  # noqa: E402
from studio_vault.core.release_and_mixes import resolve_als_disk_map  # noqa: E402
from studio_vault.core.release_enricher import enrich_single_project  # noqa: E402
from studio_vault.core.scanner import LibraryScanner  # noqa: E402
from studio_vault.core.store_connectors import KeychainSecrets, clean_store_url, extract_store_urls_from_html, is_polluted_store_link, titles_match_strict  # noqa: E402
from studio_vault.storage import ProjectJsonSync, StudioStorage  # noqa: E402
from tests.conftest import write_pcm16_wav_fixture  # noqa: E402


class _FakeResp:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._raw = json.dumps(payload).encode("utf-8")
    def read(self) -> bytes: return self._raw
    def __enter__(self) -> _FakeResp: return self
    def __exit__(self, *args: object) -> bool: return False


def _make_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, watched: list[str] | None = None) -> tuple[StudioStorage, AppBackend]:
    monkeypatch.setenv("STUDIO_VAULT_KEYCHAIN_FAKE_FILE", str(tmp_path / "fake_keychain.json"))
    monkeypatch.setattr(KeychainSecrets, "_run_security", staticmethod(lambda _a: (_ for _ in ()).throw(AssertionError("Real /usr/bin/security blocked"))))
    storage = StudioStorage(tmp_path / "studio_vault_v06.db")
    storage.save_settings(AppSettings(
        watched_library_dirs=list(watched or []), primary_artist="Producer Alpha",
        primary_artist_aliases=["Alpha Studio"], ableton_skill_dir=str(tmp_path / "isolated_skill"),
        watcher_enabled=False, spotlight_discovery_enabled=False,
    ))
    return storage, AppBackend(storage, auto_start_background=False)


def _write_project(proj_dir: Path, title: str, meta: dict[str, Any], *, als_name: str | None = None, als_bytes: bytes = b"ALS") -> Path:
    proj_dir.mkdir(parents=True, exist_ok=True)
    als_fn = als_name or f"{title}.als"
    (proj_dir / als_fn).write_bytes(als_bytes)
    payload: dict[str, Any] = {
        "schema_version": "2.0.0", "title": title, "artist": meta.get("artist", "Producer Alpha"),
        "project_type": meta.get("project_type", "original"), "status": meta.get("status", "signed/released"),
        "bpm": meta.get("bpm", "126"), "scale": meta.get("scale", ""), "als_file": als_fn,
        "release": dict(meta.get("release", {})), "history": [],
    }
    for k in ("genre", "pinned_files", "versions", "remixer"):
        if k in meta:
            payload[k] = meta[k]
    (proj_dir / "project.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return proj_dir


def _disk_json(proj_dir: Path) -> dict[str, Any]:
    return json.loads((proj_dir / "project.json").read_text(encoding="utf-8"))


def test_url_hygiene_pollution_and_repair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert titles_match_strict("To Be Mine", "Meant To Be") is False
    assert titles_match_strict("The Party", "The Party (Bootleg)") is True
    assert clean_store_url("spotify", "https://open.spotify.com/track/ABC123?si=deadbeef") == "https://open.spotify.com/track/ABC123"
    assert clean_store_url("apple_music", "https://geo.music.apple.com/us/album/_/123456?i=789&uo=4&ct=odesli_http") == "https://music.apple.com/us/album/123456?i=789"

    extracted = extract_store_urls_from_html(
        '<a href="https://www.beatport.com/release/vault-ep/456789/?utm_source=x">BP</a>'
        '<a href="https://www.traxsource.com/title/234567/vault-ep?fbclid=y">TS</a>'
    )
    assert extracted["beatport"] == "https://www.beatport.com/release/vault-ep/456789"
    assert extracted["traxsource"] == "https://www.traxsource.com/title/234567/vault-ep"

    assert is_polluted_store_link("apple_music", "https://geo.music.apple.com/us/album/_/555?i=777&ct=odesli_http", "To Be Mine", "Producer Alpha") is True
    assert is_polluted_store_link("soundcloud", "https://soundcloud.com/label/meant-to-be", "To Be Mine") is True
    assert is_polluted_store_link("bandcamp", "https://label.bandcamp.com/track/meant-to-be", "To Be Mine") is True
    assert is_polluted_store_link("bandcamp", "https://fvlabel.bandcamp.com/album/5-years-of-fv", "To Be Mine", album="5 Years of FV") is False
    assert is_polluted_store_link("beatport", "https://www.beatport.com/release/to-be-mine/12345", "To Be Mine") is False
    assert is_polluted_store_link("traxsource", "https://www.traxsource.com/title/888/to-be-mine", "To Be Mine") is False

    storage, backend = _make_env(tmp_path, monkeypatch)
    try:
        p1_dir = _write_project(tmp_path / "Lib" / "To Be Mine" / "To Be Mine Project", "To Be Mine", {"release": {"album": "5 Years of FV", "links": {
            "apple_music": "https://geo.music.apple.com/us/album/_/555?i=777&uo=4&ct=odesli_http",
            "soundcloud": "https://soundcloud.com/artist/meant-to-be",
            "bandcamp": "https://fvlabel.bandcamp.com/album/5-years-of-fv",
            "beatport": "https://www.beatport.com/release/to-be-mine/12345",
            "traxsource": "https://www.traxsource.com/title/888/to-be-mine",
        }}})
        p1_id = ProjectJsonSync.ingest_project_json(storage, str(p1_dir.parent), str(p1_dir), None, force=True)
        p2_dir = _write_project(tmp_path / "Lib" / "To Be Mine Dub" / "To Be Mine Dub Project", "To Be Mine", {"release": {"links": {"bandcamp": "https://other.bandcamp.com/track/meant-to-be"}}})
        p2_id = ProjectJsonSync.ingest_project_json(storage, str(p2_dir.parent), str(p2_dir), None, force=True)

        monkeypatch.setattr(store_connectors, "curl_fetch_text", lambda _u, timeout=8.0: "")
        monkeypatch.setattr(store_connectors.url_req, "urlopen", lambda req, timeout=8.0, context=None: _FakeResp(
            {"results": [{"trackName": "To Be Mine", "artistName": "Producer Alpha", "trackViewUrl": "https://music.apple.com/us/album/to-be-mine/555?i=777&uo=4", "collectionName": "5 Years of FV", "releaseDate": "2026-04-01T00:00:00Z", "trackId": 777}]}
            if "itunes.apple.com/search" in getattr(req, "full_url", str(req)) else {"results": [], "data": []}
        ))
        res = enrich_single_project(storage, backend.skill_bridge, p1_id, apply=True, repair_polluted=True)
        assert "apple_music" in res["repaired_links"] and "soundcloud" in res["cleared_links"]
        dl = _disk_json(p1_dir)["release"]["links"]
        assert dl["apple_music"] == "https://music.apple.com/us/album/to-be-mine/555?i=777" and dl["soundcloud"] is None
        assert dl["bandcamp"] == "https://fvlabel.bandcamp.com/album/5-years-of-fv"
        assert dl["beatport"] == "https://www.beatport.com/release/to-be-mine/12345"
        assert dl["traxsource"] == "https://www.traxsource.com/title/888/to-be-mine"
        res2 = enrich_single_project(storage, backend.skill_bridge, p2_id, apply=True, repair_polluted=True)
        assert "bandcamp" in res2["cleared_links"] and _disk_json(p2_dir)["release"]["links"]["bandcamp"] is None
    finally:
        backend.shutdown()
        storage.close()


def test_connectors_crawlers_guards_and_credentials(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sc_hyd = json.dumps([{"hydratable": "playlist", "data": {"tracks": [{"id": 999}]}}])
    bc_items = html.escape(json.dumps([{"page_url": "/album/5-years-of-fv", "title": "5 Years of FV", "artist": "Various Artists"}]), quote=True)
    bc_tralbum = json.dumps({
        "item_type": "album", "artist": "Various Artists", "album_release_date": "10 Jun 2026 00:00:00 GMT",
        "current": {"title": "5 Years of FV"},
        "trackinfo": [{"title": "Producer Alpha - Wrong With", "title_link": "/track/wrong-with", "isrc": "GBFV2600007"}],
    })
    rss_xml = (
        "<rss version='2.0'><channel><item><title>Hidden Vault</title>"
        "<link>https://soundcloud.com/labelimp/hidden-vault?in=produceralpha/sets/released-music</link>"
        "<guid>tag:soundcloud,2010:tracks/999</guid><pubDate>Fri, 15 May 2026 00:00:00 +0000</pubDate>"
        "</item></channel></rss>"
    )

    def _mock_curl(url: str, timeout: float = 8.0) -> str:
        if "soundcloud.com/produceralpha/sets/released-music" in url:
            return f"<script>window.__sc_hydration = {sc_hyd};</script>"
        if "soundcloud.com/oembed" in url and "999" in url:
            return json.dumps({"title": "Hidden Vault by Label Imp", "author_name": "Label Imp", "author_url": "https://soundcloud.com/labelimp", "description": "Buy: https://www.beatport.com/release/hidden-vault/777888?utm_source=sc"})
        if url == "https://soundcloud.com/labelimp":
            return '<meta content="soundcloud://users:4242">'
        if "feeds.soundcloud.com/users/soundcloud:users:4242/sounds.rss" in url:
            return rss_xml
        if url.endswith("fvlabel.bandcamp.com/music"):
            return f'<div data-client-items="{bc_items}"></div>'
        if url.endswith("fvlabel.bandcamp.com/album/5-years-of-fv"):
            return f"<script>var TralbumData = {bc_tralbum};</script>"
        if url == "https://song.link/i/601":
            return '<a href="https://geo.music.apple.com/us/album/_/501?i=601&uo=4&ct=odesli_http">Apple</a><a href="https://open.spotify.com/track/sp601?si=junk">Spotify</a>'
        if "traxsource.com/search" in url:
            return "<html><title>Just a moment...</title></html>"
        return ""

    def _mock_urlopen(req: Any, timeout: float = 8.0, context: Any = None) -> _FakeResp:
        u = getattr(req, "full_url", str(req))
        q = url_parse.parse_qs(url_parse.urlsplit(u).query)
        if "accounts.spotify.com/api/token" in u:
            return _FakeResp({"access_token": "tok_secret_value", "expires_in": 3600})
        if "itunes.apple.com/search" in u:
            return _FakeResp({"results": [{"trackName": "Wrong With", "artistName": "Producer Alpha", "trackViewUrl": "https://music.apple.com/us/album/wrong-with/501?i=601&uo=4", "collectionName": "5 Years of FV", "releaseDate": "2026-06-10T07:00:00Z", "trackId": 601}]})
        if "api.deezer.com/search" in u:
            return _FakeResp({"data": [{"id": 7701, "title": "Wrong With", "artist": {"name": "Producer Alpha"}}]} if (q.get("q") or [""])[0] == 'track:"Wrong With" album:"5 Years of FV"' else {"data": []})
        if u.endswith("api.deezer.com/track/7701"):
            return _FakeResp({"id": 7701, "isrc": "GBFV2600007", "release_date": "2026-06-10", "album": {"id": 8801}})
        if u.endswith("api.deezer.com/album/8801"):
            return _FakeResp({"id": 8801, "upc": "5050000008801", "label": "FV Records"})
        return _FakeResp({"results": [], "data": [], "recordings": []})

    monkeypatch.setattr(store_connectors, "curl_fetch_text", _mock_curl)
    monkeypatch.setattr(store_connectors.url_req, "urlopen", _mock_urlopen)

    sc_idx = fetch_soundcloud_catalog_index("https://soundcloud.com/produceralpha")
    assert len(sc_idx) == 1 and sc_idx[0]["title"] == "Hidden Vault"
    assert sc_idx[0]["soundcloud"] == "https://soundcloud.com/labelimp/hidden-vault" and sc_idx[0]["release_date"] == "2026-05-15"
    assert sc_idx[0]["embedded_links"]["beatport"] == "https://www.beatport.com/release/hidden-vault/777888"

    bc_idx = fetch_bandcamp_catalog_index(["https://fvlabel.bandcamp.com/music"], target_hints=["Wrong With"])
    assert len(bc_idx) == 1 and bc_idx[0]["artist"] == "Producer Alpha" and bc_idx[0]["title"] == "Wrong With"
    assert inspect_bandcamp_release_url("https://fvlabel.bandcamp.com/album/5-years-of-fv", "Wrong With", "Producer Alpha")["bandcamp"] == "https://fvlabel.bandcamp.com/track/wrong-with"

    ad = query_apple_and_deezer("Producer Alpha Wrong With", "Wrong With", "Producer Alpha", (), album_hint="5 Years of FV")
    assert ad["links"]["apple_music"] == "https://music.apple.com/us/album/wrong-with/501?i=601"
    assert ad["links"]["spotify"] == "https://open.spotify.com/track/sp601"
    assert ad["isrc"] == "GBFV2600007" and ad["upc"] == "5050000008801" and "Deezer" in ad["sources"]

    fake_bridge = SimpleNamespace(get_lib=lambda name: SimpleNamespace(search_musicbrainz=lambda _t, _a: {"album": "False Match Album", "label": "False Label"}) if name == "track_lookup" else None)
    assert query_discogs_mb_traxsource(fake_bridge, "Wrong With", "Producer Alpha", (), include_traxsource=True) == {"links": {}, "sources": []}

    storage, backend = _make_env(tmp_path, monkeypatch)
    try:
        p_dir = _write_project(tmp_path / "Lib" / "Wrong With" / "Wrong With Project", "Wrong With", {"release": {"album": "5 Years of FV", "links": {"bandcamp": "https://fvlabel.bandcamp.com/album/5-years-of-fv"}}})
        pid = ProjectJsonSync.ingest_project_json(storage, str(p_dir.parent), str(p_dir), None, force=True)
        enriched = enrich_single_project(storage, backend.skill_bridge, pid, apply=True)
        assert enriched["new_links"]["bandcamp"] == "https://fvlabel.bandcamp.com/track/wrong-with"
        assert _disk_json(p_dir)["release"]["links"]["bandcamp"] == "https://fvlabel.bandcamp.com/track/wrong-with"

        backend.dispatch_rpc("catalog_credentials_save", {"spotify_client_id": "cid_val_99", "spotify_client_secret": "csec_val_99"})
        cred_res = backend.dispatch_rpc("catalog_credentials_test")
        assert cred_res["ok"] is True and cred_res["spotify_valid"] is True
        dumped = json.dumps(cred_res)
        assert "cid_val_99" not in dumped and "csec_val_99" not in dumped and "tok_secret_value" not in dumped
    finally:
        backend.shutdown()
        storage.close()


def test_batch_lookup_jobs_complete_and_cancel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage, backend = _make_env(tmp_path, monkeypatch)
    slow_gate = threading.Event()
    try:
        lib = tmp_path / "JobsLib"
        for title, ptype in (("Alpha Track", "original"), ("Beta Rework", "remix")):
            pd = _write_project(lib / title / f"{title} Project", title, {"project_type": ptype})
            ProjectJsonSync.ingest_project_json(storage, str(pd.parent), str(pd), None, force=True)

        monkeypatch.setattr(store_connectors, "curl_fetch_text", lambda _u, timeout=8.0: "")
        monkeypatch.setattr(store_connectors.url_req, "urlopen", lambda req, timeout=8.0, context=None: _FakeResp(
            {"results": [{"trackName": "Alpha Track", "artistName": "Producer Alpha", "trackViewUrl": "https://music.apple.com/us/album/alpha-track/11?i=22", "releaseDate": "2026-03-01T00:00:00Z", "trackId": 22}]}
            if "itunes.apple.com/search" in getattr(req, "full_url", str(req)) and "Alpha" in getattr(req, "full_url", str(req)) else {"results": [], "data": []}
        ))
        started = backend.dispatch_rpc("batch_lookup_start", {"dry_run": True})
        assert started["job_id"] and started["total"] == 2
        snap: dict[str, Any] = {}
        for _ in range(150):
            snap = backend.dispatch_rpc("batch_lookup_status", {"job_id": started["job_id"]})
            if snap["state"] != "running":
                break
            threading.Event().wait(0.02)
        assert snap["state"] == "completed" and snap["result"]["matched_count"] == 1
        assert len(snap["result"]["buckets"]["original"]) == 1 and len(snap["result"]["buckets"]["remix"]) == 1

        for idx in range(6):
            sd = _write_project(lib / f"Slow Song {idx}" / f"Slow Song {idx} Project", f"Slow Song {idx}", {})
            ProjectJsonSync.ingest_project_json(storage, str(sd.parent), str(sd), None, force=True)

        seen_lock, seen_calls, first_hit = threading.Lock(), 0, threading.Event()
        def _slow_urlopen(req: Any, timeout: float = 8.0, context: Any = None) -> _FakeResp:
            nonlocal seen_calls
            if "itunes.apple.com/search" in getattr(req, "full_url", str(req)):
                with seen_lock:
                    seen_calls += 1
                    is_first = seen_calls == 1
                if is_first:
                    first_hit.set()
                else:
                    slow_gate.wait(timeout=0.45)
            return _FakeResp({"results": [], "data": []})

        monkeypatch.setattr(store_connectors.url_req, "urlopen", _slow_urlopen)
        slow_start = backend.dispatch_rpc("batch_lookup_start", {"dry_run": True})
        assert first_hit.wait(timeout=3.0)
        cancelled = backend.dispatch_rpc("batch_lookup_cancel", {"job_id": slow_start["job_id"]})
        assert cancelled["ok"] is True and cancelled["state"] == "cancelled"
        assert cancelled["result"]["cancelled"] is True and "buckets" in cancelled["result"] and len(cancelled["result"]["results"]) < 8
        assert backend.dispatch_rpc("batch_lookup_status", {"job_id": slow_start["job_id"]})["state"] == "cancelled"
    finally:
        slow_gate.set()
        backend.shutdown()
        storage.close()


def test_nondestructive_duplicate_merge_scan_and_unmerge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lib_root = tmp_path / "Library"
    storage, backend = _make_env(tmp_path, monkeypatch, watched=[str(lib_root)])
    launched: list[str] = []
    monkeypatch.setitem(backend._native_callbacks, "open_in_ableton", lambda p, _a=None: launched.append(str(p)) or True)
    try:
        prim_dir = _write_project(
            lib_root / "Rejoice" / "Rejoice Project", "Rejoice",
            {"status": "wip", "release": {"links": {"spotify": "https://open.spotify.com/track/rejoice1"}}},
            als_name="Rejoice.als", als_bytes=b"PRIM_ALS",
        )
        write_pcm16_wav_fixture(prim_dir / "Demos" / "Rejoice_Original.wav")
        sec_dir = _write_project(
            lib_root / "Rejoice - Extended Mix" / "Rejoice - Extended Mix Project", "Rejoice - Extended Mix",
            {"status": "signed/released", "scale": "A Minor", "genre": "Progressive House",
             "release": {"label": "Vault Records", "release_date": "2026-08-14", "links": {"bandcamp": "https://produceralpha.bandcamp.com/track/rejoice"}}},
            als_name="Rejoice - Extended Mix.als", als_bytes=b"SEC_ALS",
        )
        write_pcm16_wav_fixture(sec_dir / "Demos" / "Rejoice_Extended.wav")
        ep1_dir = _write_project(lib_root / "EP Folder" / "Track One Project", "Track One", {}, als_name="Track One.als")
        ep2_dir = _write_project(lib_root / "EP Folder" / "Track Two Project", "Track Two", {}, als_name="Track Two.als")

        LibraryScanner(storage, backend.skill_bridge, backend.bounce_indexer).scan_roots([str(lib_root)], force=True)
        prim_id, sec_id = stable_id(str(prim_dir.resolve())), stable_id(str(sec_dir.resolve()))
        ep1_id, ep2_id = stable_id(str(ep1_dir.resolve())), stable_id(str(ep2_dir.resolve()))
        assert storage.get_project_row(ep1_id)["song_folder"] == storage.get_project_row(ep2_id)["song_folder"]  # type: ignore[index]

        dups = backend.dispatch_rpc("find_duplicate_projects")
        assert dups["duplicate_count"] == 1 and dups["groups"][0]["primary"]["project_id"] == prim_id
        assert [s["project_id"] for s in dups["groups"][0]["secondaries"]] == [sec_id]

        merged = backend.dispatch_rpc("merge_duplicate_projects", {"primary_id": prim_id, "secondary_ids": [sec_id]})
        assert merged["ok"] is True and merged["duplicate_count"] == 0
        assert (prim_dir / "Rejoice.als").read_bytes() == b"PRIM_ALS" and (sec_dir / "Rejoice - Extended Mix.als").read_bytes() == b"SEC_ALS"
        assert (prim_dir / "Demos" / "Rejoice_Original.wav").is_file() and (sec_dir / "Demos" / "Rejoice_Extended.wav").is_file()
        assert _disk_json(sec_dir)["merged_into"] == prim_id and storage.get_project_row(sec_id) is None

        detail = backend.dispatch_rpc("get_project_detail", {"project_id": prim_id})
        assert detail["status"] == "signed/released" and detail["scale"] == "A Minor" and detail["camelot"] == "8A"
        assert detail["genre"] == "Progressive House" and detail["release"]["label"] == "Vault Records" and detail["release"]["release_date"] == "2026-08-14"
        assert detail["release"]["links"]["spotify"] == "https://open.spotify.com/track/rejoice1"
        assert detail["release"]["links"]["bandcamp"] == "https://produceralpha.bandcamp.com/track/rejoice"
        assert len(detail["merged_project_dirs"]) == 1 and expand_path(detail["merged_project_dirs"][0]) == sec_dir.resolve()
        assert "Rejoice - Extended Mix.als" in resolve_als_disk_map(storage.get_project_row(prim_id))  # type: ignore[arg-type]
        assert "Rejoice - Extended Mix.als" in detail["als_paths_map"] and "Rejoice - Extended Mix.als" in detail["pinned_files"]
        assert any(v.filename == "Rejoice - Extended Mix.als" and v.is_pinned and v.mix_type == "Extended Mix" for v in detail["versions"])
        assert {Path(b.file_path_tilde).name for b in detail["bounces"]} == {"Rejoice_Original.wav", "Rejoice_Extended.wav"}

        opened = backend.dispatch_rpc("open_project_als", {"project_id": prim_id, "filename": "Rejoice - Extended Mix.als"})
        assert opened["ok"] is True and opened["als_file"] == "Rejoice - Extended Mix.als"
        assert launched == [str(sec_dir.resolve() / "Rejoice - Extended Mix.als")]

        LibraryScanner(storage, backend.skill_bridge, backend.bounce_indexer).scan_roots([str(lib_root)], force=True)
        assert storage.get_project_row(sec_id) is None and backend.dispatch_rpc("find_duplicate_projects")["duplicate_count"] == 0
        assert {c.project_id for c in backend.dispatch_rpc("list_projects")} == {prim_id, ep1_id, ep2_id}

        unmerged = backend.dispatch_rpc("unmerge_project_dir", {"primary_id": prim_id, "merged_dir": sanitize_tilde(sec_dir)})
        assert unmerged["ok"] is True and unmerged["restored_id"] == sec_id
        assert storage.get_project_row(sec_id) is not None and "merged_into" not in _disk_json(sec_dir)
        assert unmerged["detail"]["merged_project_dirs"] == []
        assert {Path(b.file_path_tilde).name for b in unmerged["detail"]["bounces"]} == {"Rejoice_Original.wav"}
        assert {Path(b.file_path_tilde).name for b in storage.list_bounces(sec_id)} == {"Rejoice_Extended.wav"}
        assert backend.dispatch_rpc("find_duplicate_projects")["duplicate_count"] == 1
    finally:
        backend.shutdown()
        storage.close()
