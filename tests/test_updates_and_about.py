"""Tests for MIT packaging hygiene, About & Local Access RPC, and opt-in GitHub updater."""

from __future__ import annotations

import hashlib
import io
import json
import plistlib
import subprocess
import urllib.error
from pathlib import Path
from typing import Any

import pytest

from studio_vault import APP_NAME, BUNDLE_ID, __version__
from studio_vault.backend import AppBackend
from studio_vault.config.settings import AppSettings, load_static_defaults
from studio_vault.core import updater as updater_mod
from studio_vault.core import updates as updates_mod
from studio_vault.storage import StudioStorage

REPO_ROOT = Path(__file__).resolve().parent.parent


def _make_fake_app_zip(tmp_path: Path, bundle_id: str = BUNDLE_ID, version: str = "1.2.0") -> tuple[Path, str]:
    build_dir = tmp_path / "build_bundle"
    app_dir = build_dir / f"{APP_NAME}.app"
    contents = app_dir / "Contents"
    macos_dir = contents / "MacOS"
    macos_dir.mkdir(parents=True, exist_ok=True)
    with open(contents / "Info.plist", "wb") as handle:
        plistlib.dump(
            {
                "CFBundleIdentifier": bundle_id,
                "CFBundleShortVersionString": version,
                "CFBundleName": APP_NAME,
            },
            handle,
        )
    (macos_dir / APP_NAME).write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    zip_path = tmp_path / f"Studio-Vault-{version}-macOS.zip"
    proc = subprocess.run(
        ["/usr/bin/ditto", "-c", "-k", "--keepParent", str(app_dir), str(zip_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    sha = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    return zip_path, sha


class _FakeHTTPResp(io.BytesIO):
    def __init__(self, payload: bytes, headers: dict[str, str] | None = None) -> None:
        super().__init__(payload)
        self.headers = headers or {"Content-Length": str(len(payload))}

    def __enter__(self) -> _FakeHTTPResp:
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()


def test_bundled_license_files_spec_readme_and_hygiene() -> None:
    license_file = REPO_ROOT / "LICENSE"
    third_party = REPO_ROOT / "THIRD_PARTY_LICENSES.txt"
    spec_file = REPO_ROOT / "packaging" / "studio_vault.spec"
    readme_file = REPO_ROOT / "README.md"
    mix_ui = REPO_ROOT / "studio_vault" / "web" / "js" / "mix_meta_ui.js"

    assert license_file.is_file()
    assert "MIT License" in license_file.read_text(encoding="utf-8")

    tp_text = third_party.read_text(encoding="utf-8")
    for pkg in ("pywebview", "bottle", "proxy-tools", "PyObjC", "typing-extensions"):
        assert pkg in tp_text
    assert "Ableton AG" in tp_text and "Apple Inc." in tp_text

    spec_text = spec_file.read_text(encoding="utf-8")
    assert "THIRD_PARTY_LICENSES.txt" in spec_text
    assert '"LICENSE"' in spec_text
    assert "NSHumanReadableCopyright" in spec_text

    readme_text = readme_file.read_text(encoding="utf-8")
    assert "Local-First & Zero Telemetry" in readme_text
    assert "Trademarks & Non-Affiliation" in readme_text
    assert "THIRD_PARTY_LICENSES.txt" in readme_text

    mix_ui_text = mix_ui.read_text(encoding="utf-8")
    assert "e.g. Summer Mix Vol. 12" in mix_ui_text
    assert "House of Ed" not in mix_ui_text


def test_check_for_updates_opt_in_default_and_persistence(tmp_path: Path) -> None:
    defs = load_static_defaults()
    assert defs.get("check_for_updates") is False

    storage = StudioStorage(tmp_path / "vault.db")
    backend = AppBackend(storage, auto_start_background=False)
    try:
        cfg = backend.dispatch_rpc("settings_get")
        assert cfg["check_for_updates"] is False
        updated = backend.dispatch_rpc("settings_update", {"patch": {"check_for_updates": True}})
        assert updated["check_for_updates"] is True
        reloaded = AppSettings.from_dict(storage.get_settings().to_dict())
        assert reloaded.check_for_updates is True
    finally:
        backend.shutdown()
        storage.close()


def test_api_about_info_returns_licenses_and_metadata(tmp_path: Path) -> None:
    storage = StudioStorage(tmp_path / "vault.db")
    backend = AppBackend(storage, auto_start_background=False)
    try:
        info = backend.dispatch_rpc("about_info")
        assert info["app_name"] == APP_NAME
        assert info["version"] == __version__
        assert info["bundle_id"] == BUNDLE_ID
        assert info["license_name"] == "MIT"
        assert "MIT License" in info["license_text"]
        assert "pywebview" in info["third_party_licenses_text"]
        assert info["issues_url"] == "https://github.com/manhof/studio-vault/issues"
        assert info["check_for_updates"] is False
        assert info["update_status"]["state"] == "idle"
    finally:
        backend.shutdown()
        storage.close()


def test_updates_semver_and_check_latest_release(monkeypatch: pytest.MonkeyPatch) -> None:
    assert updates_mod.parse_semver("v1.2.3") == (1, 2, 3)
    assert updates_mod.parse_semver("1.1.3") == (1, 1, 3)
    assert updates_mod.parse_semver("invalid") is None
    assert updates_mod.is_newer_version("1.2.0", "1.1.3") is True
    assert updates_mod.is_newer_version("1.1.3", "1.1.3") is False
    assert updates_mod.is_newer_version("1.0.9", "1.1.3") is False

    monkeypatch.setenv("STUDIO_VAULT_UPDATE_API", "https://example.test/releases/latest")
    assert updates_mod.resolve_update_api_url() == "https://example.test/releases/latest"

    payload = json.dumps({
        "tag_name": "v9.9.9",
        "html_url": "https://github.com/manhof/studio-vault/releases/tag/v9.9.9",
        "assets": [],
    }).encode("utf-8")
    monkeypatch.setattr(updates_mod.urllib.request, "urlopen", lambda *_a, **_kw: _FakeHTTPResp(payload))
    res = updates_mod.check_latest_release(current_version="1.1.3")
    assert res["ok"] is True
    assert res["newer"] is True
    assert res["latest"] == "9.9.9"
    assert res["status"] == "update_available"

    def _raise_404(*_a: Any, **_kw: Any) -> Any:
        raise urllib.error.HTTPError("https://example.test", 404, "Not Found", {}, None)  # type: ignore[arg-type]

    monkeypatch.setattr(updates_mod.urllib.request, "urlopen", _raise_404)
    res_404 = updates_mod.check_latest_release(current_version="1.1.3")
    assert res_404["ok"] is False
    assert res_404["status"] == "unavailable"
    assert res_404["newer"] is False

    def _raise_offline(*_a: Any, **_kw: Any) -> Any:
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(updates_mod.urllib.request, "urlopen", _raise_offline)
    res_off = updates_mod.check_latest_release(current_version="1.1.3")
    assert res_off["ok"] is False
    assert res_off["status"] == "offline"


def test_updater_sha256_ditto_and_bundle_id_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    zip_path, good_sha = _make_fake_app_zip(tmp_path, bundle_id=BUNDLE_ID, version="1.2.0")
    zip_bytes = zip_path.read_bytes()

    release = {
        "tag_name": "v1.2.0",
        "assets": [
            {
                "name": "Studio-Vault-1.2.0-macOS.zip",
                "browser_download_url": "https://github.com/manhof/studio-vault/releases/download/v1.2.0/Studio-Vault-1.2.0-macOS.zip",
                "digest": f"sha256:{good_sha}",
            }
        ],
    }
    monkeypatch.setattr(updater_mod.urllib.request, "urlopen", lambda *_a, **_kw: _FakeHTTPResp(zip_bytes))
    staged = updater_mod.download_and_stage_update(release, stage_root=tmp_path / "stage")
    assert staged["ok"] is True
    assert staged["sha256"] == good_sha
    assert Path(staged["staged_app"]).is_dir()
    assert updater_mod.verify_bundle_id(Path(staged["staged_app"]), BUNDLE_ID) is True

    # Tampered SHA-256 must be rejected
    bad_release = json.loads(json.dumps(release))
    bad_release["assets"][0]["digest"] = "sha256:" + ("0" * 64)
    with pytest.raises(ValueError, match="SHA-256 verification failed"):
        updater_mod.download_and_stage_update(bad_release, stage_root=tmp_path / "stage_bad")

    # Wrong bundle ID must be rejected
    wrong_zip, wrong_sha = _make_fake_app_zip(tmp_path / "wrong", bundle_id="com.evil.impostor", version="1.2.0")
    wrong_bytes = wrong_zip.read_bytes()
    wrong_release = json.loads(json.dumps(release))
    wrong_release["assets"][0]["digest"] = f"sha256:{wrong_sha}"
    monkeypatch.setattr(updater_mod.urllib.request, "urlopen", lambda *_a, **_kw: _FakeHTTPResp(wrong_bytes))
    with pytest.raises(ValueError, match="Bundle identifier mismatch"):
        updater_mod.download_and_stage_update(wrong_release, stage_root=tmp_path / "stage_wrong")


def test_updater_atomic_swap_and_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    apps_dir = tmp_path / "Applications"
    apps_dir.mkdir()
    target_app = apps_dir / f"{APP_NAME}.app"
    (target_app / "Contents").mkdir(parents=True)
    with open(target_app / "Contents" / "Info.plist", "wb") as handle:
        plistlib.dump({"CFBundleIdentifier": BUNDLE_ID, "CFBundleShortVersionString": "1.1.3"}, handle)
    (target_app / "Contents" / "marker.txt").write_text("old-version", encoding="utf-8")

    staged_app = tmp_path / "staged" / f"{APP_NAME}.app"
    (staged_app / "Contents").mkdir(parents=True)
    with open(staged_app / "Contents" / "Info.plist", "wb") as handle:
        plistlib.dump({"CFBundleIdentifier": BUNDLE_ID, "CFBundleShortVersionString": "1.2.0"}, handle)
    (staged_app / "Contents" / "marker.txt").write_text("new-version", encoding="utf-8")

    # Test rollback when shutil.move fails
    orig_move = updater_mod.shutil.move

    def _fail_move(_src: str, _dst: str) -> None:
        raise OSError("simulated disk error")

    monkeypatch.setattr(updater_mod.shutil, "move", _fail_move)
    with pytest.raises(OSError, match="simulated disk error"):
        updater_mod.swap_app_bundle_atomic(staged_app, target_app)
    assert (target_app / "Contents" / "marker.txt").read_text(encoding="utf-8") == "old-version"

    # Restore move and verify clean atomic swap
    monkeypatch.setattr(updater_mod.shutil, "move", orig_move)
    updater_mod.swap_app_bundle_atomic(staged_app, target_app)
    assert (target_app / "Contents" / "marker.txt").read_text(encoding="utf-8") == "new-version"
