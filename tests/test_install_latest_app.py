"""Tests for scripts/install_latest_app.sh and build_mac_app.sh installer integration."""

from __future__ import annotations

import os
import plistlib
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
INSTALL_SCRIPT = REPO_ROOT / "scripts" / "install_latest_app.sh"
BUILD_SCRIPT = REPO_ROOT / "build_mac_app.sh"


def test_install_and_build_scripts_pass_zsh_syntax_and_hygiene() -> None:
    assert INSTALL_SCRIPT.is_file()
    for script in (INSTALL_SCRIPT, BUILD_SCRIPT):
        res = subprocess.run(["/bin/zsh", "-n", str(script)], capture_output=True, text=True, check=False)
        assert res.returncode == 0, res.stderr
        text = script.read_text(encoding="utf-8")
        home_prefix = "/" + "Users/"
        assert home_prefix not in text, f"Hardcoded personal path in {script.name}"
    assert "--no-install" in BUILD_SCRIPT.read_text(encoding="utf-8")


def test_install_latest_app_dry_run_reports_version_and_swap(tmp_path: Path) -> None:
    fake_app = tmp_path / "Studio Vault.app"
    plist_path = fake_app / "Contents" / "Info.plist"
    plist_path.parent.mkdir(parents=True)
    with plist_path.open("wb") as f:
        plistlib.dump({"CFBundleShortVersionString": "9.9.9"}, f)
    env = dict(os.environ)
    env["STUDIO_VAULT_SOURCE_APP"] = str(fake_app)
    env["STUDIO_VAULT_TARGET_APP"] = str(tmp_path / "Applications" / "Studio Vault.app")
    res = subprocess.run(
        ["/bin/zsh", str(INSTALL_SCRIPT), "--dry-run", "--pin-dock", "--launch"],
        cwd=str(REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert "v9.9.9" in res.stdout
    assert "ditto" in res.stdout
    assert "verify/repair Dock shortcut" in res.stdout
