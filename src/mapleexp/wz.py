"""讀取現代 64 位元分包式 MapleStory 正服（如 TWMS V284+）的標準 ``PKG1`` WZ 資料檔。

正服 64 位元客戶端的結構是 ``Data/<類別>/<子類>/<子類>_000.wz`` 加上圖片分包 ``_Canvas/_Canvas_000.wz``，
使用標準無 AES 金鑰的 ``PKG1`` 格式（僅 ASCII/UTF-16 遞增遮罩與版本雜湊偏移）。
回傳的節點樹與 :mod:`mapleexp.wzjs` 相容（向量用 :class:`mapleexp.wzjs.Vector`、``UOL`` 轉為路徑字串），
可以直接交給 :mod:`mapleexp.avatar` 的函式整理動作與特效。
"""

from __future__ import annotations

import mmap
import os
import struct
import zlib
from collections import OrderedDict
from pathlib import Path
from typing import Any

import numpy as np

from .wzjs import Vector

DEFAULT_RETAIL_ROOTS = (
    r"C:\Program Files\gamania Games\MapleStory",
    r"C:\Program Files (x86)\Gamania\MapleStory",
    r"C:\Program Files\Gamania\MapleStory",
    r"D:\Gamania\MapleStory",
    r"D:\MapleStory",
)


def find_retail_data_dir() -> Path | None:
    """找本機正服新楓之谷的 ``Data`` 目錄；優先讀環境變數 ``MAPLEEXP_RETAIL_DIR``。"""
    override = os.environ.get("MAPLEEXP_RETAIL_DIR")
    if override:
        base = Path(override)
        return base if (base / "Character").is_dir() else (base / "Data" if (base / "Data" / "Character").is_dir() else None)
    for root in DEFAULT_RETAIL_ROOTS:
        candidate = Path(root) / "Data"
        if (candidate / "Character").is_dir() and (candidate / "String").is_dir():
            return candidate
    return None


def version_hash(version: int) -> tuple[int, int]:
    """計算 WZ 版本雜湊與 2 位元組校驗碼（``(hash, checksum)``）。"""
    h = 0
    for ch in str(version):
        h = ((h << 5) + ord(ch) + 1) & 0xFFFFFFFF
    checksum = 0xFF ^ ((h >> 24) & 0xFF) ^ ((h >> 16) & 0xFF) ^ ((h >> 8) & 0xFF) ^ (h & 0xFF)
    return h, checksum


def read_wz_int(buf: bytes, pos: int) -> tuple[int, int]:
    v = struct.unpack_from("<b", buf, pos)[0]
    pos += 1
    if v == -128:
        return struct.unpack_from("<i", buf, pos)[0], pos + 4
    return v, pos


def read_wz_long(buf: bytes, pos: int) -> tuple[int, int]:
    v = struct.unpack_from("<b", buf, pos)[0]
    pos += 1
    if v == -128:
        return struct.unpack_from("<q", buf, pos)[0], pos + 8
    return v, pos


def read_wz_str(buf: bytes, pos: int) -> tuple[str, int]:
    v = struct.unpack_from("<b", buf, pos)[0]
    pos += 1
    if v == 0:
        return "", pos
    if v > 0:
        n = v
        if n == 127:
            n = struct.unpack_from("<i", buf, pos)[0]
            pos += 4
        mask = 0xAAAA
        chars = []
        for _ in range(n):
            c = struct.unpack_from("<H", buf, pos)[0] ^ mask
            pos += 2
            mask = (mask + 1) & 0xFFFF
            chars.append(chr(c))
        return "".join(chars), pos
    n = -v
    if n == 128:
        n = struct.unpack_from("<i", buf, pos)[0]
        pos += 4
    mask = 0xAA
    out = bytearray(n)
    for i in range(n):
        out[i] = buf[pos + i] ^ mask
        mask = (mask + 1) & 0xFF
    return out.decode("ascii", errors="replace"), pos + n


