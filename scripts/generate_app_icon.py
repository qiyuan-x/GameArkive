"""生成 GameArkive 桌面端 app.ico（多分辨率 PNG 帧）、网页 favicon.ico 与 brand.svg。"""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)

BRAND_SVG = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64" fill="none">
  <defs>
    <linearGradient id="ga-bg" x1="8" y1="6" x2="56" y2="58" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#172235"/>
      <stop offset="100%" stop-color="#0d131f"/>
    </linearGradient>
    <linearGradient id="ga-prism" x1="18" y1="12" x2="46" y2="50" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#60a5fa"/>
      <stop offset="55%" stop-color="#38bdf8"/>
      <stop offset="100%" stop-color="#818cf8"/>
    </linearGradient>
  </defs>
  <rect x="4" y="4" width="56" height="56" rx="14" fill="url(#ga-bg)" stroke="#3b82f6" stroke-opacity="0.38" stroke-width="2"/>
  <path d="M32 13 49 22.8v18.4L32 51 15 41.2V22.8Z" stroke="url(#ga-prism)" stroke-width="2.6" stroke-linejoin="round" fill="#1e293b" fill-opacity="0.45"/>
  <path d="M32 19 42.5 43h-4.6l-2.3-5.4h-7.2L26.1 43h-4.6L32 19Zm0 7.6-2.4 6.8h4.8L32 26.6Z" fill="#e2e8f0"/>
