"""Fast (<0.2s) static contract tests for ES modules, CSS Split-View tokens, DOM, and repo guardrails."""

from __future__ import annotations

import re
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from studio_vault import APP_NAME, BUNDLE_ID  # noqa: E402

pytestmark = pytest.mark.frontend

WEB_DIR = REPO_ROOT / "studio_vault" / "web"
JS_DIR = WEB_DIR / "js"
CSS_DIR = WEB_DIR / "css"

_JS_COMMENT_RE = re.compile(r"//[^\n]*|/\*[\s\S]*?\*/")
_IMPORT_STMT_RE = re.compile(
    r"""import\s+(?:(?P<clause>[\s\S]*?)\s+from\s+)?["'](?P<spec>[^"']+)["']""",
    re.MULTILINE,
)
_REEXPORT_FROM_RE = re.compile(
    r"""export\s+(?P<clause>\*|\{[\s\S]*?\})\s+from\s+["'](?P<spec>[^"']+)["']""",
    re.MULTILINE,
)
_EXPORT_DECL_RE = re.compile(
    r"""export\s+(?:async\s+)?(?:function|const|let|var|class)\s+([A-Za-z_$][A-Za-z0-9_$]*)"""
)
_EXPORT_LIST_RE = re.compile(r"""export\s*\{([^}]+)\}""")
_CSS_IMPORT_RE = re.compile(r"""@import\s+url\(["']([^"']+)["']\)""")

REQUIRED_DOM_IDS = {
    "btn-home",
    "btn-appearance",
    "view-switcher",
    "player-bar",
    "wave-canvas",
    "wave-pins",
    "marker-popover",
    "project-drawer",
    "proj-latest-change",
    "aux-drawer",
}


class _IndexInspector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.ids: set[str] = set()
        self.inline_events: list[tuple[str, str]] = []
        self.scripts: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if attr_map.get("id"):
            self.ids.add(attr_map["id"])
        for attr_name in attr_map:
            if attr_name.startswith("on"):
                self.inline_events.append((tag, attr_name))
        if tag.lower() == "script":
            self.scripts.append(attr_map)


def _strip_js_comments(source: str) -> str:
    return _JS_COMMENT_RE.sub("", source)


def _collect_exports(js_path: Path) -> set[str]:
    clean = _strip_js_comments(js_path.read_text(encoding="utf-8"))
    exported = set(_EXPORT_DECL_RE.findall(clean))
    for block in _EXPORT_LIST_RE.findall(clean):
        for raw_item in block.split(","):
            token = raw_item.strip()
            if not token:
                continue
            parts = [p.strip() for p in token.split(" as ")]
            exported.add(parts[-1])
    return exported


def _parse_named_clause(clause: str) -> list[str]:
    named: list[str] = []
    if "{" in clause and "}" in clause:
        brace_body = clause.split("{", 1)[1].split("}", 1)[0]
        for item in brace_body.split(","):
            if tok := item.strip():
                named.append(tok.split(" as ", 1)[0].strip())
    return named


def _collect_imports(js_path: Path) -> list[tuple[list[str], str]]:
    clean = _strip_js_comments(js_path.read_text(encoding="utf-8"))
    results: list[tuple[list[str], str]] = []
    for pattern in (_IMPORT_STMT_RE, _REEXPORT_FROM_RE):
        for match in pattern.finditer(clean):
            clause = (match.group("clause") or "").strip()
            spec = match.group("spec").strip()
            results.append((_parse_named_clause(clause), spec))
    return results


def test_index_html_landmarks_module_boot_and_zero_inline_handlers() -> None:
    index_path = WEB_DIR / "index.html"
    assert index_path.is_file()
    inspector = _IndexInspector()
    inspector.feed(index_path.read_text(encoding="utf-8"))

    missing_ids = REQUIRED_DOM_IDS - inspector.ids
    assert not missing_ids, f"Missing required DOM landmarks in index.html: {sorted(missing_ids)}"
    assert not inspector.inline_events, f"Forbidden inline event handlers found: {inspector.inline_events}"
    assert len(inspector.scripts) == 1
    assert inspector.scripts[0].get("type") == "module"
    assert inspector.scripts[0].get("src") == "/static/js/app.js"