def read_str_block(buf: bytes, pos: int, img_off: int = 0) -> tuple[str, int]:
    t = buf[pos]
    pos += 1
    if t in (0x00, 0x73):
        return read_wz_str(buf, pos)
    if t in (0x01, 0x1B):
        off = struct.unpack_from("<i", buf, pos)[0]
        pos += 4
        s, _ = read_wz_str(buf, img_off + off)
        return s, pos
    raise ValueError(f"不認識的字串區塊標記 0x{t:02x} @ 0x{pos - 1:x}")


def decode_offset(enc_off: int, pos_in_file: int, fstart: int, vhash: int) -> int:
    off = (~(pos_in_file - fstart)) & 0xFFFFFFFF
    off = (off * vhash) & 0xFFFFFFFF
    off = (off - 0x581C3F6D) & 0xFFFFFFFF
    rot = off & 0x1F
    off = ((off << rot) | (off >> (32 - rot))) & 0xFFFFFFFF
    off = (off ^ enc_off) & 0xFFFFFFFF
    return (off + fstart * 2) & 0xFFFFFFFF


def detect_version(data_dir: Path) -> tuple[int, int]:
    """從 ``Base/Base_000.wz`` 自動偵測 WZ 版本號與版本雜湊，改版後不用手動改數字。"""
    probe = data_dir / "Base" / "Base_000.wz"
    if not probe.is_file():
        probe = next(data_dir.rglob("*_000.wz"))
    buf = probe.read_bytes()
    if not buf.startswith(b"PKG1"):
        raise ValueError(f"{probe} 不是 PKG1 WZ 檔")
    fstart = struct.unpack_from("<I", buf, 12)[0]
    ver_enc = struct.unpack_from("<H", buf, fstart)[0]

    # 讀出第一個 .img 項目的偏移欄位位置與編碼值
    p = fstart + 2
    cnt, p = read_wz_int(buf, p)
    if cnt <= 0:
        raise ValueError(f"{probe} 沒有目錄項目")
    t = buf[p]
    p += 1
    if t == 2:
        p += 4
    elif t in (3, 4):
        _, p = read_wz_str(buf, p)
    _, p = read_wz_int(buf, p)
    _, p = read_wz_int(buf, p)
    off_pos = p
    enc_off = struct.unpack_from("<I", buf, off_pos)[0]

    for ver in range(1, 2000):
        vhash, csum = version_hash(ver)
        if csum != ver_enc:
            continue
        real_off = decode_offset(enc_off, off_pos, fstart, vhash)
        if fstart < real_off < len(buf) - 12 and buf[real_off] == 0x73:
            s, _ = read_wz_str(buf, real_off + 1)
            if s == "Property":
                return ver, vhash
    raise ValueError(f"無法從 {probe} 偵測 WZ 版本（ver_enc=0x{ver_enc:04x}）")


def list_wz(wz_path: Path, vhash: int, ver_enc: int | None = None) -> dict[str, tuple[int, int]]:
    """列出單一 ``PKG1`` WZ 檔裡所有 ``.img`` 的 ``{相對路徑: (偏移, 長度)}``。"""
    with wz_path.open("rb") as f:
        hdr = f.read(64)
        if not hdr.startswith(b"PKG1"):
            return {}
        fstart = struct.unpack_from("<I", hdr, 12)[0]
        f.seek(fstart)
        # 目錄表一律在檔頭緊接處，讀 8 MB 足夠容納數萬筆 .img
        chunk = f.read(8 * 1024 * 1024)
    if len(chunk) < 4:
        return {}
    pos = 0
    if ver_enc is not None and struct.unpack_from("<H", chunk, 0)[0] == ver_enc:
        pos = 2
    elif ver_enc is None:
        # 嘗試判斷是否有 2 byte 版本校驗碼：下一個位元組若是合理目錄筆數
        pos = 2
    out: dict[str, tuple[int, int]] = {}

    def parse_dir(p: int, prefix: str = "") -> int:
        cnt, p = read_wz_int(chunk, p)
        if not 0 <= cnt <= 300_000:
            return p
        subdirs: list[str] = []
        for _ in range(cnt):
            t = chunk[p]
            p += 1
            if t == 1:
                p += 10
                continue
            if t == 2:
                soff = struct.unpack_from("<I", chunk, p)[0]
                p += 4
                t = chunk[soff]
                name, _ = read_wz_str(chunk, soff + 1)
            elif t in (3, 4):
                name, p = read_wz_str(chunk, p)
            else:
                break
            size, p = read_wz_int(chunk, p)
            _, p = read_wz_int(chunk, p)
            enc_off = struct.unpack_from("<I", chunk, p)[0]
            real_off = decode_offset(enc_off, fstart + p, fstart, vhash)
            p += 4
            full = f"{prefix}{name}"
            if t == 3:
                subdirs.append(full + "/")
            elif t == 4:
                out[full] = (real_off, size)
        for sd in subdirs:
            p = parse_dir(p, sd)
        return p

    parse_dir(pos)
    return out