</svg>
"""


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)


def _encode_png_rgba(width: int, height: int, rgba: bytearray) -> bytes:
    stride = width * 4
    rows = bytearray((stride + 1) * height)
    for y in range(height):
        rows[y * (stride + 1)] = 0
        rows[y * (stride + 1) + 1 : (y + 1) * (stride + 1)] = rgba[y * stride : (y + 1) * stride]
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(rows), 9)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


def _blend(dst: list[float], r: float, g: float, b: float, a: float) -> None:
    if a <= 0.0:
        return
    a = min(1.0, a)
    inv = 1.0 - a
    out_a = a + dst[3] * inv
    if out_a <= 1e-6:
        return
    dst[0] = (r * a + dst[0] * dst[3] * inv) / out_a
    dst[1] = (g * a + dst[1] * dst[3] * inv) / out_a
    dst[2] = (b * a + dst[2] * dst[3] * inv) / out_a
    dst[3] = out_a


def _sd_rounded_box(px: float, py: float, cx: float, cy: float, hx: float, hy: float, r: float) -> float:
    dx = abs(px - cx) - hx + r
    dy = abs(py - cy) - hy + r
    return math.hypot(max(dx, 0.0), max(dy, 0.0)) + min(max(dx, dy), 0.0) - r


def _sd_segment(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    pax, pay = px - ax, py - ay
    bax, bay = bx - ax, by - ay
    denom = bax * bax + bay * bay
    h = 0.0 if denom <= 1e-12 else max(0.0, min(1.0, (pax * bax + pay * bay) / denom))
    return math.hypot(pax - bax * h, pay - bay * h)


def _sd_polygon(px: float, py: float, pts: list[tuple[float, float]]) -> float:
    n = len(pts)
    d = (px - pts[0][0]) ** 2 + (py - pts[0][1]) ** 2
    s = 1.0
    j = n - 1
    for i in range(n):
        ix, iy = pts[i]
        jx, jy = pts[j]
        ex, ey = jx - ix, jy - iy
        wx, wy = px - ix, py - iy
        denom = ex * ex + ey * ey
        t = max(0.0, min(1.0, (wx * ex + wy * ey) / denom)) if denom > 1e-12 else 0.0
        bx, by = wx - ex * t, wy - ey * t
        d = min(d, bx * bx + by * by)
        cond = (py >= iy, py < jy, ex * wy > ey * wx)
        if all(cond) or not any(cond):
            s *= -1.0
        j = i
    return s * math.sqrt(d)


def _cov(sd: float, aa: float) -> float:
    return max(0.0, min(1.0, 0.5 - sd / max(aa, 1e-4)))


def _sample_pixel(u: float, v: float, aa: float) -> tuple[float, float, float, float]:
    col = [0.0, 0.0, 0.0, 0.0]

    # 1. 圆角深色底座 + 细腻青蓝描边
    bg_sd = _sd_rounded_box(u, v, 32.0, 32.0, 28.0, 28.0, 14.0)
    bg_a = _cov(bg_sd, aa)
    if bg_a > 0.0:
        t = max(0.0, min(1.0, (u + v - 12.0) / 104.0))
        r = 23.0 + (13.0 - 23.0) * t
        g = 34.0 + (19.0 - 34.0) * t
        b = 53.0 + (31.0 - 53.0) * t
        _blend(col, r, g, b, bg_a)

        border_a = max(0.0, _cov(abs(bg_sd + 1.0) - 1.0, aa)) * 0.42
        _blend(col, 59.0, 130.0, 246.0, border_a)

    # 2. 外部六边形晶格轮廓
    hex_pts = [(32.0, 12.8), (49.0, 22.6), (49.0, 41.4), (32.0, 51.2), (15.0, 41.4), (15.0, 22.6)]
    hex_sd = _sd_polygon(u, v, hex_pts)
    _blend(col, 30.0, 41.0, 59.0, _cov(hex_sd, aa) * 0.48)

    hex_stroke = min(
        _sd_segment(u, v, hex_pts[i][0], hex_pts[i][1], hex_pts[(i + 1) % 6][0], hex_pts[(i + 1) % 6][1])
        for i in range(6)
    )
    stroke_a = _cov(hex_stroke - 1.35, aa)
    if stroke_a > 0.0:
        pt = max(0.0, min(1.0, ((u - 16.0) + (v - 14.0)) / 70.0))
        sr = 96.0 + (129.0 - 96.0) * pt
        sg = 165.0 + (140.0 - 165.0) * pt
        sb = 250.0 + (248.0 - 250.0) * pt
        _blend(col, sr, sg, sb, stroke_a)

    # 3. 中央档案几何核 "A" 字标
    outer_a = [(32.0, 18.8), (42.8, 43.0), (38.0, 43.0), (35.7, 37.5), (28.3, 37.5), (26.0, 43.0), (21.2, 43.0)]
    inner_hole = [(32.0, 26.2), (29.5, 33.4), (34.5, 33.4)]
    a_sd = max(_sd_polygon(u, v, outer_a), -_sd_polygon(u, v, inner_hole))
    _blend(col, 232.0, 240.0, 250.0, _cov(a_sd, aa))

    return col[0], col[1], col[2], col[3]


def render_icon_png(size: int) -> bytes:
    scale = 2 if size >= 48 else 4
    rgba = bytearray(size * size * 4)
    aa = 64.0 / size * 0.9
    inv_s = 1.0 / scale
    norm = inv_s * inv_s

    for y in range(size):
        for x in range(size):
            sr = sg = sb = sa = 0.0
            for sy in range(scale):
                v = (y + (sy + 0.5) * inv_s) * (64.0 / size)
                for sx in range(scale):
                    u = (x + (sx + 0.5) * inv_s) * (64.0 / size)
                    r, g, b, a = _sample_pixel(u, v, aa)
                    sr += r * a
                    sg += g * a
                    sb += b * a
                    sa += a
            sa *= norm
            idx = (y * size + x) * 4
            if sa > 1e-4:
                rgba[idx] = max(0, min(255, int(round((sr * norm) / sa))))
                rgba[idx + 1] = max(0, min(255, int(round((sg * norm) / sa))))
                rgba[idx + 2] = max(0, min(255, int(round((sb * norm) / sa))))
                rgba[idx + 3] = max(0, min(255, int(round(sa * 255.0))))
    return _encode_png_rgba(size, size, rgba)


def build_ico(frames: list[tuple[int, bytes]]) -> bytes:
    header = struct.pack("<HHH", 0, 1, len(frames))
    offset = 6 + 16 * len(frames)
    dirs = []
    blobs = []
    for size, png_data in frames:
        dim = 0 if size >= 256 else size
        dirs.append(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(png_data), offset))
        blobs.append(png_data)
        offset += len(png_data)
    return header + b"".join(dirs) + b"".join(blobs)


def main() -> None:
    app_ico = ROOT / "src" / "gui" / "assets" / "app.ico"
    web_fav = ROOT / "src" / "gui" / "web" / "assets" / "favicon.ico"
    web_svg = ROOT / "src" / "gui" / "web" / "assets" / "brand.svg"

    app_ico.parent.mkdir(parents=True, exist_ok=True)
    web_fav.parent.mkdir(parents=True, exist_ok=True)

    frames = [(sz, render_icon_png(sz)) for sz in ICO_SIZES]
    ico_bytes = build_ico(frames)
    app_ico.write_bytes(ico_bytes)

    fav_frames = [f for f in frames if f[0] in (16, 32, 48)]
    web_fav.write_bytes(build_ico(fav_frames))
    if not web_svg.exists():
        web_svg.write_text(BRAND_SVG, encoding="utf-8")
    print(f"Generated: {app_ico} ({len(ico_bytes)} bytes), {web_fav}, {web_svg}")


if __name__ == "__main__":
    main()