def test_es_module_graph_exports_match_and_zero_circular_imports() -> None:
    js_files = sorted(JS_DIR.rglob("*.js"))
    assert len(js_files) >= 12

    exports_by_file = {path.resolve(): _collect_exports(path) for path in js_files}
    adj: dict[Path, list[Path]] = {path.resolve(): [] for path in js_files}

    for js_file in js_files:
        src_resolved = js_file.resolve()
        for named_symbols, spec in _collect_imports(js_file):
            assert spec.startswith("."), f"{js_file.name} uses non-relative import '{spec}'"
            target = (js_file.parent / spec).resolve()
            assert target.is_file() and target.suffix == ".js", (
                f"{js_file.name} imports missing module '{spec}' -> {target}"
            )
            assert target.is_relative_to(JS_DIR.resolve())
            adj[src_resolved].append(target)

            target_exports = exports_by_file[target]
            for sym in named_symbols:
                assert sym in target_exports, (
                    f"{js_file.name} imports '{sym}' from {target.name}, "
                    f"which only exports {sorted(target_exports)}"
                )

    # 3-color DFS cycle check: 0 = unvisited, 1 = visiting, 2 = visited
    state: dict[Path, int] = {node: 0 for node in adj}
    stack: list[str] = []

    def _dfs(node: Path) -> None:
        state[node] = 1
        stack.append(node.name)
        for nxt in adj[node]:
            if state[nxt] == 1:
                cycle = " -> ".join([*stack, nxt.name])
                raise AssertionError(f"Circular ES module import detected: {cycle}")
            if state[nxt] == 0:
                _dfs(nxt)
        stack.pop()
        state[node] = 2

    for module_path in sorted(adj):
        if state[module_path] == 0:
            _dfs(module_path)


def test_css_dark_studio_tokens_and_half_screen_overflow_rules() -> None:
    manifest_path = WEB_DIR / "app.css"
    assert manifest_path.is_file()
    manifest_txt = manifest_path.read_text(encoding="utf-8")
    imported_sheets = _CSS_IMPORT_RE.findall(manifest_txt)
    assert len(imported_sheets) >= 5
    for rel_sheet in imported_sheets:
        resolved = (WEB_DIR / rel_sheet).resolve()
        assert resolved.is_file(), f"Missing @import stylesheet in app.css: {rel_sheet}"

    combined_css = "\n".join(p.read_text(encoding="utf-8") for p in sorted(CSS_DIR.glob("*.css")))
    for token_decl in (
        "--base-font-px: 16",
        "--bg: #10141b",
        "--panel: #181f2a",
        "--accent: #38bdf8",
    ):
        assert token_decl in combined_css.lower(), f"Missing Studio Vault :root token '{token_decl}'"

    for rule_snippet in (
        "minmax(0, 1fr)",
        "max-width: 100vw",
        "min-width: 0",
        "@media (max-width: 920px)",
        "@media (max-width: 700px)",
    ):
        assert rule_snippet in combined_css, f"Missing Split-View responsive CSS rule '{rule_snippet}'"

    for zebra_token in (
        "--row-odd", "--row-alt", "--row-alt-on", "--card-alt", "--card-alt-on",
        "--card-border-alt", "--card-border-alt-on", "--col-alt", "--col-alt-on", 'html[data-zebra="off"]',
    ):
        assert zebra_token in combined_css, f"Missing zebra shading token/rule '{zebra_token}'"
    theme_js = (JS_DIR / "theme.js").read_text(encoding="utf-8")
    assert "--row-alt-on" in theme_js and "removeProperty" in theme_js

    hub_css = (CSS_DIR / "hub_and_board.css").read_text(encoding="utf-8")
    assert hub_css.index(".proj-table tbody tr:nth-child(even)") < hub_css.index(".proj-table tbody tr:hover")
    assert hub_css.index(".proj-table tbody tr:nth-child(even)") < hub_css.index(".proj-table tbody tr.is-playing")
    assert hub_css.index(".proj-card:nth-child(even)") < hub_css.index(".proj-card:hover")
    assert hub_css.index(".proj-card:nth-child(even)") < hub_css.index(".proj-card.is-playing")
    assert hub_css.index(".kanban-col:nth-child(even)") < hub_css.index(".kanban-col.drag-over")

    help_css = (CSS_DIR / "help_and_lookup.css").read_text(encoding="utf-8")
    assert help_css.index(".batch-track-row:nth-child(even)") < help_css.index(".batch-track-row:hover")

    index_html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="btn-rename-folder"' in index_html
    assert 'v1.2.0' in index_html
    assert 'version: "1.2.0"' in (JS_DIR / "state.js").read_text(encoding="utf-8")
    assert "promptDrawerFolderRename" in (JS_DIR / "app.js").read_text(encoding="utf-8")
    assert "renderDoctorSection" in (JS_DIR / "mix_launcher.js").read_text(encoding="utf-8")
    assert "renderLocalApiSection" in (JS_DIR / "settings_and_logs.js").read_text(encoding="utf-8")
    assert (JS_DIR / "local_api_ui.js").is_file()


