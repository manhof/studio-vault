"""Tests for v1.0.0 Local Read-Only /v1 REST API, PRAGMA query_only isolation, Keychain auth, and --api-only."""

from __future__ import annotations

import gzip
import hashlib
import http.client
import json
import os
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from studio_vault.backend import AppBackend  # noqa: E402
from studio_vault.config.paths import write_json_atomic  # noqa: E402
from studio_vault.core.readonly_api import ReadOnlyVaultService, open_readonly_storage  # noqa: E402
from studio_vault.local_api_runtime import local_api_manifest_path, run_headless_readonly_api  # noqa: E402
from studio_vault.storage import StudioStorage  # noqa: E402
from studio_vault.storage.json_sync import ProjectJsonSync  # noqa: E402
from tests.test_server_and_api import _write_test_wav  # noqa: E402

_1X1_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00"
    b"\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc```\x00\x00\x00\x04\x00\x01\xf6\x178U\x00\x00\x00\x00IEND\xaeB`\x82"
)


def _seed_disk_library(tmp_dir: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setenv("STUDIO_VAULT_KEYCHAIN_FAKE_FILE", str(tmp_dir / "fake_keychain.json"))
    db_path = tmp_dir / "studio_vault.db"
    storage = StudioStorage(db_path)
    backend = AppBackend(storage, auto_start_background=False)
    backend._settings.ableton_skill_dir = str(tmp_dir / "isolated-skill")
    backend._settings.watcher_enabled = False
    backend._settings.spotlight_discovery_enabled = False
    backend._settings.local_api_enabled = True
    backend._settings.local_api_port = 0
    backend._settings.local_api_require_token = False
    backend._settings = storage.save_settings(backend._settings)

    song_folder = tmp_dir / "Solar Drift"
    proj_dir = song_folder / "Solar Drift Project"
    art_dir = song_folder / "Artwork"
    proj_dir.mkdir(parents=True, exist_ok=True)
    art_dir.mkdir(parents=True, exist_ok=True)
    (art_dir / "cover.png").write_bytes(_1X1_PNG)
    (proj_dir / "Solar Drift.als").write_bytes(gzip.compress(b'<?xml version="1.0" encoding="UTF-8"?><Ableton><LiveSet><Tracks /></LiveSet></Ableton>'))

    write_json_atomic(proj_dir / "project.json", {
        "title": "Solar Drift", "artist": "Aurora Pulse", "additional_collaborators": ["Synth Partner"],
        "project_type": "original", "status": "signed/released", "bpm": "125", "scale": "D Minor",
        "genre": "Progressive House", "als_file": "Solar Drift.als",
        "versions": {"Solar Drift.als": {"mix_type": "Main / Original Mix", "bpm": "125"}},
        "release": {
            "label": "Test Records", "album": "Horizon EP", "release_date": "2026-10-01",
            "isrc": "USAAA2600001", "catalog_number": "TR001",
            "links": {"spotify": "https://open.spotify.com/track/123", "soundcloud": "https://soundcloud.com/a/b"},
            "soundcloud_links": ["https://soundcloud.com/a/b", "https://soundcloud.com/label/b"],
        },
        "mastering": {"type": "commercial-master", "files": []}, "artwork": {"file": "Artwork/cover.png"}, "history": [],
    })
    _write_test_wav(song_folder / "Masters" / "Solar Drift.wav")

    for cmd in (
        ["git", "init", "-b", "main"], ["git", "config", "user.name", "Studio Vault"],
        ["git", "config", "user.email", "noreply@studiovault.local"], ["git", "add", "."],
        ["git", "commit", "-m", "Initial studio commit"],
    ):
        subprocess.run(cmd, cwd=str(song_folder), check=True, capture_output=True)

    pid = ProjectJsonSync.ingest_project_json(storage, str(song_folder), str(proj_dir), str(song_folder), force=True)
    bounces = backend.bounce_indexer.index_project_bounces(pid)
    note = storage.upsert_note(pid, "Check vocal air", category="session", pinned=True)
    marker = storage.upsert_marker(pid, bounces[0].bounce_file_key, 42.0, "Sub tail tight", category="mix", bounce_id=bounces[0].bounce_id)
    storage.update_project_health(pid, "healthy", {
        "status": "healthy", "schema_version": 2,
        "samples": {"total": 2, "missing": 0, "external": 0, "missing_list": [], "external_list": []},
        "plugins": {"total": 1, "missing": 0, "missing_list": [], "installed_list": [{"name": "Limiter", "format": "VST3"}]},
    })
    # Deliberately erase primary_artist in settings to prove read-only inference never writes SQLite
    raw_cfg = storage.kv_get("settings")
    raw_cfg["primary_artist"] = ""
    storage.kv_set("settings", raw_cfg)
    backend.local_api.sync()
    return {
        "tmp_dir": tmp_dir, "db_path": db_path, "storage": storage, "backend": backend,
        "project_id": pid, "bounce_id": bounces[0].bounce_id, "note_id": note.note_id, "marker_id": marker.marker_id,
    }


def _http_req(
    port: int, method: str, path: str, headers: dict[str, str] | None = None, body: bytes | None = None
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        hdrs = {"Host": f"127.0.0.1:{port}", **(headers or {})}
        if body is not None:
            hdrs.setdefault("Content-Type", "application/json")
            hdrs["Content-Length"] = str(len(body))
        conn.request(method, path, body=body, headers=hdrs)
        resp = conn.getresponse()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
    finally:
        conn.close()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_readonly_sqlite_isolation_and_write_rejection(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _seed_disk_library(tmp_path, monkeypatch)
    db_path: Path = env["db_path"]
    backend: AppBackend = env["backend"]
    backend.shutdown()
    env["storage"].close()

    ro = StudioStorage(db_path, read_only=True)
    try:
        assert ro.read_only is True
        with pytest.raises(sqlite3.OperationalError):
            with ro.transaction():
                pass
        with pytest.raises(sqlite3.OperationalError):
            ro.kv_set("forbidden", {"x": 1})
        with pytest.raises(sqlite3.OperationalError):
            ro._conn.execute("DELETE FROM projects;")
        # Calling list_project_cards with empty primary_artist must infer in-memory without writing SQLite
        cards = ro.list_project_cards()
        assert len(cards) == 1 and cards[0].title == "Solar Drift"
        svc = ReadOnlyVaultService(ro)
        peaks = svc.get_bounce_peaks(env["bounce_id"], {"bins": ["400"]})
        assert peaks["hit"] is True and peaks["bins"] == 400
    finally:
        ro.close()

    mem_store = StudioStorage(":memory:")
    mem_store.upsert_project_record({"project_dir": str(tmp_path / "MemProj"), "song_folder": str(tmp_path / "MemProj"), "title": "Mem Track", "artist": "Aurora Pulse"}, [])
    ro_proxy, owns = open_readonly_storage(mem_store)
    assert owns is False and ro_proxy.read_only is True
    assert ro_proxy.kv_get("settings") is None
    _ = ro_proxy.get_settings()
    assert ro_proxy.kv_get("settings") is None
    mem_cards = ro_proxy.list_project_cards()
    assert len(mem_cards) == 1 and mem_cards[0].title == "Mem Track"
    assert ro_proxy.kv_get("settings") is None
    ro_proxy.close()
    assert mem_store._closed is False
    with pytest.raises(sqlite3.OperationalError):
        ro_proxy.put_peaks("k", b"123")
    mem_store.close()
    assert run_headless_readonly_api(tmp_path / "nonexistent_vault.db", port_override=0) == 1


def test_v1_endpoints_method_lock_security_and_zero_db_mutation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _seed_disk_library(tmp_path, monkeypatch)
    backend: AppBackend = env["backend"]
    storage: StudioStorage = env["storage"]
    db_path: Path = env["db_path"]
    pid, bid = env["project_id"], env["bounce_id"]
    port = int(backend.local_api.status()["port"])
    try:
        # Flush WAL to checkpoint cleanly before hashing DB file + WAL before/after read-only traffic
        storage._conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        before_sha = hashlib.sha256(db_path.read_bytes()).hexdigest()

        for path in (
            "/", "/v1", "/v1/health", "/v1/stats", "/v1/taxonomy",
            "/v1/projects?status=signed/released&collaborator=Synth+Partner&bpm_min=120&bpm_max=130&sort=bpm&order=asc",
            f"/v1/projects/{pid}", f"/v1/projects/{pid}/bounces?format=WAV",
            f"/v1/projects/{pid}/versions", f"/v1/projects/{pid}/notes?pinned_only=1",
            f"/v1/projects/{pid}/markers?unresolved_only=1", f"/v1/projects/{pid}/commits?limit=10",
            f"/v1/projects/{pid}/diff", f"/v1/projects/{pid}/health", f"/v1/projects/{pid}/health?live=1",
            "/v1/projects?collab_mode=solo",
            f"/v1/bounces?project_id={pid}", f"/v1/bounces/{bid}/peaks?bins=256",
            "/v1/feedback?unresolved_only=1", f"/v1/releases?isrc=USAAA2600001",
        ):
            st, hdrs, raw = _http_req(port, "GET", path)
            assert st == 200, f"GET {path} -> {st}: {raw!r}"
            assert "access-control-allow-origin" not in hdrs
            assert hdrs.get("x-content-type-options") == "nosniff"
            txt = raw.decode("utf-8")
            assert ("/" + "Users/") not in txt
            payload = json.loads(txt)
            assert payload["ok"] is True and payload["version"] == "1.0.0" and payload["api_version"] == "v1" and payload["read_only"] is True
            if path.endswith("collab_mode=solo"):
                assert payload["data"]["total"] == 0

        # Error mapping: 400 on invalid numeric params, 404 on unknown resource IDs
        assert _http_req(port, "GET", "/v1/projects?bpm_min=notanumber")[0] == 400
        assert _http_req(port, "GET", "/v1/projects/unknown-id")[0] == 404
        assert _http_req(port, "GET", "/v1/bounces/unknown-bounce/peaks")[0] == 404

        # OpenAPI 3.1.0 schema at root
        st_oa, _, raw_oa = _http_req(port, "GET", "/v1/openapi.json")
        oa = json.loads(raw_oa.decode("utf-8"))
        assert st_oa == 200 and oa["openapi"] == "3.1.0" and oa["info"]["version"] == "1.0.0"
        assert "/projects/{project_id}" in oa["paths"]

        # HEAD + Artwork binary, and ensure raw audio streaming is absent (404)
        st_head, h_hdr, h_body = _http_req(port, "HEAD", "/v1/health")
        assert st_head == 200 and h_body == b"" and int(h_hdr["content-length"]) > 10
        st_art, art_hdr, art_bytes = _http_req(port, "GET", f"/v1/projects/{pid}/artwork")
        assert st_art == 200 and art_hdr["content-type"] == "image/png" and art_bytes == _1X1_PNG
        assert _http_req(port, "GET", f"/audio/{bid}")[0] == 404

        # Method locks: POST, PUT, PATCH, DELETE, OPTIONS -> 405
        for meth in ("POST", "PUT", "PATCH", "DELETE", "OPTIONS"):
            st_m, hdr_m, raw_m = _http_req(port, meth, "/v1/projects", body=b'{"title":"Hacked"}' if meth in ("POST", "PUT", "PATCH") else None)
            assert st_m == 405 and hdr_m.get("allow") == "GET, HEAD"
            assert json.loads(raw_m.decode("utf-8"))["read_only"] is True

        # DNS rebinding + cross-origin browser probes -> 403
        assert _http_req(port, "GET", "/v1/health", {"Host": "evil.attacker.invalid"})[0] == 403
        st_orig, orig_hdr, _ = _http_req(port, "GET", "/v1/projects", {"Origin": "https://evil.example"})
        assert st_orig == 403 and "access-control-allow-origin" not in orig_hdr
        assert _http_req(port, "GET", "/v1/projects", {"Sec-Fetch-Site": "cross-site"})[0] == 403

        # Discovery manifest exists with zero secrets and zero explicit home paths
        manifest = json.loads(local_api_manifest_path().read_text(encoding="utf-8"))
        assert manifest["running"] is True and manifest["port"] == port and "token" not in json.dumps(manifest).lower()
        assert ("/" + "Users/") not in json.dumps(manifest)

        # Verify zero mutations occurred to DB or WAL
        wal_path = Path(f"{db_path}-wal")
        assert not wal_path.exists() or wal_path.stat().st_size == 0
        assert hashlib.sha256(db_path.read_bytes()).hexdigest() == before_sha

        # Optional Keychain Bearer token hot-reload
        rot = backend.dispatch_rpc("local_api_token_rotate")
        tok = rot["token"]
        assert tok and backend.dispatch_rpc("local_api_status")["token_configured"] is True
        backend.dispatch_rpc("settings_update", {"patch": {"local_api_require_token": True}})
        assert port == int(backend.dispatch_rpc("local_api_status")["port"])

        st_401, hdr_401, _ = _http_req(port, "GET", "/v1/projects")
        assert st_401 == 401 and "Bearer" in hdr_401.get("www-authenticate", "")
        assert _http_req(port, "GET", f"/v1/projects?token={tok}")[0] == 401
        assert _http_req(port, "GET", "/v1/projects", {"Authorization": f"Bearer {tok}"})[0] == 200
        assert _http_req(port, "GET", "/v1/projects", {"X-Studio-Vault-Key": tok})[0] == 200
        assert "token" not in {k: v for k, v in backend.dispatch_rpc("local_api_status").items() if isinstance(v, str) and v == tok}

        cleared = backend.dispatch_rpc("local_api_token_clear")
        assert cleared["token_configured"] is False and cleared["require_token"] is False
        assert _http_req(port, "GET", "/v1/projects")[0] == 200
    finally:
        backend.shutdown()
        storage.close()


def test_headless_api_only_cli_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    env = _seed_disk_library(tmp_path, monkeypatch)
    env["backend"].shutdown()
    env["storage"].close()

    cli_port = _free_port()
    sub_env = {**os.environ, "STUDIO_VAULT_CONFIG_DIR": str(tmp_path), "PYTHONPATH": str(REPO_ROOT)}
    proc = subprocess.Popen(
        [sys.executable, str(REPO_ROOT / "main.py"), "--api-only", "--port", str(cli_port)],
        env=sub_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        ready = False
        for _ in range(50):
            try:
                st, _, body = _http_req(cli_port, "GET", "/v1/health")
                if st == 200:
                    payload = json.loads(body.decode("utf-8"))
                    assert payload["data"]["mode"] == "api_only"
                    assert payload["data"]["project_count"] == 1
                    ready = True
                    break
            except OSError:
                time.sleep(0.1)
        assert ready, f"--api-only failed to listen on {cli_port}: {proc.stderr.read() if proc.poll() is not None else ''}"
        assert _http_req(cli_port, "POST", "/v1/projects")[0] == 405
    finally:
        proc.terminate()
        rc = proc.wait(timeout=5)
        assert rc in (0, -15)
