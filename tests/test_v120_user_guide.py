"""Tests for v1.2.0 searchable User Guide (JSON, searchable PDF, RPC & in-app '?' drawer)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from studio_vault import __version__  # noqa: E402
from studio_vault.backend import AppBackend  # noqa: E402
from studio_vault.backend import settings_api  # noqa: E402
from studio_vault.config.settings import AppSettings  # noqa: E402
from studio_vault.storage import StudioStorage  # noqa: E402

GUIDE_JSON = REPO_ROOT / "studio_vault" / "web" / "user_guide.json"
GUIDE_PDF = REPO_ROOT / "docs" / "Studio-Vault-User-Guide.pdf"


def test_user_guide_json_has_tldr_eli5_and_sections() -> None:
    data = json.loads(GUIDE_JSON.read_text(encoding="utf-8"))
    assert "TL;DR" in data["tldr"]["heading"]
    assert len(data["tldr"]["points"]) >= 3
    eli5 = data["eli5_local"]
    assert "Local-First" in eli5["local_first_title"]
    assert "Local Access" in eli5["local_access_title"]
    assert len(data["sections"]) >= 6
    assert any("Enter & Edit" in s["title"] for s in data["sections"])
    assert len(data["shortcuts"]) >= 8


def test_searchable_user_guide_pdf_bundled_and_readable() -> None:
    assert GUIDE_PDF.is_file(), "docs/Studio-Vault-User-Guide.pdf must be built and committed"
    raw = GUIDE_PDF.read_bytes()
    assert raw.startswith(b"%PDF-") and len(raw) > 20_000
    try:
        import Foundation
        import Quartz

        url = Foundation.NSURL.fileURLWithPath_(str(GUIDE_PDF))
        doc = Quartz.PDFDocument.alloc().initWithURL_(url)
        assert doc is not None and doc.pageCount() >= 2
        text = "\n".join(doc.pageAtIndex_(i).string() or "" for i in range(doc.pageCount()))
        for needle in (__version__, "TL;DR", "Local-First", "Local Access", "How to Enter"):
            assert needle in text
    except ImportError:
        pass


def test_open_user_guide_pdf_rpc_invokes_macos_open(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage = StudioStorage(tmp_path / "vault_v120.db")
    storage.save_settings(AppSettings(watcher_enabled=False, spotlight_discovery_enabled=False))
    backend = AppBackend(storage, auto_start_background=False)
    calls: list[list[str]] = []
    monkeypatch.setattr(
        settings_api.subprocess, "run",
        lambda cmd, **_kw: calls.append(list(cmd)) or subprocess.CompletedProcess(cmd, 0, b"", b""),
    )
    try:
        res = backend.dispatch_rpc("open_user_guide_pdf")
        assert res["ok"] is True
        assert res["path_tilde"].endswith("Studio-Vault-User-Guide.pdf")
        assert calls and calls[0][0] == "/usr/bin/open" and calls[0][1].endswith("Studio-Vault-User-Guide.pdf")
    finally:
        backend.shutdown()
        storage.close()


def test_help_guide_ui_search_and_tabs_in_jsc() -> None:
    jsc = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/Current/Helpers/jsc")
    if not jsc.is_file():
        pytest.skip("JavaScriptCore jsc not present")
    js_dir = str(REPO_ROOT / "studio_vault" / "web" / "js")
    guide_payload = GUIDE_JSON.read_text(encoding="utf-8")
    probe = f"""
const mk = (tag) => ({{ tagName: tag, className: "", style: {{}}, dataset: {{}}, children: [], _ev: {{}}, _at: {{}}, classList: {{ toggle(){{}}, add(){{}}, remove(){{}} }}, setAttribute(k, v){{ this._at[k] = v; }}, append(...a){{ a.flat().forEach((c) => c && typeof c === "object" && this.children.push(c)); }}, appendChild(c){{ this.children.push(c); return c; }}, addEventListener(k, f){{ this._ev[k] = f; }}, remove(){{}}, querySelector(){{ return null; }}, querySelectorAll(){{ return []; }}, set innerHTML(v){{ if (!v) this.children = []; }}, textContent: "", value: "" }});
globalThis.window = globalThis; globalThis.location = {{ search: "?t=tok" }};
globalThis.URLSearchParams = class {{ get(){{ return "tok"; }} }}; globalThis.navigator = {{}};
globalThis.document = {{ body: mk("body"), documentElement: mk("html"), createElement: mk, createTextNode: (t) => ({{ textContent: t }}), getElementById: () => mk("div"), querySelector: () => ({{ content: "tok" }}), querySelectorAll: () => [], addEventListener(){{}} }};
globalThis.setTimeout ??= () => 0; globalThis.clearTimeout ??= () => {{}};
const guideObj = {guide_payload};
globalThis.fetch = async (u) => ({{ ok: true, json: async () => u.includes("user_guide.json") ? guideObj : ({{ ok: true, result: {{ ok: true }} }}) }});
const tx = (n) => [n.textContent || "", ...(n.children || []).map(tx)].join(" ");
const findTag = (n, tag) => [...(n.tagName === tag ? [n] : []), ...(n.children || []).flatMap((c) => findTag(c, tag))];
(async () => {{
  const {{ filterGuideData, renderHelpGuideDrawer }} = await import("{js_dir}/help_guide_ui.js");
  const fLocal = filterGuideData(guideObj, "local-first");
  if (!fLocal.showEli5 || fLocal.showTldr) throw new Error("Search filter failed for local-first");
  const host = mk("div");
  await renderHelpGuideDrawer(host);
  if (!tx(host).includes("TL;DR") || !tx(host).includes("Open Searchable PDF")) throw new Error("Guide drawer missing TL;DR or PDF button");
  const detailsInit = findTag(host, "details");
  if (detailsInit.length < 3) throw new Error("Expected collapsible <details> sections");
  if (!detailsInit[0].open || detailsInit[1].open) throw new Error("Expected TL;DR open and ELI5 collapsed by default");
  const toggleBtn = findTag(host, "button").find((b) => tx(b).includes("Expand All"));
  if (!toggleBtn) throw new Error("Missing Expand All button");
  toggleBtn._ev.click();
  if (!findTag(host, "details").every((d) => d.open)) throw new Error("Expand All did not open every section");
  const searchIn = findTag(host, "input")[0];
  searchIn._ev.input({{ target: {{ value: "camelot" }} }});
  if (!tx(host).includes("How to Enter") || tx(host).includes("TL;DR")) throw new Error("Live search did not narrow results");
  if (!findTag(host, "details").every((d) => d.open)) throw new Error("Search results should auto-expand");
  print("HELP_GUIDE_OK");
}})().catch((e) => {{ print("ERR:" + e); quit(1); }});"""
    res = subprocess.run([str(jsc), "-m", "-e", probe], cwd=str(REPO_ROOT), capture_output=True, text=True, check=False)
    assert res.returncode == 0 and "HELP_GUIDE_OK" in res.stdout, res.stdout + res.stderr
