"""Integration tests for loopback AppServer (HTTP 206, auth, security) and AppBackend RPC flow."""

from __future__ import annotations

import http.client
import json
import math
import struct
import subprocess
import sys
import wave
from pathlib import Path
from typing import Any, Iterator

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from studio_vault.backend import AppBackend  # noqa: E402
from studio_vault.config.paths import write_json_atomic  # noqa: E402
from studio_vault.server import AppServer  # noqa: E402
from studio_vault.storage import StudioStorage  # noqa: E402
from studio_vault.storage.json_sync import ProjectJsonSync  # noqa: E402

pytestmark = pytest.mark.server


def _write_test_wav(dest: Path, sample_rate: int = 44100, frames: int = 8820) -> bytes:
    """Create a real 16-bit mono PCM WAV file with an 880 Hz sine wave (~0.85 peak)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    samples = b"".join(
        struct.pack("<h", int(28000 * math.sin(2.0 * math.pi * 880.0 * (i / sample_rate))))
        for i in range(frames)
    )
    with wave.open(str(dest), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(samples)
    return dest.read_bytes()


def _seed_git_song_project(
    tmp_dir: Path, storage: StudioStorage, backend: AppBackend
) -> tuple[str, str, Path, bytes]:
    """Create a real Git-backed Ableton song folder + 16-bit WAV bounce in tmp_dir."""
    backend._settings.ableton_skill_dir = str(tmp_dir / "isolated-skill")
    backend._settings.watcher_enabled = False
    backend._settings.spotlight_discovery_enabled = False

    song_folder = tmp_dir / "Midnight Horizons"
    proj_dir = song_folder / "Midnight Horizons Project"
    proj_dir.mkdir(parents=True, exist_ok=True)
    (proj_dir / "Midnight Horizons.als").write_bytes(b"mock-als-placeholder")

    meta_path = proj_dir / "project.json"
    write_json_atomic(meta_path, {
        "title": "Midnight Horizons", "artist": "Aurora Pulse", "project_type": "original",
        "status": "wip", "bpm": "126", "scale": "A Minor", "als_file": "Midnight Horizons.als",
        "versions": {"Midnight Horizons.als": {"mix_type": "Original Mix", "bpm": "126"}},
        "release": {"label": None, "album": None, "links": {}},
        "mastering": {"type": "unmastered", "files": []}, "artwork": {"file": None}, "history": [],
    })
    wav_bytes = _write_test_wav(proj_dir / "Demos" / "Midnight Horizons_v1.wav")

    for cmd in (
        ["git", "init", "-b", "main"], ["git", "config", "user.name", "Studio Vault"],
        ["git", "config", "user.email", "vault@local"], ["git", "add", "."],
        ["git", "commit", "-m", "Initial studio commit"],
    ):
        subprocess.run(cmd, cwd=str(song_folder), check=True, capture_output=True)

    project_id = ProjectJsonSync.ingest_project_json(
        storage, str(song_folder), str(proj_dir), str(song_folder), force=True
    )
    bounces = backend.bounce_indexer.index_project_bounces(project_id)
    assert len(bounces) == 1
    return project_id, bounces[0].bounce_id, meta_path, wav_bytes


@pytest.fixture(scope="module")
def live_vault(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    base_dir = tmp_path_factory.mktemp("vault_server")
    storage = StudioStorage(":memory:")
    backend = AppBackend(storage, auto_start_background=False)
    project_id, bounce_id, meta_path, wav_bytes = _seed_git_song_project(base_dir, storage, backend)
    server = AppServer(backend, port=0)
    server.start_background()
    try:
        yield {
            "server": server, "project_id": project_id, "bounce_id": bounce_id,
            "meta_path": meta_path, "wav_bytes": wav_bytes,
        }
    finally:
        server.shutdown_server()
        backend.shutdown()
        storage.close()


def _post_rpc(
    conn: http.client.HTTPConnection, port: int, token: str | None,
    method: str, params: dict[str, Any] | None = None, host_override: str | None = None,
) -> tuple[int, dict[str, Any]]:
    body = json.dumps(params if params is not None else {}).encode("utf-8")
    headers = {
        "Host": host_override or f"127.0.0.1:{port}",
        "Content-Type": "application/json", "Content-Length": str(len(body)),
    }
    if token is not None:
        headers["X-Vault-Token"] = token
    conn.request("POST", f"/api/{method}", body=body, headers=headers)
    resp = conn.getresponse()
    return resp.status, json.loads(resp.read().decode("utf-8"))


def _get_raw(
    conn: http.client.HTTPConnection, port: int, path: str, extra_headers: dict[str, str] | None = None
) -> tuple[int, dict[str, str], bytes]:
    headers = {"Host": f"127.0.0.1:{port}", **(extra_headers or {})}
    conn.request("GET", path, headers=headers)
    resp = conn.getresponse()
    hdrs = {k.lower(): v for k, v in resp.getheaders()}
    return resp.status, hdrs, resp.read()


def test_dns_rebinding_host_header_rejected(live_vault: dict[str, Any]) -> None:
    server: AppServer = live_vault["server"]
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    try:
        st, _hdrs, body = _get_raw(conn, server.port, "/", {"Host": "rebind.attacker.invalid"})
        assert st == 403 and b"Forbidden host" in body
    finally:
        conn.close()

    conn_post = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    try:
        st, data = _post_rpc(
            conn_post, server.port, server.token, "bootstrap_state", host_override="evil.example.com:80"
        )
        assert st == 403 and data["ok"] is False and "host" in data["error"].lower()
    finally:
        conn_post.close()


def test_token_rejection_drains_post_body_preserving_http11_keepalive(live_vault: dict[str, Any]) -> None:
    server: AppServer = live_vault["server"]
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    try:
        pad = {"padding": "x" * 4096}
        st1, err1 = _post_rpc(conn, server.port, None, "bootstrap_state", pad)
        assert st1 == 403 and err1["ok"] is False and conn.sock is not None
        sock_fd = conn.sock.fileno()

        st2, err2 = _post_rpc(conn, server.port, "wrong-vault-token", "bootstrap_state", pad)
        assert st2 == 403 and err2["ok"] is False
        assert conn.sock is not None and conn.sock.fileno() == sock_fd

        st3, ok_res = _post_rpc(conn, server.port, server.token, "bootstrap_state", {})
        assert st3 == 200 and ok_res["ok"] is True
        assert ok_res["result"]["app_name"] == "Studio Vault"
        assert conn.sock is not None and conn.sock.fileno() == sock_fd
    finally:
        conn.close()


def test_index_token_meta_static_es_modules_and_traversal_block(live_vault: dict[str, Any]) -> None:
    server: AppServer = live_vault["server"]
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    try:
        st, hdrs, body = _get_raw(conn, server.port, "/")
        html = body.decode("utf-8")
        assert st == 200 and f'<meta name="vault-token" content="{server.token}">' in html
        assert hdrs.get("x-content-type-options") == "nosniff"
        assert hdrs.get("referrer-policy") == "no-referrer"

        st_bad, _, _ = _get_raw(conn, server.port, "/?t=forged")
        assert st_bad == 403

        st_js, js_hdrs, js_body = _get_raw(conn, server.port, "/static/js/app.js")
        assert st_js == 200 and js_hdrs.get("content-type") == "text/javascript; charset=utf-8"
        assert b"bootstrap_state" in js_body

        for attempt in ("/static/../../pytest.ini", "/..%2f..%2fpytest.ini"):
            st_trav, _, _ = _get_raw(conn, server.port, attempt)
            assert st_trav == 403
    finally:
        conn.close()


def test_audio_streaming_full_200_partial_206_and_416_ranges(live_vault: dict[str, Any]) -> None:
    server: AppServer = live_vault["server"]
    bounce_id, wav_bytes = live_vault["bounce_id"], live_vault["wav_bytes"]
    total = len(wav_bytes)
    auth_path = f"/audio/{bounce_id}?t={server.token}"
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    try:
        st_unauth, _, _ = _get_raw(conn, server.port, f"/audio/{bounce_id}")
        assert st_unauth == 403

        st_full, hdr_full, body_full = _get_raw(conn, server.port, auth_path)
        assert st_full == 200 and body_full == wav_bytes
        assert hdr_full.get("accept-ranges") == "bytes"
        assert hdr_full.get("content-type") == "audio/wav"

        st_slice, hdr_slice, body_slice = _get_raw(conn, server.port, auth_path, {"Range": "bytes=0-63"})
        assert st_slice == 206 and body_slice == wav_bytes[:64]
        assert hdr_slice.get("accept-ranges") == "bytes"
        assert hdr_slice.get("content-range") == f"bytes 0-63/{total}"
        assert int(hdr_slice.get("content-length", "0")) == 64

        st_suf, hdr_suf, body_suf = _get_raw(conn, server.port, auth_path, {"Range": "bytes=-32"})
        assert st_suf == 206 and body_suf == wav_bytes[-32:]
        assert hdr_suf.get("content-range") == f"bytes {total - 32}-{total - 1}/{total}"

        st_416, hdr_416, _ = _get_raw(
            conn, server.port, auth_path, {"Range": f"bytes={total + 50}-{total + 99}"}
        )
        assert st_416 == 416 and hdr_416.get("content-range") == f"bytes */{total}"
    finally:
        conn.close()


def test_end_to_end_http_rpc_flow_and_non_quitting_close_session(live_vault: dict[str, Any]) -> None:
    server: AppServer = live_vault["server"]
    project_id, bounce_id, meta_path = (
        live_vault["project_id"],
        live_vault["bounce_id"],
        live_vault["meta_path"],
    )
    conn = http.client.HTTPConnection("127.0.0.1", server.port, timeout=5)
    try:
        st, boot = _post_rpc(conn, server.port, server.token, "bootstrap_state")
        assert st == 200 and len(boot["result"]["projects"]) == 1

        st, card_res = _post_rpc(
            conn, server.port, server.token, "update_project_status",
            {"project_id": project_id, "status": "feedback required"},
        )
        assert st == 200 and card_res["result"]["status"] == "feedback required"

        st, meta_res = _post_rpc(
            conn, server.port, server.token, "update_project_metadata",
            {
                "project_id": project_id,
                "fields": {
                    "collaborators": ["Synth Partner", "Mix Engineer"],
                    "scale": "F Minor",
                    "release": {"album": "Vault Sessions Vol. 1", "label": "prds-direct"},
                },
            },
        )
        assert st == 200 and meta_res["result"]["camelot"] == "4A"
        assert meta_res["result"]["collaborators"] == ["Synth Partner", "Mix Engineer"]
        assert meta_res["result"]["release"]["album"] == "Vault Sessions Vol. 1"
        assert meta_res["result"]["release"]["label"] == "Self-Released"

        st, note_res = _post_rpc(
            conn, server.port, server.token, "note_save",
            {"project_id": project_id, "content": "Check club sub translation", "category": "session", "pinned": True},
        )
        assert st == 200 and note_res["result"]["pinned"] is True

        st, marker_res = _post_rpc(
            conn, server.port, server.token, "marker_save",
            {
                "project_id": project_id,
                "bounce_file": "Midnight Horizons_v1.wav",
                "bounce_id": bounce_id,
                "timestamp_sec": 75.0,
                "content": "Tighten kick-sub phase alignment",
                "category": "mix",
            },
        )
        assert st == 200 and marker_res["result"]["timestamp_fmt"] == "01:15"
        marker_id = marker_res["result"]["marker_id"]

        st, tog_on = _post_rpc(
            conn, server.port, server.token, "marker_toggle_resolved",
            {"project_id": project_id, "marker_id": marker_id},
        )
        assert st == 200 and tog_on["result"]["resolved"] is True
        st, tog_off = _post_rpc(
            conn, server.port, server.token, "marker_toggle_resolved",
            {"project_id": project_id, "marker_id": marker_id},
        )
        assert st == 200 and tog_off["result"]["resolved"] is False

        st, clip_res = _post_rpc(
            conn, server.port, server.token, "format_feedback_clipboard",
            {"project_id": project_id, "only_open": True},
        )
        assert st == 200
        assert "# Aurora Pulse - Midnight Horizons" in clip_res["result"]
        assert "F Minor (4A)" in clip_res["result"]
        assert "@ 01:15 [mix] Tighten kick-sub phase alignment" in clip_res["result"]

        on_disk = json.loads(meta_path.read_text(encoding="utf-8"))
        assert on_disk["status"] == "feedback required"
        assert len(on_disk["notes"]) == 1 and len(on_disk["feedback_markers"]) == 1

        st, peaks_res = _post_rpc(
            conn, server.port, server.token, "peaks_get", {"bounce_id": bounce_id, "bins": 800}
        )
        assert st == 200 and peaks_res["result"]["hit"] is True and peaks_res["result"]["pcm"] is True
        assert len(peaks_res["result"]["peaks"]) == 800 and max(peaks_res["result"]["peaks"]) > 180

        st, close_res = _post_rpc(conn, server.port, server.token, "close_session")
        assert st == 200 and close_res["result"]["ok"] is True
        assert len(close_res["result"]["flushed_commits"]) == 1
        assert close_res["result"]["active_project_id"] is None

        st_after, boot_after = _post_rpc(conn, server.port, server.token, "bootstrap_state")
        assert st_after == 200 and boot_after["result"]["projects"][0]["dirty_git"] is False
    finally:
        conn.close()