def _parse_img_ext(buf: bytes | mmap.mmap, p: int, img_off: int = 0) -> tuple[Any, int]:
    etype, p = read_str_block(buf, p, img_off)
    if etype == "Property":
        return _parse_img_props(buf, p + 2, img_off)
    if etype == "Canvas":
        p += 1
        has_props = buf[p]
        p += 1
        props: dict[str, Any] = {}
        if has_props == 1:
            props, p = _parse_img_props(buf, p + 2, img_off)
        w, p = read_wz_int(buf, p)
        h, p = read_wz_int(buf, p)
        fmt1, p = read_wz_int(buf, p)
        fmt2 = buf[p]
        p += 5  # fmt2 (1) + reserved (4)
        data_len = struct.unpack_from("<i", buf, p)[0]
        p += 5  # data_len (4) + 0x00 header byte (1)
        raw_len = max(0, data_len - 1)
        props["_canvas"] = (w, h, fmt1, fmt2, p, raw_len)
        return props, p + raw_len
    if etype == "Shape2D#Vector2D":
        x, p = read_wz_int(buf, p)
        y, p = read_wz_int(buf, p)
        return Vector(float(x), float(y)), p
    if etype == "Shape2D#Convex2D":
        cnt, p = read_wz_int(buf, p)
        items = []
        for _ in range(cnt):
            v, p = _parse_img_ext(buf, p, img_off)
            items.append(v)
        return items, p
    if etype == "UOL":
        s, p = read_str_block(buf, p + 1, img_off)
        return s, p
    if etype == "Sound_DX8":
        dlen, p = read_wz_int(buf, p + 1)
        _, p = read_wz_int(buf, p)
        p += 51
        hlen = buf[p]
        return None, p + 1 + hlen + dlen
    raise ValueError(f"不支援的 WZ 擴充型別 {etype!r} @ 0x{p:x}")


def _parse_img_props(
    buf: bytes | mmap.mmap, p: int, img_off: int = 0, *, root: bool = False, info_only: bool = False
) -> tuple[dict[str, Any], int]:
    cnt, p = read_wz_int(buf, p)
    d: dict[str, Any] = {}
    for _ in range(cnt):
        name, p = read_str_block(buf, p, img_off)
        t = buf[p]
        p += 1
        if t == 0:
            val: Any = None
        elif t in (2, 11):
            val = struct.unpack_from("<h", buf, p)[0]
            p += 2
        elif t in (3, 19):
            val, p = read_wz_int(buf, p)
        elif t == 20:
            val, p = read_wz_long(buf, p)
        elif t == 4:
            ft = buf[p]
            p += 1
            if ft == 0x80:
                val = struct.unpack_from("<f", buf, p)[0]
                p += 4
            else:
                val = 0.0
        elif t == 5:
            val = struct.unpack_from("<d", buf, p)[0]
            p += 8
        elif t == 8:
            val, p = read_str_block(buf, p, img_off)
        elif t == 9:
            elen = struct.unpack_from("<I", buf, p)[0]
            p += 4
            if root and info_only and name != "info":
                val = None
                p += elen
            else:
                val, _ = _parse_img_ext(buf, p, img_off)
                p += elen
        else:
            raise ValueError(f"不支援的 WZ 屬性型別 {t}（{name!r}）@ 0x{p - 1:x}")
        d[name] = val
        if root and info_only and name == "info":
            return d, p
    return d, p


