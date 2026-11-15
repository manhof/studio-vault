#!/usr/bin/env python3
"""Generate Studio Vault packaging/icon.png (1024x1024) and packaging/icon.icns.

Pure Python 3 stdlib RGBA PNG writer + macOS sips/iconutil (zero Pillow dependency).
"""

from __future__ import annotations

import math
import shutil
import struct
import subprocess
import tempfile
import zlib
from pathlib import Path

SIZE = 1024
TRANSPARENT = b"\x00\x00\x00\x00"
BG_DARK = b"\x0e\x0f\x11\xff"       # #0E0F11 Studio Vault background
PANEL_RING = b"\x16\x18\x1c\xff"    # #16181C Vault dial surface
BORDER_LINE = b"\x2c\x31\x3c\xff"   # Subtle metallic squircle bevel
DIAL_STROKE = b"\x25\x3b\x39\xff"   # Muted teal-slate inner ring
ACCENT_TEAL = b"\x00\xd6\xb4\xff"   # #00D6B4 Studio Vault primary accent
ACCENT_GLOW = b"\x0a\x4d\x44\xff"   # Subtle waveform halo


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type)
    crc = zlib.crc32(data, crc) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def write_rgba_png(dest: Path, width: int, height: int, raw_scanlines: bytes) -> None:
    """Write uncompressed scanlines (filter byte 0 per row) as a valid RGBA PNG."""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    compressed = zlib.compress(raw_scanlines, level=6)
    payload = (
        b"\x89PNG\r\n\x1a\n"
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", compressed)
        + _png_chunk(b"IEND", b"")
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(payload)


def _rounded_rect_span(y: int, margin: int, radius: int) -> tuple[int, int] | None:
    top, bottom = margin, SIZE - margin
    if y < top or y >= bottom:
        return None
    inner_top = top + radius
    inner_bottom = bottom - radius
    if inner_top <= y < inner_bottom:
        return margin, SIZE - margin
    dy = (inner_top - y - 0.5) if y < inner_top else (y + 0.5 - inner_bottom)
    if dy >= radius:
        return None
    dx = int(round(math.sqrt(max(0.0, radius * radius - dy * dy))))
    x0 = margin + radius - dx
    x1 = SIZE - margin - radius + dx
    return (x0, x1) if x1 > x0 else None


def _circle_span(y: int, cx: int, cy: int, radius: int) -> tuple[int, int] | None:
    dy = abs((y + 0.5) - cy)
    if dy >= radius:
        return None
    dx = int(round(math.sqrt(max(0.0, radius * radius - dy * dy))))
    return (cx - dx, cx + dx) if dx > 0 else None


def render_studio_vault_icon() -> bytes:
    """Render 1024x1024 RGBA scanlines featuring dark squircle + teal vault waveform."""
    row_stride = 1 + SIZE * 4
    buf = bytearray(SIZE * row_stride)
    cx = cy = SIZE // 2
    margin, corner_r, border_w = 80, 196, 8

    # 9-bar symmetric studio waveform inside the vault dial
    bar_heights = (136, 236, 352, 212, 436, 268, 368, 196, 128)
    bar_w, bar_gap = 34, 20
    half_w = bar_w // 2
    total_bars_w = len(bar_heights) * bar_w + (len(bar_heights) - 1) * bar_gap
    start_x = cx - total_bars_w // 2
    bars = [
        (start_x + idx * (bar_w + bar_gap) + half_w, height // 2)
        for idx, height in enumerate(bar_heights)
    ]

    empty_fill = TRANSPARENT * SIZE
    for y in range(SIZE):
        row_off = y * row_stride
        buf[row_off] = 0  # PNG filter type 0 (None)
        buf[row_off + 1 : row_off + row_stride] = empty_fill

        outer = _rounded_rect_span(y, margin, corner_r)
        if outer is None:
            continue
        ox0, ox1 = outer
        buf[row_off + 1 + ox0 * 4 : row_off + 1 + ox1 * 4] = BORDER_LINE * (ox1 - ox0)

        inner = _rounded_rect_span(y, margin + border_w, corner_r - border_w)
        if inner is not None:
            ix0, ix1 = inner
            buf[row_off + 1 + ix0 * 4 : row_off + 1 + ix1 * 4] = BG_DARK * (ix1 - ix0)

        # Vault dial ring
        ring_outer = _circle_span(y, cx, cy, 336)
        if ring_outer is not None:
            rx0, rx1 = ring_outer
            buf[row_off + 1 + rx0 * 4 : row_off + 1 + rx1 * 4] = DIAL_STROKE * (rx1 - rx0)
        ring_inner = _circle_span(y, cx, cy, 322)
        if ring_inner is not None:
            rix0, rix1 = ring_inner
            buf[row_off + 1 + rix0 * 4 : row_off + 1 + rix1 * 4] = PANEL_RING * (rix1 - rix0)

        # Subtle center playhead horizon line inside vault dial
        if abs(y - cy) <= 2 and ring_inner is not None:
            hx0, hx1 = ring_inner[0] + 36, ring_inner[1] - 36
            if hx1 > hx0:
                buf[row_off + 1 + hx0 * 4 : row_off + 1 + hx1 * 4] = ACCENT_GLOW * (hx1 - hx0)

        # Rounded-cap vertical waveform bars (#00D6B4)
        dy_center = abs(y - cy)
        for bx_center, half_h in bars:
            body_half = max(0, half_h - half_w)
            if dy_center <= body_half:
                bx0, bx1 = bx_center - half_w, bx_center + half_w
            elif dy_center < half_h:
                cap_dy = dy_center - body_half
                cap_dx = int(round(math.sqrt(max(0.0, half_w * half_w - cap_dy * cap_dy))))
                bx0, bx1 = bx_center - cap_dx, bx_center + cap_dx
            else:
                continue
            if bx1 > bx0:
                buf[row_off + 1 + bx0 * 4 : row_off + 1 + bx1 * 4] = ACCENT_TEAL * (bx1 - bx0)

    return bytes(buf)


def build_icns_from_png(png_path: Path, icns_path: Path) -> None:
    """Convert 1024x1024 PNG into macOS multi-resolution .icns via sips + iconutil."""
    icon_specs = (
        ("icon_16x16.png", 16),
        ("icon_16x16@2x.png", 32),
        ("icon_32x32.png", 32),
        ("icon_32x32@2x.png", 64),
        ("icon_128x128.png", 128),
        ("icon_128x128@2x.png", 256),
        ("icon_256x256.png", 256),
        ("icon_256x256@2x.png", 512),
        ("icon_512x512.png", 512),
    )
    with tempfile.TemporaryDirectory(prefix="studio_vault_icon_") as tmp_dir:
        iconset = Path(tmp_dir) / "StudioVault.iconset"
        iconset.mkdir(parents=True, exist_ok=True)
        for filename, dim in icon_specs:
            subprocess.run(
                ["/usr/bin/sips", "-z", str(dim), str(dim), str(png_path), "--out", str(iconset / filename)],
                check=True,
                capture_output=True,
            )
        shutil.copy2(png_path, iconset / "icon_512x512@2x.png")
        subprocess.run(
            ["/usr/bin/iconutil", "-c", "icns", str(iconset), "-o", str(icns_path)],
            check=True,
            capture_output=True,
        )


def main() -> int:
    pkg_dir = Path(__file__).resolve().parent
    png_path = pkg_dir / "icon.png"
    icns_path = pkg_dir / "icon.icns"
    raw_scanlines = render_studio_vault_icon()
    write_rgba_png(png_path, SIZE, SIZE, raw_scanlines)
    build_icns_from_png(png_path, icns_path)
    print(f"Generated {png_path.name} ({png_path.stat().st_size} B) and {icns_path.name} ({icns_path.stat().st_size} B)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