def _iter_repo_checked_files() -> list[Path]:
    roots = [
        REPO_ROOT / "studio_vault",
        REPO_ROOT / "tests",
        REPO_ROOT / "packaging",
        REPO_ROOT / "docs",
        REPO_ROOT / "README.md",
        REPO_ROOT / "PLAN.md",
        REPO_ROOT / "build_mac_app.sh",
        REPO_ROOT / "Start Studio Vault.command",
    ]
    collected: list[Path] = []
    for item in roots:
        if item.is_file():
            collected.append(item)
        elif item.is_dir():
            for sub in sorted(item.rglob("*")):
                if sub.is_file() and "__pycache__" not in sub.parts and not sub.name.startswith("."):
                    collected.append(sub)
    return collected


def test_repo_guardrails_line_caps_zero_user_paths_and_standalone_branding() -> None:
    assert APP_NAME == "Studio Vault"
    assert BUNDLE_ID == "com.studiovault.app"

    forbidden_brand = "bak" + "kis"
    users_prefix = "/" + "Users/"
    explicit_home_re = re.compile(users_prefix + r"(?!<)[A-Za-z0-9._-]+")
    line_capped_exts = {".py", ".js", ".css", ".html", ".md"}
    binary_exts = {".png", ".icns", ".pdf", ".pyc", ".so", ".dylib"}

    checked = _iter_repo_checked_files()
    assert checked, "Expected repository files to inspect"

    for path in checked:
        if path.suffix.lower() in binary_exts:
            continue
        rel = path.relative_to(REPO_ROOT)
        text = path.read_text(encoding="utf-8")
        line_count = len(text.splitlines())

        if path.suffix.lower() in line_capped_exts:
            assert line_count <= 350, f"{rel} exceeds 350-line modularity limit ({line_count} lines)"
        if rel == Path("PLAN.md"):
            assert line_count <= 120, f"PLAN.md exceeds 120-line router target ({line_count} lines)"
        if rel == Path("docs/plans/index.md"):
            assert line_count <= 25, f"docs/plans/index.md exceeds 25-line cap ({line_count} lines)"

        assert forbidden_brand not in text.lower(), f"Forbidden external brand string found in {rel}"
        assert explicit_home_re.search(text) is None, f"Hardcoded user home path found in {rel}"
        if rel != Path("studio_vault/config/paths.py"):
            assert users_prefix not in text, f"Unsanitized home prefix found in {rel}"
