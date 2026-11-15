"""Version synchronization and standalone configuration sandbox verification."""

from __future__ import annotations

import os
import re
from pathlib import Path

import studio_vault
from studio_vault import APP_NAME, APP_SLUG, BUNDLE_ID, __version__
from studio_vault.config.paths import bundle_dir, config_dir, default_db_path, sanitize_tilde
from studio_vault.config.settings import load_static_defaults


def test_package_metadata_constants() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+", __version__) is not None
    assert APP_NAME == "Studio Vault"
    assert APP_SLUG == "studio-vault"
    assert BUNDLE_ID == "com.studiovault.app"
    assert studio_vault.__all__ == ["__version__", "APP_NAME", "APP_SLUG", "BUNDLE_ID"]


def test_version_matches_defaults_json() -> None:
    defaults = load_static_defaults()
    assert defaults.get("version") == __version__


def test_version_synced_in_docs_when_present() -> None:
    repo_root = bundle_dir().parent
    readme_file = repo_root / "README.md"
    if readme_file.is_file():
        assert __version__ in readme_file.read_text(encoding="utf-8")

    plans_index = repo_root / "docs" / "plans" / "index.md"
    if plans_index.is_file():
        assert __version__ in plans_index.read_text(encoding="utf-8")


def test_config_dir_isolated_from_real_home(tmp_path: Path) -> None:
    cfg = config_dir()
    db_file = default_db_path()
    real_app_support = Path.home() / "Library" / "Application Support" / APP_NAME

    assert os.environ.get("STUDIO_VAULT_CONFIG_DIR") == str(cfg)
    assert cfg.is_dir()
    assert cfg != real_app_support
    assert tmp_path in cfg.parents or cfg == tmp_path
    assert db_file == cfg / "studio_vault.db"

    home_child = Path.home() / "Music" / "SampleSong"
    assert sanitize_tilde(home_child) == "~/Music/SampleSong"
    assert sanitize_tilde(Path.home()) == "~"