def parse_img(buf: bytes | mmap.mmap, *, info_only: bool = False, img_off: int = 0) -> dict[str, Any]:
    """解析單一 ``.img`` 二進位內容為 Python 字典。

    ``Shape2D#Vector2D`` 轉成 :class:`mapleexp.wzjs.Vector`、``UOL`` 轉成路徑字串、
    ``Canvas`` 轉成屬性字典並加上 ``_canvas = (w, h, fmt1, fmt2, raw_off, raw_len)``。
    """
    etype, p = read_str_block(buf, img_off, img_off)
    if etype != "Property":
        raise ValueError(f"根節點不是 Property：{etype!r}")
    return _parse_img_props(buf, p + 2, img_off, root=True, info_only=info_only)[0]


def index_img_top(buf: bytes | mmap.mmap, img_off: int = 0) -> dict[str, tuple[int, int]]:
    """只掃描 ``.img`` 頂層的子節點位移表 ``{鍵名: (擴充資料起始位置, 長度)}``，不解開子樹。

    適合 200 MB 以上的大檔（如 ``Effect/_Canvas/ItemEff.img``）：搭配 ``mmap`` 與
    :func:`parse_img_entry` 可以零複製、毫秒級按需解析單一道具的子樹。
    """
    etype, p = read_str_block(buf, img_off, img_off)
    if etype != "Property":
        raise ValueError(f"根節點不是 Property：{etype!r}")
    cnt, p = read_wz_int(buf, p + 2)
    index: dict[str, tuple[int, int]] = {}
    for _ in range(cnt):
        name, p = read_str_block(buf, p, img_off)
        t = buf[p]
        p += 1
        if t == 0:
            pass
        elif t in (2, 11):
            p += 2
        elif t in (3, 19):
            _, p = read_wz_int(buf, p)
        elif t == 20:
            _, p = read_wz_long(buf, p)
        elif t == 4:
            ft = buf[p]
            p += 1
            if ft == 0x80:
                p += 4
        elif t == 5:
            p += 8
        elif t == 8:
            _, p = read_str_block(buf, p, img_off)
        elif t == 9:
            elen = struct.unpack_from("<I", buf, p)[0]
            p += 4
            index[name] = (p, elen)
            p += elen
        else:
            raise ValueError(f"不支援的 WZ 屬性型別 {t}（{name!r}）@ 0x{p - 1:x}")
    return index


def parse_img_entry(buf: bytes | mmap.mmap, ext_pos: int, img_off: int = 0) -> Any:
    """配合 :func:`index_img_top` 解析單一頂層子節點。"""
    return _parse_img_ext(buf, ext_pos, img_off)[0]


def _decompress_canvas(raw: bytes) -> bytes:
    """解壓 WZ Canvas 的 zlib 資料流（現代 64 位元 WZ 常省略尾端 Adler32，用 decompressobj 處理）。"""
    dobj = zlib.decompressobj()
    return dobj.decompress(raw) + dobj.flush()


