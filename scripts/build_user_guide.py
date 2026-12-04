#!/usr/bin/env python3
"""Generate a crisp, text-searchable PDF User Guide from studio_vault/web/user_guide.json."""

from __future__ import annotations

import html
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from studio_vault import APP_NAME, __version__  # noqa: E402
from studio_vault.config.settings import load_static_defaults  # noqa: E402

GUIDE_JSON = REPO_ROOT / "studio_vault" / "web" / "user_guide.json"
OUT_PDF = REPO_ROOT / "docs" / "Studio-Vault-User-Guide.pdf"
CHROME_BIN = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def _finder_swatches() -> list[tuple[str, str]]:
    colors = load_static_defaults().get("finder_tag_colors") or {}
    return [(str(name), str(hex_val)) for name, hex_val in colors.items()]


def render_guide_html(data: dict) -> str:
    esc = html.escape
    tldr = data.get("tldr") or {}
    eli5 = data.get("eli5_local") or {}
    tldr_li = "".join(f"<li>{esc(p)}</li>" for p in tldr.get("points") or ())
    swatches_html = "".join(
        f'<span class="swatch"><span class="dot" style="background:{c}"></span>{esc(n)}</span>'
        for n, c in _finder_swatches()
    )
    sections_html = []
    for sec in data.get("sections") or ():
        steps_li = "".join(f"<li>{esc(st)}</li>" for st in sec.get("steps") or ())
        extra = f'<div class="swatch-row">{swatches_html}</div>' if sec.get("id") == "stages-and-colors" else ""
        sections_html.append(
            f'<section class="card"><h2>{esc(sec.get("title", ""))}</h2>'
            f'<p class="intro">{esc(sec.get("intro", ""))}</p>{extra}<ol>{steps_li}</ol></section>'
        )
    sc_rows = "".join(
        f"<tr><td><kbd>{esc(k)}</kbd></td><td>{esc(v)}</td></tr>"
        for k, v in (data.get("shortcuts") or ())
    )
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>{esc(APP_NAME)} User Guide v{esc(__version__)}</title>
<style>
@page {{ size: letter; margin: 0.55in 0.6in; }}
body {{ font-family: -apple-system, BlinkMacSystemFont, "Helvetica Neue", sans-serif; color: #0f172a; font-size: 10.5pt; line-height: 1.48; margin: 0; }}
header {{ border-bottom: 2px solid #0284c7; padding-bottom: 10px; margin-bottom: 14px; }}
.kicker {{ font-size: 8.5pt; font-weight: 700; letter-spacing: 0.08em; text-transform: uppercase; color: #0284c7; }}
h1 {{ margin: 2px 0 4px; font-size: 21pt; letter-spacing: -0.02em; }}
.sub {{ margin: 0; color: #475569; font-size: 10.5pt; }}
.callout {{ background: #f0f9ff; border: 1px solid #bae6fd; border-left: 4px solid #0284c7; border-radius: 8px; padding: 11px 14px; margin: 0 0 12px; page-break-inside: avoid; }}
.callout-local {{ background: #f0fdf4; border-color: #bbf7d0; border-left-color: #059669; }}
.callout h2 {{ margin: 0 0 6px; font-size: 12pt; color: #0f172a; }}
.callout p {{ margin: 0 0 6px; }}
.callout ul {{ margin: 4px 0 0; padding-left: 18px; }}
.callout li {{ margin-bottom: 4px; }}
.two-col {{ display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin-top: 6px; }}
.mini-box {{ background: #ffffff; border: 1px solid #d1fae5; border-radius: 6px; padding: 8px 10px; }}
.mini-box h3 {{ margin: 0 0 4px; font-size: 10pt; color: #047857; }}
.mini-box p {{ margin: 0; font-size: 9.5pt; color: #1e293b; }}
.card {{ border: 1px solid #cbd5e1; border-radius: 8px; padding: 10px 14px; margin-bottom: 10px; page-break-inside: avoid; }}
.card h2 {{ margin: 0 0 4px; font-size: 12pt; color: #0f172a; }}
.intro {{ margin: 0 0 6px; color: #475569; font-size: 9.8pt; }}
ol {{ margin: 0; padding-left: 18px; }}
ol li {{ margin-bottom: 4px; }}
.swatch-row {{ display: flex; flex-wrap: wrap; gap: 6px; margin: 4px 0 8px; }}
.swatch {{ display: inline-flex; align-items: center; gap: 5px; font-size: 8.8pt; background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 999px; padding: 2px 8px; }}
.dot {{ width: 9px; height: 9px; border-radius: 50%; display: inline-block; }}
table {{ width: 100%; border-collapse: collapse; margin-top: 6px; font-size: 9.5pt; }}
td {{ padding: 5px 8px; border-bottom: 1px solid #e2e8f0; }}
kbd {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 8.8pt; background: #f1f5f9; border: 1px solid #cbd5e1; border-radius: 4px; padding: 1px 6px; }}
footer {{ margin-top: 10px; text-align: center; font-size: 8.5pt; color: #64748b; }}
</style></head><body>
<header>
  <div class="kicker">{esc(APP_NAME)} · Version {esc(__version__)} · Searchable User Guide (Press Cmd+F to Search)</div>
  <h1>{esc(data.get("title", "Studio Vault User Guide"))}</h1>
  <p class="sub">{esc(data.get("subtitle", ""))}</p>
</header>
<section class="callout">
  <h2>{esc(tldr.get("heading", ""))}</h2>
  <p>{esc(tldr.get("summary", ""))}</p>
  <ul>{tldr_li}</ul>
</section>
<section class="callout callout-local">
  <h2>{esc(eli5.get("heading", ""))}</h2>
  <div class="two-col">
    <div class="mini-box"><h3>{esc(eli5.get("local_first_title", ""))}</h3><p>{esc(eli5.get("local_first_body", ""))}</p></div>
    <div class="mini-box"><h3>{esc(eli5.get("local_access_title", ""))}</h3><p>{esc(eli5.get("local_access_body", ""))}</p></div>
  </div>
</section>
{"".join(sections_html)}
<section class="card">
  <h2>Keyboard Shortcuts Reference</h2>
  <table><tbody>{sc_rows}</tbody></table>
</section>
<footer>{esc(APP_NAME)} v{esc(__version__)} · 100% Local-First macOS App · Licensed under the MIT License</footer>
</body></html>"""


def _render_with_chrome(html_path: Path, pdf_path: Path) -> bool:
    if not CHROME_BIN.is_file():
        return False
    cmd = [
        str(CHROME_BIN), "--headless=new", "--disable-gpu", "--no-sandbox",
        "--no-pdf-header-footer", f"--print-to-pdf={pdf_path}", html_path.as_uri(),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=45)
    return res.returncode == 0 and pdf_path.is_file() and pdf_path.stat().st_size > 1000


def _render_with_cupsfilter(html_path: Path, pdf_path: Path) -> bool:
    with open(pdf_path, "wb") as out:
        res = subprocess.run(["/usr/sbin/cupsfilter", str(html_path)], stdout=out, stderr=subprocess.DEVNULL, check=False, timeout=30)
    return res.returncode == 0 and pdf_path.is_file() and pdf_path.stat().st_size > 1000


def build_pdf(out_pdf: Path = OUT_PDF) -> Path:
    data = json.loads(GUIDE_JSON.read_text(encoding="utf-8"))
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        html_path = Path(tmp) / "studio_vault_user_guide.html"
        tmp_pdf = Path(tmp) / "studio_vault_user_guide.pdf"
        html_path.write_text(render_guide_html(data), encoding="utf-8")
        if not _render_with_chrome(html_path, tmp_pdf):
            if not _render_with_cupsfilter(html_path, tmp_pdf):
                raise RuntimeError("Could not render User Guide PDF via Chrome or cupsfilter.")
        os.replace(tmp_pdf, out_pdf)
    return out_pdf


if __name__ == "__main__":
    dest = build_pdf()
    print(f"Built searchable PDF -> {dest.name} ({dest.stat().st_size} bytes)")
