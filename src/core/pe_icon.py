"""纯标准库 PE 图标解析工具：直接从游戏主程序 EXE 提取原版高清游戏图标（PNG）。"""

from __future__ import annotations

import os
import struct
import zlib
from pathlib import Path


_SKIP_EXE_RE = ("crash", "uninst", "setup", "update", "launcher", "unity", "vc_redist", "webview")


def _png_chunk(tag: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)


def _dib32_to_png(blob: bytes, target_w: int, target_h: int) -> bytes | None:
    if len(blob) < 40:
        return None
    hdr_sz, bw, bh, planes, bpp, comp, _img_sz, _xppm, _yppm, clr_used, _imp = struct.unpack_from("<IiiHHIIIIII", blob, 0)
    if hdr_sz < 40 or planes != 1 or bpp != 32 or comp not in (0, 3):
        return None
    w = bw if bw > 0 else target_w
    h_raw = abs(bh)
    # ICO DIB 高度通常为像素高度的 2 倍（XOR + AND 掩码）
    h = target_h if target_h > 0 and h_raw == target_h * 2 else (h_raw // 2 if h_raw == w * 2 else h_raw)
    if w <= 0 or h <= 0 or w > 1024 or h > 1024:
        return None

    palette_bytes = (12 if comp == 3 and hdr_sz == 40 else 0) + clr_used * 4
    pix_off = hdr_sz + palette_bytes
    stride = w * 4
    need = pix_off + stride * h
    if len(blob) < need:
        return None

    bottom_up = bh > 0
    and_off = pix_off + stride * h
    and_stride = ((w + 31) // 32) * 4
    has_and = len(blob) >= and_off + and_stride * h

    all_zero_alpha = True
    for y in range(h):
        row_start = pix_off + y * stride
        for x in range(w):
            if blob[row_start + x * 4 + 3] != 0:
                all_zero_alpha = False
                break
        if not all_zero_alpha:
            break

    rows = bytearray((stride + 1) * h)
    for out_y in range(h):
        src_y = (h - 1 - out_y) if bottom_up else out_y
        src_row = pix_off + src_y * stride
        dst_row = out_y * (stride + 1)
        rows[dst_row] = 0
        for x in range(w):
            b, g, r, a = blob[src_row + x * 4 : src_row + x * 4 + 4]
            if all_zero_alpha and has_and:
                mask_byte = blob[and_off + src_y * and_stride + (x >> 3)]
                transparent = bool(mask_byte & (0x80 >> (x & 7)))
                a = 0 if transparent else 255
            p = dst_row + 1 + x * 4
            rows[p] = r
            rows[p + 1] = g
            rows[p + 2] = b
            rows[p + 3] = a

    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    idat = zlib.compress(bytes(rows), 6)
    return b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", ihdr) + _png_chunk(b"IDAT", idat) + _png_chunk(b"IEND", b"")


def extract_exe_icon_png(exe_path: Path) -> bytes | None:
    """从 Windows PE 可执行文件的 RT_GROUP_ICON / RT_ICON 资源提取最高清 PNG 字节。"""
    try:
        data = exe_path.read_bytes()
    except OSError:
        return None
    if len(data) < 0x100 or data[:2] != b"MZ":
        return None

    pe_off = struct.unpack_from("<I", data, 0x3C)[0]
    if pe_off + 24 > len(data) or data[pe_off : pe_off + 4] != b"PE\x00\x00":
        return None
    num_sec = struct.unpack_from("<H", data, pe_off + 6)[0]
    opt_sz = struct.unpack_from("<H", data, pe_off + 20)[0]
    opt_off = pe_off + 24
    if opt_off + 2 > len(data):
        return None
    magic = struct.unpack_from("<H", data, opt_off)[0]
    dd_off = opt_off + (112 if magic == 0x20B else 96)
    if dd_off + 24 > len(data):
        return None
    rsrc_rva, _ = struct.unpack_from("<II", data, dd_off + 16)
    if rsrc_rva == 0:
        return None

    sec_off = opt_off + opt_sz
    sections: list[tuple[int, int, int]] = []
    for i in range(num_sec):
        off = sec_off + i * 40
        if off + 40 > len(data):
            break
        _name, vsz, va, rsz, ptr = struct.unpack_from("<8sIIII", data, off)
        sections.append((va, max(vsz, rsz), ptr))

    def rva2off(rva: int) -> int:
        for va, sz, ptr in sections:
            if va <= rva < va + sz:
                return ptr + (rva - va)
        return -1

    base = rva2off(rsrc_rva)
    if base < 0:
        return None

    def walk_dir(off: int, depth: int = 0) -> dict[int, object]:
        if off < 0 or off + 16 > len(data) or depth > 4:
            return {}
        named_cnt, id_cnt = struct.unpack_from("<HH", data, off + 12)
        out: dict[int, object] = {}
        for i in range(named_cnt + id_cnt):
            eoff = off + 16 + i * 8
            if eoff + 8 > len(data):
                break
            key, val = struct.unpack_from("<II", data, eoff)
            clean_key = key & 0x7FFFFFFF
            if val & 0x80000000:
                out[clean_key] = walk_dir(base + (val & 0x7FFFFFFF), depth + 1)
            elif val + 8 <= len(data) - base:
                drva, dsz = struct.unpack_from("<II", data, base + val)
                out[clean_key] = (rva2off(drva), dsz)
        return out

    tree = walk_dir(base)
    rt_icon = tree.get(3)
    rt_group = tree.get(14)
    if not isinstance(rt_icon, dict) or not isinstance(rt_group, dict):
        return None

    icon_blobs: dict[int, tuple[int, int]] = {}
    for iid, langs in rt_icon.items():
        if isinstance(langs, dict) and langs:
            loc = next(iter(langs.values()))
            if isinstance(loc, tuple):
                icon_blobs[iid] = loc

    candidates: list[tuple[int, int, int, int, int]] = []
    for langs in rt_group.values():
        if not isinstance(langs, dict) or not langs:
            continue
        loc = next(iter(langs.values()))
        if not isinstance(loc, tuple):
            continue
        goff, gsz = loc
        if goff < 0 or goff + 6 > len(data):
            continue
        _rsv, rtype, cnt = struct.unpack_from("<HHH", data, goff)
        if rtype != 1:
            continue
        for i in range(cnt):
            eo = goff + 6 + i * 14
            if eo + 14 > goff + gsz or eo + 14 > len(data):
                break
            bw, bh, _cc, _r, _pl, bpp, _bsz, iid = struct.unpack_from("<BBBBHHIH", data, eo)
            w = bw or 256
            h = bh or 256
            if iid in icon_blobs:
                ioff, isz = icon_blobs[iid]
                if ioff >= 0 and isz >= 16 and ioff + isz <= len(data):
                    candidates.append((bpp, w * h, w, h, iid))

    candidates.sort(key=lambda c: (c[0], c[1]), reverse=True)
    for _bpp, _area, w, h, iid in candidates:
        ioff, isz = icon_blobs[iid]
        blob = data[ioff : ioff + isz]
        if blob[:8] == b"\x89PNG\r\n\x1a\n":
            return blob
        png = _dib32_to_png(blob, w, h)
        if png:
            return png
    return None


def find_game_executable(game_root: Path, preferred: tuple[str, ...]) -> Path | None:
    if not game_root.is_dir():
        return None
    for name in preferred:
        cand = game_root / name
        if cand.is_file():
            return cand
    best: tuple[int, Path] | None = None
    try:
        with os.scandir(game_root) as it:
            for entry in it:
                if not entry.name.lower().endswith(".exe") or not entry.is_file():
                    continue
                low = entry.name.lower()
                if any(tok in low for tok in _SKIP_EXE_RE):
                    continue
                size = entry.stat().st_size
                if best is None or size > best[0]:
                    best = (size, Path(entry.path))
    except OSError:
        return None
    return best[1] if best else None


def ensure_game_icon(game_root: Path, preferred: tuple[str, ...], out_png: Path) -> Path | None:
    """若游戏库尚未缓存官方图标，则从游戏主程序 EXE 提取并写入 data/libraries/<id>/game_icon.png。"""
    if out_png.is_file() and out_png.stat().st_size > 128:
        return out_png
    exe = find_game_executable(game_root, preferred)
    if exe is None:
        return None
    png = extract_exe_icon_png(exe)
    if not png:
        return None
    out_png.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_png.with_suffix(".pending")
    try:
        tmp.write_bytes(png)
        tmp.replace(out_png)
    finally:
        tmp.unlink(missing_ok=True)
    return out_png
