"""Integration tests for v0.5.0 release enrichment, Smart-Link expansion, Keychain auth, and 3-bucket batch lookup."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib import parse as url_parse

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from studio_vault.backend import AppBackend  # noqa: E402
from studio_vault.config.settings import AppSettings  # noqa: E402
from studio_vault.core import store_connectors  # noqa: E402
from studio_vault.core.store_connectors import KeychainSecrets, artist_matches_studio, titles_match_strict  # noqa: E402
from studio_vault.storage import ProjectJsonSync, StudioStorage  # noqa: E402


class _FakeHttpResponse:
    def __init__(self, payload: dict[str, Any] | bytes) -> None:
        self._raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self) -> _FakeHttpResponse:
        return self

    def __exit__(self, *args: object) -> bool:
        return False


def _make_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, sc_url: str = "", bc_urls: list[str] | None = None
) -> tuple[StudioStorage, AppBackend]:
    monkeypatch.setenv("STUDIO_VAULT_KEYCHAIN_FAKE_FILE", str(tmp_path / "fake_keychain.json"))
    monkeypatch.setattr(
        KeychainSecrets,
        "_run_security",
        staticmethod(lambda _a: (_ for _ in ()).throw(AssertionError("Real /usr/bin/security must never run"))),
    )
    storage = StudioStorage(tmp_path / "studio_vault_v05.db")
    storage.save_settings(
        AppSettings(
            primary_artist="Producer Alpha",
            primary_artist_aliases=["Alpha Studio"],
            soundcloud_profile_url=sc_url,
            bandcamp_profile_urls=list(bc_urls or []),
            ableton_skill_dir=str(tmp_path / "isolated_skill"),
        )
    )
    return storage, AppBackend(storage, auto_start_background=False)


def _seed_project(storage: StudioStorage, base: Path, song_name: str, meta: dict[str, Any]) -> tuple[str, Path]:
    song_dir = base / song_name
    proj_dir = song_dir / f"{song_name} Project"
    proj_dir.mkdir(parents=True, exist_ok=True)
    als_name = str(meta.get("als_file") or f"{song_name}.als")
    (proj_dir / als_name).write_bytes(b"ALS_DATA")
    payload: dict[str, Any] = {
        "schema_version": "2.0.0",
        "title": meta.get("title", song_name),
        "artist": meta.get("artist", "Producer Alpha"),
        "remixer": meta.get("remixer"),
        "project_type": meta.get("project_type", "original"),
        "status": meta.get("status", "signed/released"),
        "bpm": meta.get("bpm", 126),
        "scale": meta.get("scale", "A Minor"),
        "als_file": als_name,
        "release": dict(meta.get("release", {})),
        "history": [],
    }
    (proj_dir / "project.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
    pid = ProjectJsonSync.ingest_project_json(storage, str(song_dir), str(proj_dir), None, force=True)
    return pid, proj_dir


def _disk_json(proj_dir: Path) -> dict[str, Any]:
    return json.loads((proj_dir / "project.json").read_text(encoding="utf-8"))


def test_title_artist_matching_and_hypeddit_migration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert titles_match_strict("The Party", "The Party (Bootleg)") is True
    assert titles_match_strict("The Party", "Rock The Party") is False
    assert titles_match_strict("Only Girl (in the World)", "ONLYGIRL") is True
    assert titles_match_strict("Maps", "Maps") is True
    assert titles_match_strict("Maps", "Maps to the Stars") is False

    assert artist_matches_studio("Producer-Alpha", "Producer Alpha") is True
    assert artist_matches_studio("Studio Duo & Guest", "Producer Alpha", ("Studio Duo",)) is True
    assert artist_matches_studio("Other Producer", "Producer Alpha", ("Studio Duo",)) is False

    storage, backend = _make_env(tmp_path, monkeypatch)
    try:
        pid, proj_dir = _seed_project(
            storage, tmp_path / "MigLib", "Legacy Hypeddit", {"release": {"links": {"hypeddit": "https://hypeddit.com/x"}}}
        )
        detail = backend.dispatch_rpc("get_project_detail", {"project_id": pid})
        assert detail["release"]["links"]["smart_link"] == "https://hypeddit.com/x"
        assert "hypeddit" not in detail["release"]["links"]

        updated = backend.dispatch_rpc(
            "update_project_metadata",
            {"project_id": pid, "fields": {"release": {"links": {"smart_link": "https://song.link/y"}}}},
        )
        assert updated["release"]["links"]["smart_link"] == "https://song.link/y"
        disk_links = _disk_json(proj_dir)["release"]["links"]
        assert disk_links["smart_link"] == "https://song.link/y" and "hypeddit" not in disk_links
    finally:
        backend.shutdown()
        storage.close()


def test_expand_smart_link_extracts_store_urls(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage, backend = _make_env(tmp_path, monkeypatch)
    try:
        pid, proj_dir = _seed_project(
            storage, tmp_path / "SmartLib", "Neon Pulse",
            {"release": {"links": {"spotify": "https://open.spotify.com/track/KEEP123"}}},
        )
        smart_html = (
            '<a href="https://open.spotify.com/track/OVERWRITE999?si=track">Spotify</a>'
            '<a href="https://music.apple.com/us/album/neon-pulse/123456?i=789">Apple</a>'
            '<a href="https://studioduo.bandcamp.com/track/neon-pulse?from=promo">Bandcamp</a>'
            '<a href="https://www.beatport.com/track/neon-pulse/555123?utm=smart">Beatport</a>'
            '<a href="https://soundcloud.com/studio-duo/neon-pulse?si=tracking123&amp;utm_source=ig">SC</a>'
        )
        monkeypatch.setattr(
            store_connectors, "curl_fetch_text",
            lambda url, timeout=8.0: smart_html if url == "https://smartlink.example.com/song" else "",
        )
        res = backend.dispatch_rpc(
            "expand_smart_link", {"project_id": pid, "smart_url": "https://smartlink.example.com/song", "apply": True}
        )
        assert res["ok"] is True and res["applied"] is True
        disk_links = _disk_json(proj_dir)["release"]["links"]
        assert disk_links["smart_link"] == "https://smartlink.example.com/song"
        assert disk_links["spotify"] == "https://open.spotify.com/track/KEEP123"
        assert disk_links["apple_music"] == "https://music.apple.com/us/album/neon-pulse/123456?i=789"
        assert disk_links["bandcamp"] == "https://studioduo.bandcamp.com/track/neon-pulse"
        assert disk_links["beatport"] == "https://www.beatport.com/track/neon-pulse/555123"
        assert disk_links["soundcloud"] == "https://soundcloud.com/studio-duo/neon-pulse"
    finally:
        backend.shutdown()
        storage.close()


def test_keychain_credentials_and_spotify_lookup_isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage, backend = _make_env(tmp_path, monkeypatch)
    fake_kc = tmp_path / "fake_keychain.json"
    monkeypatch.setenv("STUDIO_VAULT_KEYCHAIN_FAKE_FILE", str(fake_kc))
    try:
        assert backend.dispatch_rpc("catalog_credentials_status") == {
            "spotify_configured": False, "odesli_configured": False, "songstats_configured": False,
        }
        saved = backend.dispatch_rpc(
            "catalog_credentials_save",
            {"spotify_client_id": "fake_client_id", "spotify_client_secret": "fake_secret", "odesli_api_key": "fake_odesli"},
        )
        assert saved == {"ok": True, "spotify_configured": True, "odesli_configured": True, "songstats_configured": False}
        assert fake_kc.is_file()
        for raw_secret in ("fake_client_id", "fake_secret", "fake_odesli"):
            assert raw_secret not in json.dumps(saved)
            assert raw_secret not in json.dumps(backend.dispatch_rpc("catalog_credentials_status"))

        monkeypatch.setattr(store_connectors, "curl_fetch_text", lambda _url, timeout=8.0: "")

        def _mock_urlopen(req: Any, timeout: float = 8.0, context: Any = None) -> _FakeHttpResponse:
            u = getattr(req, "full_url", str(req))
            if "accounts.spotify.com/api/token" in u:
                return _FakeHttpResponse({"access_token": "fake_sp_token", "expires_in": 3600})
            if "api.spotify.com/v1/search" in u:
                return _FakeHttpResponse({"tracks": {"items": [{
                    "id": "sp999", "name": "Starlight", "artists": [{"name": "Producer Alpha"}],
                    "external_urls": {"spotify": "https://open.spotify.com/track/sp999"},
                    "external_ids": {"isrc": "USXYZ2600042"},
                    "album": {"id": "alb999", "name": "Vault Single", "release_date": "2026-07-01", "images": []},
                }]}})
            if "api.spotify.com/v1/albums/alb999" in u:
                return _FakeHttpResponse({"external_ids": {"upc": "888888888881"}, "label": "Vault Imprint"})
            return _FakeHttpResponse({"results": [], "data": []})

        monkeypatch.setattr(store_connectors.url_req, "urlopen", _mock_urlopen)

        pid, proj_dir = _seed_project(storage, tmp_path / "SpotifyLib", "Starlight", {"status": "signed/released"})
        res = backend.dispatch_rpc("online_lookup", {"project_id": pid, "apply_result": True})
        assert res["applied"] is True and "Spotify" in res["sources"]
        rel = _disk_json(proj_dir)["release"]
        assert rel["links"]["spotify"] == "https://open.spotify.com/track/sp999"
        assert rel["isrc"] == "USXYZ2600042" and rel["upc"] == "888888888881" and rel["label"] == "Vault Imprint"

        assert backend.dispatch_rpc("catalog_credentials_clear", {"provider": "odesli"}) == {
            "ok": True, "provider": "odesli", "spotify_configured": True, "odesli_configured": False, "songstats_configured": False,
        }
        assert backend.dispatch_rpc("catalog_credentials_clear", {"provider": "all"}) == {
            "ok": True, "provider": "all", "spotify_configured": False, "odesli_configured": False, "songstats_configured": False,
        }
    finally:
        backend.shutdown()
        storage.close()


def test_batch_release_lookup_three_buckets_and_smart_link_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage, backend = _make_env(
        tmp_path, monkeypatch,
        sc_url="https://soundcloud.com/produceralpha",
        bc_urls=["https://produceralpha.bandcamp.com/music"],
    )
    lib = tmp_path / "BatchLib"
    try:
        orig_id, orig_dir = _seed_project(storage, lib, "Solar Flare", {"status": "signed/released", "project_type": "original"})
        remix_id, remix_dir = _seed_project(
            storage, lib, "Ocean Drift",
            {"title": "Ocean Drift (Producer Alpha Remix)", "artist": "Guest Vocalist", "remixer": "Producer Alpha", "project_type": "remix"},
        )
        bootleg_id, bootleg_dir = _seed_project(
            storage, lib, "Night Drive",
            {"title": "Night Drive (Producer Alpha Bootleg)", "artist": "Legacy Act", "remixer": "Producer Alpha", "project_type": "bootleg"},
        )
        wip_id, wip_dir = _seed_project(storage, lib, "Secret Demo", {"status": "wip", "project_type": "original"})

        sc_payload = json.dumps([{"hydratable": "playlist", "data": {"tracks": [{
            "title": "Night Drive (Producer Alpha Bootleg)",
            "permalink_url": "https://soundcloud.com/produceralpha/night-drive-bootleg?si=junk",
            "purchase_url": "https://hypeddit.com/nightdriveboot",
            "release_date": "2026-08-01T00:00:00Z",
            "user": {"username": "Producer Alpha"}, "publisher_metadata": {"artist": "Producer Alpha"},
        }]}}])
        bc_json = json.dumps({
            "artist": "Producer Alpha",
            "current": {"title": "Solar Flare", "release_date": "01 May 2026 00:00:00 GMT"},
            "trackinfo": [{"title": "Solar Flare", "title_link": "/track/solar-flare"}],
        })

        def _mock_curl(url: str, timeout: float = 8.0) -> str:
            if "soundcloud.com/produceralpha" in url:
                return f"<script>window.__sc_hydration = {sc_payload};</script>"
            if url.endswith("produceralpha.bandcamp.com/music"):
                return '<a href="/track/solar-flare">Solar Flare</a>'
            if url.endswith("produceralpha.bandcamp.com/track/solar-flare"):
                return f"<script>var TralbumData = {bc_json};</script>"
            if url == "https://song.link/i/101":
                return '<a href="https://open.spotify.com/track/sp101">Spotify</a> DEEZER_SONG::901'
            if url == "https://song.link/i/102":
                return '<a href="https://open.spotify.com/track/sp102">Spotify</a> DEEZER_SONG::902'
            return ""

        def _mock_urlopen(req: Any, timeout: float = 8.0, context: Any = None) -> _FakeHttpResponse:
            u = getattr(req, "full_url", str(req))
            q = url_parse.parse_qs(url_parse.urlsplit(u).query)
            if "itunes.apple.com/search" in u:
                term = (q.get("term") or [""])[0].lower()
                if "solar" in term:
                    return _FakeHttpResponse({"results": [{
                        "trackName": "Solar Flare", "artistName": "Producer Alpha",
                        "trackViewUrl": "https://music.apple.com/us/album/solar-flare/201?i=101",
                        "collectionName": "Solar EP", "releaseDate": "2026-05-01T07:00:00Z", "trackId": 101, "collectionId": 201,
                    }]})
                if "ocean" in term:
                    return _FakeHttpResponse({"results": [{
                        "trackName": "Ocean Drift (Producer Alpha Remix)", "artistName": "Guest Vocalist",
                        "trackViewUrl": "https://music.apple.com/us/album/ocean-drift/202?i=102",
                        "collectionName": "Ocean Remixes", "releaseDate": "2026-06-10T07:00:00Z", "trackId": 102, "collectionId": 202,
                    }]})
                return _FakeHttpResponse({"results": []})
            if "itunes.apple.com/lookup" in u:
                cid = (q.get("id") or [""])[0]
                return _FakeHttpResponse({"results": [{"copyright": "2026 Solar Records" if cid == "201" else "2026 Ocean Waves"}]})
            dz_map = {
                "track/901": {"id": 901, "isrc": "USAAA2600101", "release_date": "2026-05-01", "album": {"id": 801}},
                "album/801": {"id": 801, "upc": "100000000101", "label": "Solar Records"},
                "track/902": {"id": 902, "isrc": "USAAA2600102", "release_date": "2026-06-10", "album": {"id": 802}},
                "album/802": {"id": 802, "upc": "100000000102", "label": "Ocean Waves"},
            }
            for suffix, payload in dz_map.items():
                if u.endswith(f"api.deezer.com/{suffix}"):
                    return _FakeHttpResponse(payload)
            return _FakeHttpResponse({"data": []})

        monkeypatch.setattr(store_connectors, "curl_fetch_text", _mock_curl)
        monkeypatch.setattr(store_connectors.url_req, "urlopen", _mock_urlopen)

        before_disks = {d: _disk_json(d) for d in (orig_dir, remix_dir, bootleg_dir, wip_dir)}
        dry = backend.dispatch_rpc("batch_release_lookup", {"dry_run": True})
        assert dry["ok"] is True and dry["dry_run"] is True and dry["total_scanned"] == 3
        assert dry["credentials"] == {"spotify_configured": False, "odesli_configured": False, "songstats_configured": False}
        assert dry["bucket_counts"] == {"original": 1, "remix": 1, "bootleg": 1}
        assert [r["project_id"] for r in dry["buckets"]["original"]] == [orig_id]
        assert [r["project_id"] for r in dry["buckets"]["remix"]] == [remix_id]
        assert [r["project_id"] for r in dry["buckets"]["bootleg"]] == [bootleg_id]
        assert all(wip_id != r["project_id"] for r in dry["results"])
        for d, snap in before_disks.items():
            assert _disk_json(d) == snap
        for item in dry["results"]:
            assert "smart_link" not in item["new_links"] and item["suggested_smart_link"]
            assert "missing_smart_link" in item and "existing_label" in item

        boot_lu = backend.dispatch_rpc("online_lookup", {"project_id": bootleg_id, "apply_result": False})
        assert boot_lu.get("release_date_skipped_reason") is None or "Bootleg" in boot_lu["release_date_skipped_reason"]
        from studio_vault.core.release_and_mixes import should_allow_lookup_release_date
        assert should_allow_lookup_release_date("signed/released", "bootleg") == (False, "Bootleg/Edit catalog date ignored")

        applied = backend.dispatch_rpc(
            "batch_release_lookup",
            {"dry_run": False, "project_ids": [orig_id, remix_id], "download_artwork": False, "fill_smart_link": False},
        )
        assert applied["updated_count"] == 2
        orig_rel, remix_rel = _disk_json(orig_dir)["release"], _disk_json(remix_dir)["release"]
        assert orig_rel["links"]["spotify"] == "https://open.spotify.com/track/sp101"
        assert orig_rel["links"]["bandcamp"] == "https://produceralpha.bandcamp.com/track/solar-flare"
        assert orig_rel["links"]["smart_link"] is None
        assert orig_rel["isrc"] == "USAAA2600101" and orig_rel["upc"] == "100000000101"
        assert remix_rel["links"]["spotify"] == "https://open.spotify.com/track/sp102"
        assert remix_rel["links"]["smart_link"] is None
        assert _disk_json(bootleg_dir) == before_disks[bootleg_dir]
        assert _disk_json(wip_dir) == before_disks[wip_dir]

        open_cmds: list[list[str]] = []
        monkeypatch.setattr(
            "studio_vault.platform.subprocess.run",
            lambda cmd, **_kw: open_cmds.append(list(cmd)) or subprocess.CompletedProcess(cmd, 0, "", ""),
        )
        from studio_vault.platform import open_external_url
        assert open_external_url("javascript:alert(1)") is False and open_cmds == []
        assert open_external_url("https://open.spotify.com/track/sp101") is True
        assert open_cmds == [["/usr/bin/open", "https://open.spotify.com/track/sp101"]]
    finally:
        backend.shutdown()
        storage.close()