def _decode_dxt_colors(c0: np.ndarray, c1: np.ndarray, bits: np.ndarray, *, four_color_always: bool) -> np.ndarray:
    """把 DXT3/DXT5 的 4×4 RGB565 區塊解成 ``(N, 16, 3)`` uint8 RGB。"""
    r0 = ((c0 >> 11) & 0x1F) * 255 // 31
    g0 = ((c0 >> 5) & 0x3F) * 255 // 63
    b0 = (c0 & 0x1F) * 255 // 31
    r1 = ((c1 >> 11) & 0x1F) * 255 // 31
    g1 = ((c1 >> 5) & 0x3F) * 255 // 63
    b1 = (c1 & 0x1F) * 255 // 31

    if four_color_always:
        r2 = (2 * r0 + r1) // 3
        g2 = (2 * g0 + g1) // 3
        b2 = (2 * b0 + b1) // 3
        r3 = (r0 + 2 * r1) // 3
        g3 = (g0 + 2 * g1) // 3
        b3 = (b0 + 2 * b1) // 3
    else:
        gt = c0 > c1
        r2 = np.where(gt, (2 * r0 + r1) // 3, (r0 + r1) // 2)
        g2 = np.where(gt, (2 * g0 + g1) // 3, (g0 + g1) // 2)
        b2 = np.where(gt, (2 * b0 + b1) // 3, (b0 + b1) // 2)
        r3 = np.where(gt, (r0 + 2 * r1) // 3, 0)
        g3 = np.where(gt, (g0 + 2 * g1) // 3, 0)
        b3 = np.where(gt, (b0 + 2 * b1) // 3, 0)

    pal = np.stack(
        [
            np.stack([r0, g0, b0], axis=-1),
            np.stack([r1, g1, b1], axis=-1),
            np.stack([r2, g2, b2], axis=-1),
            np.stack([r3, g3, b3], axis=-1),
        ],
        axis=1,
    ).astype(np.uint8)  # (N, 4, 3)

    shifts = np.arange(0, 32, 2, dtype=np.uint32)[None, :]
    idx = ((bits[:, None] >> shifts) & 0x3).astype(np.intp)  # (N, 16)
    return pal[np.arange(len(c0))[:, None], idx]  # (N, 16, 3)


def _decode_dxt3(dec: bytes, w: int, h: int) -> np.ndarray:
    bw, bh = (w + 3) // 4, (h + 3) // 4
    blocks = np.frombuffer(dec[: bw * bh * 16], dtype=np.uint8).reshape(-1, 16)
    # 前 8 bytes：16 個 4-bit alpha
    a_bytes = blocks[:, :8]
    a_lo = (a_bytes & 0x0F) * 17
    a_hi = (a_bytes >> 4) * 17
    alpha = np.empty((len(blocks), 16), dtype=np.uint8)
    alpha[:, 0::2] = a_lo
    alpha[:, 1::2] = a_hi
    c0 = blocks[:, 8].astype(np.uint32) | (blocks[:, 9].astype(np.uint32) << 8)
    c1 = blocks[:, 10].astype(np.uint32) | (blocks[:, 11].astype(np.uint32) << 8)
    bits = (
        blocks[:, 12].astype(np.uint32)
        | (blocks[:, 13].astype(np.uint32) << 8)
        | (blocks[:, 14].astype(np.uint32) << 16)
        | (blocks[:, 15].astype(np.uint32) << 24)
    )
    rgb = _decode_dxt_colors(c0, c1, bits, four_color_always=True)
    rgba = np.concatenate([rgb, alpha[:, :, None]], axis=-1)
    return rgba.reshape(bh, bw, 4, 4, 4).transpose(0, 2, 1, 3, 4).reshape(bh * 4, bw * 4, 4)[:h, :w]


def _decode_dxt5(dec: bytes, w: int, h: int) -> np.ndarray:
    bw, bh = (w + 3) // 4, (h + 3) // 4
    blocks = np.frombuffer(dec[: bw * bh * 16], dtype=np.uint8).reshape(-1, 16)
    a0 = blocks[:, 0].astype(np.uint32)
    a1 = blocks[:, 1].astype(np.uint32)
    gt = a0 > a1
    ap = np.empty((len(blocks), 8), dtype=np.uint8)
    ap[:, 0] = a0
    ap[:, 1] = a1
    ap[:, 2] = np.where(gt, (6 * a0 + 1 * a1) // 7, (4 * a0 + 1 * a1) // 5)
    ap[:, 3] = np.where(gt, (5 * a0 + 2 * a1) // 7, (3 * a0 + 2 * a1) // 5)
    ap[:, 4] = np.where(gt, (4 * a0 + 3 * a1) // 7, (2 * a0 + 3 * a1) // 5)
    ap[:, 5] = np.where(gt, (3 * a0 + 4 * a1) // 7, (1 * a0 + 4 * a1) // 5)
    ap[:, 6] = np.where(gt, (2 * a0 + 5 * a1) // 7, 0)
    ap[:, 7] = np.where(gt, (1 * a0 + 6 * a1) // 7, 255)
    abits = np.zeros(len(blocks), dtype=np.uint64)
    for i in range(6):
        abits |= blocks[:, 2 + i].astype(np.uint64) << (8 * i)
    ashifts = np.arange(0, 48, 3, dtype=np.uint64)[None, :]
    aidx = ((abits[:, None] >> ashifts) & 0x7).astype(np.intp)
    alpha = ap[np.arange(len(blocks))[:, None], aidx]

    c0 = blocks[:, 8].astype(np.uint32) | (blocks[:, 9].astype(np.uint32) << 8)
    c1 = blocks[:, 10].astype(np.uint32) | (blocks[:, 11].astype(np.uint32) << 8)
    bits = (
        blocks[:, 12].astype(np.uint32)
        | (blocks[:, 13].astype(np.uint32) << 8)
        | (blocks[:, 14].astype(np.uint32) << 16)
        | (blocks[:, 15].astype(np.uint32) << 24)
    )
    rgb = _decode_dxt_colors(c0, c1, bits, four_color_always=True)
    rgba = np.concatenate([rgb, alpha[:, :, None]], axis=-1)
    return rgba.reshape(bh, bw, 4, 4, 4).transpose(0, 2, 1, 3, 4).reshape(bh * 4, bw * 4, 4)[:h, :w]


def decode_canvas_rgba(buf: bytes | mmap.mmap, canvas_info: tuple[int, int, int, int, int, int]) -> np.ndarray | None:
    """把 WZ ``Canvas`` 解碼成 ``(H, W, 4)`` uint8 RGBA 陣列（只用 numpy，不依賴 Pillow）。"""
    w, h, fmt1, fmt2, raw_off, raw_len = canvas_info
    if w <= 0 or h <= 0 or raw_len <= 0:
        return None
    dec = _decompress_canvas(buf[raw_off : raw_off + raw_len])

    if fmt1 == 2 and fmt2 == 0:
        bgra = np.frombuffer(dec[: w * h * 4], dtype=np.uint8).reshape(h, w, 4)
        return bgra[:, :, [2, 1, 0, 3]].copy()
    if fmt1 == 1 and fmt2 == 0:
        arr = np.frombuffer(dec[: w * h * 2], dtype=np.uint8).reshape(h, w, 2)
        lo, hi = arr[:, :, 0], arr[:, :, 1]
        rgba = np.empty((h, w, 4), dtype=np.uint8)
        rgba[:, :, 0] = (hi & 0x0F) * 17
        rgba[:, :, 1] = (lo >> 4) * 17
        rgba[:, :, 2] = (lo & 0x0F) * 17
        rgba[:, :, 3] = (hi >> 4) * 17
        return rgba
    if fmt1 == 257 and fmt2 == 0:
        u16 = np.frombuffer(dec[: w * h * 2], dtype="<u2").reshape(h, w)
        rgba = np.empty((h, w, 4), dtype=np.uint8)
        rgba[:, :, 0] = (((u16 >> 10) & 0x1F) * 255 // 31).astype(np.uint8)
        rgba[:, :, 1] = (((u16 >> 5) & 0x1F) * 255 // 31).astype(np.uint8)
        rgba[:, :, 2] = ((u16 & 0x1F) * 255 // 31).astype(np.uint8)
        rgba[:, :, 3] = np.where((u16 >> 15) & 1, 255, 0).astype(np.uint8)
        return rgba
    if fmt1 == 513 and fmt2 == 0:
        u16 = np.frombuffer(dec[: w * h * 2], dtype="<u2").reshape(h, w)
        rgba = np.empty((h, w, 4), dtype=np.uint8)
        rgba[:, :, 0] = (((u16 >> 11) & 0x1F) * 255 // 31).astype(np.uint8)
        rgba[:, :, 1] = (((u16 >> 5) & 0x3F) * 255 // 63).astype(np.uint8)
        rgba[:, :, 2] = ((u16 & 0x1F) * 255 // 31).astype(np.uint8)
        rgba[:, :, 3] = 255
        return rgba
    if fmt1 == 517 and fmt2 == 0:
        sw, sh = max(1, w // 16), max(1, h // 16)
        u16 = np.frombuffer(dec[: sw * sh * 2], dtype="<u2").reshape(sh, sw)
        rgba = np.empty((sh, sw, 4), dtype=np.uint8)
        rgba[:, :, 0] = (((u16 >> 11) & 0x1F) * 255 // 31).astype(np.uint8)
        rgba[:, :, 1] = (((u16 >> 5) & 0x3F) * 255 // 63).astype(np.uint8)
        rgba[:, :, 2] = ((u16 & 0x1F) * 255 // 31).astype(np.uint8)
        rgba[:, :, 3] = 255
        return np.repeat(np.repeat(rgba, 16, axis=0), 16, axis=1)[:h, :w]
    if fmt1 == 1026 and fmt2 == 0:
        return _decode_dxt3(dec, w, h)
    if fmt1 == 2050 and fmt2 == 0:
        try:
            import texture2ddecoder

            bgra = np.frombuffer(texture2ddecoder.decode_bc3(dec, w, h), dtype=np.uint8).reshape(h, w, 4)
            return bgra[:, :, [2, 1, 0, 3]].copy()
        except ImportError:
            return _decode_dxt5(dec, w, h)
    if fmt1 in (2306, 4098) and fmt2 == 0:
        import texture2ddecoder

        bgra = np.frombuffer(texture2ddecoder.decode_bc7(dec, w, h), dtype=np.uint8).reshape(h, w, 4)
        return bgra[:, :, [2, 1, 0, 3]].copy()
    raise ValueError(f"不支援的 WZ Canvas 格式：({fmt1}, {fmt2})")


def decode_canvas(buf: bytes | mmap.mmap, canvas_info: tuple[int, int, int, int, int, int]):
    """把 WZ ``Canvas`` 解碼成 Pillow ``RGBA`` 影像。"""
    from PIL import Image

    rgba = decode_canvas_rgba(buf, canvas_info)
    return Image.fromarray(rgba, "RGBA") if rgba is not None else None


def _walk_node(tree: dict[str, Any], path: str) -> Any:
    cur: Any = tree
    for part in path.split("/"):
        if not part:
            continue
        cur = cur.get(part) if isinstance(cur, dict) else None
    return cur


LARGE_IMG_THRESHOLD = 4 * 1024 * 1024  # 超過 4 MB 的 .img 改用共享 mmap + 頂層鍵按需解析


class WzCanvasStore:
    """負責讀取 ``Data`` 目錄下任何 ``.img`` 並透明解析 ``_inlink``／``_outlink`` 的快取容器。

    小於 4 MB 的 ``.img`` 整份解析並快取在 LRU；大檔（如 246 MB 的 ``Effect/_Canvas/ItemEff.img``）
    改用作業系統共享的 ``mmap`` 加上頂層位移表按需解出單一道具子樹，避免多行程記憶體暴增與重複解析。
    """

    def __init__(self, data_dir: Path, vhash: int, ver_enc: int, max_imgs: int = 64) -> None:
        self.data_dir = data_dir
        self.vhash = vhash
        self.ver_enc = ver_enc
        self.max_imgs = max_imgs
        self._dir_index: dict[Path, dict[str, tuple[Path, int, int]]] = {}
        self._img_cache: OrderedDict[tuple[Path, str], tuple[dict[str, Any], bytes]] = OrderedDict()
        self._mmaps: dict[Path, tuple[Any, mmap.mmap]] = {}
        self._top_index: dict[tuple[Path, str], tuple[mmap.mmap, int, dict[str, tuple[int, int]]]] = {}
        self._entry_cache: OrderedDict[tuple[Path, str, str], Any] = OrderedDict()

    def close(self) -> None:
        for f, mm in self._mmaps.values():
            mm.close()
            f.close()
        self._mmaps.clear()
        self._top_index.clear()
        self._entry_cache.clear()
        self._img_cache.clear()

    def __enter__(self) -> WzCanvasStore:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def _get_mmap(self, wz_path: Path) -> mmap.mmap:
        cached = self._mmaps.get(wz_path)
        if cached is not None:
            return cached[1]
        f = wz_path.open("rb")
        mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        self._mmaps[wz_path] = (f, mm)
        return mm

    def _index_folder(self, folder: Path) -> dict[str, tuple[Path, int, int]]:
        if folder not in self._dir_index:
            mapping: dict[str, tuple[Path, int, int]] = {}
            if folder.is_dir():
                for wz_path in sorted(folder.glob("*.wz")):
                    if wz_path.stem == folder.name:
                        continue
                    for name, (off, sz) in list_wz(wz_path, self.vhash, self.ver_enc).items():
                        mapping[name] = (wz_path, off, sz)
            self._dir_index[folder] = mapping
        return self._dir_index[folder]

    def load_img(self, folder: Path, img_name: str) -> tuple[dict[str, Any], bytes] | None:
        key = (folder, img_name)
        if key in self._img_cache:
            self._img_cache.move_to_end(key)
            return self._img_cache[key]
        entry = self._index_folder(folder).get(img_name)
        if entry is None:
            return None
        wz_path, off, sz = entry
        with wz_path.open("rb") as f:
            f.seek(off)
            raw = f.read(sz)
        parsed = (parse_img(raw), raw)
        self._img_cache[key] = parsed
        while len(self._img_cache) > self.max_imgs:
            self._img_cache.popitem(last=False)
        return parsed

    def _load_top_entry(self, folder: Path, img_name: str, top_key: str) -> tuple[Any, mmap.mmap] | None:
        idx_key = (folder, img_name)
        meta = self._top_index.get(idx_key)
        if meta is None:
            entry = self._index_folder(folder).get(img_name)
            if entry is None:
                return None
            wz_path, off, _sz = entry
            mm = self._get_mmap(wz_path)
            meta = (mm, off, index_img_top(mm, off))
            self._top_index[idx_key] = meta
        mm, off, top_map = meta
        loc = top_map.get(top_key)
        if loc is None:
            return None
        ekey = (folder, img_name, top_key)
        if ekey in self._entry_cache:
            self._entry_cache.move_to_end(ekey)
            return self._entry_cache[ekey], mm
        parsed = parse_img_entry(mm, loc[0], off)
        self._entry_cache[ekey] = parsed
        while len(self._entry_cache) > max(self.max_imgs * 2, 128):
            self._entry_cache.popitem(last=False)
        return parsed, mm

    def resolve_canvas(self, tree: dict[str, Any], raw: bytes | mmap.mmap, node_path: str, hops: int = 8):
        """從節點路徑取得真正的 Pillow RGBA 影像（自動跟隨 ``UOL``、``_inlink``、``_outlink``）。"""
        cur_tree: Any = tree
        cur_raw: bytes | mmap.mmap = raw
        cur_path = node_path
        cur_large: tuple[Path, str] | None = None
        for _ in range(hops):
            node = _walk_node(cur_tree, cur_path)
            if isinstance(node, str):
                base_parts = [s for s in cur_path.split("/") if s][:-1]
                for seg in node.split("/"):
                    if seg == "..":
                        if not base_parts:
                            return None
                        base_parts.pop()
                    elif seg:
                        base_parts.append(seg)
                cur_path = "/".join(base_parts)
                continue
            if not isinstance(node, dict):
                return None
            outlink = node.get("_outlink")
            if isinstance(outlink, str) and ".img/" in outlink:
                img_part, sub_path = outlink.split(".img/", 1)
                parts = img_part.split("/")
                folder = self.data_dir.joinpath(*parts[:-1])
                img_name = parts[-1] + ".img"
                entry = self._index_folder(folder).get(img_name)
                if entry is None:
                    return None
                if entry[2] >= LARGE_IMG_THRESHOLD and "/" in sub_path:
                    top_key = sub_path.split("/", 1)[0]
                    loaded_top = self._load_top_entry(folder, img_name, top_key)
                    if loaded_top is None:
                        return None
                    cur_tree, cur_raw, cur_path = {top_key: loaded_top[0]}, loaded_top[1], sub_path
                    cur_large = (folder, img_name)
                    continue
                loaded = self.load_img(folder, img_name)
                if loaded is None:
                    return None
                cur_tree, cur_raw, cur_path = loaded[0], loaded[1], sub_path
                cur_large = None
                continue
            inlink = node.get("_inlink")
            if isinstance(inlink, str) and inlink:
                if cur_large is not None and "/" in inlink:
                    ik = inlink.split("/", 1)[0]
                    if ik not in cur_tree:
                        loaded_in = self._load_top_entry(cur_large[0], cur_large[1], ik)
                        if loaded_in is None:
                            return None
                        cur_tree, cur_raw = {ik: loaded_in[0]}, loaded_in[1]
                cur_path = inlink
                continue
            cinfo = node.get("_canvas")
            if cinfo is None:
                return None
            return decode_canvas(cur_raw, cinfo)
        return None
