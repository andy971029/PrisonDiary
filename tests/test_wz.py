"""正服 64 位元分包 WZ 讀取器（mapleexp.wz）的單元測試。"""

from __future__ import annotations

import struct
import unittest
import zlib

import helpers  # noqa: F401

from mapleexp import wz
from mapleexp.wzjs import Vector


def _encode_ascii(text: str) -> bytes:
    raw = text.encode("ascii")
    out = bytearray([(-len(raw)) & 0xFF])
    mask = 0xAA
    for b in raw:
        out.append(b ^ mask)
        mask = (mask + 1) & 0xFF
    return bytes(out)


def _encode_utf16(text: str) -> bytes:
    out = bytearray([len(text)])
    mask = 0xAAAA
    for ch in text:
        out.extend(struct.pack("<H", ord(ch) ^ mask))
        mask = (mask + 1) & 0xFFFF
    return bytes(out)


def _prop_entry(name: str, ptype: int, payload: bytes) -> bytes:
    return bytes([0x00]) + _encode_ascii(name) + bytes([ptype]) + payload


class WzPrimitivesTest(unittest.TestCase):
    def test_version_hash_for_v284(self):
        vhash, checksum = wz.version_hash(284)
        self.assertEqual(vhash, 0x0000D355)
        self.assertEqual(checksum, 0x0079)

    def test_reads_ascii_and_unicode_strings(self):
        a = _encode_ascii("smap.img")
        self.assertEqual(wz.read_wz_str(a, 0), ("smap.img", len(a)))
        u = _encode_utf16("蘿米髮型")
        self.assertEqual(wz.read_wz_str(u, 0), ("蘿米髮型", len(u)))

    def test_parse_img_property_vector_uol_and_canvas(self):
        # 構造一個包含 int、str、Vector2D、UOL、Canvas 的迷你 .img
        vec_body = bytes([0x73]) + _encode_ascii("Shape2D#Vector2D") + bytes([10, (-5) & 0xFF])
        uol_body = bytes([0x73]) + _encode_ascii("UOL") + bytes([0x00, 0x00]) + _encode_ascii("../default/hair")
        px = zlib.compress(bytes([0x10, 0x20, 0x30, 0xFF]))  # 1x1 BGRA8888
        # Canvas: 0x00, has_props=0, w=1, h=1, fmt1=2, fmt2=0, reserved(4), dlen(4)=len(px)+1, 0x00, px
        cvs_body = (
            bytes([0x73]) + _encode_ascii("Canvas") + bytes([0x00, 0x00, 1, 1, 2, 0])
            + struct.pack("<II", 0, len(px) + 1) + bytes([0x00]) + px
        )
        props = (
            bytes([5])
            + _prop_entry("cash", 3, bytes([1]))
            + _prop_entry("vslot", 8, bytes([0x00]) + _encode_ascii("CpH1"))
            + _prop_entry("origin", 9, struct.pack("<I", len(vec_body)) + vec_body)
            + _prop_entry("link", 9, struct.pack("<I", len(uol_body)) + uol_body)
            + _prop_entry("pic", 9, struct.pack("<I", len(cvs_body)) + cvs_body)
        )
        img = bytes([0x73]) + _encode_ascii("Property") + bytes([0x00, 0x00]) + props
        parsed = wz.parse_img(img)
        self.assertEqual(parsed["cash"], 1)
        self.assertEqual(parsed["vslot"], "CpH1")
        self.assertEqual(parsed["origin"], Vector(10.0, -5.0))
        self.assertEqual(parsed["link"], "../default/hair")
        rgba = wz.decode_canvas_rgba(img, parsed["pic"]["_canvas"])
        self.assertEqual(rgba.shape, (1, 1, 4))
        self.assertEqual(tuple(int(v) for v in rgba[0, 0]), (0x30, 0x20, 0x10, 0xFF))

    def test_decode_bgra4444_rgb565_dxt3_and_dxt5(self):
        # BGRA4444: 1 pixel B=0xF, G=0x0, R=0xA, A=0xF -> lo=0x0F, hi=0xFA -> RGBA=(0xAA, 0x00, 0xFF, 0xFF)
        z4444 = zlib.compress(bytes([0x0F, 0xFA]))
        im1 = wz.decode_canvas_rgba(z4444, (1, 1, 1, 0, 0, len(z4444)))
        self.assertEqual(tuple(int(v) for v in im1[0, 0]), (0xAA, 0x00, 0xFF, 0xFF))

        # RGB565: pure red (0xF800)
        z565 = zlib.compress(struct.pack("<H", 0xF800))
        im2 = wz.decode_canvas_rgba(z565, (1, 1, 513, 0, 0, len(z565)))
        self.assertEqual(tuple(int(v) for v in im2[0, 0]), (255, 0, 0, 255))

        # DXT3 4x4 block: alpha=0xFF, c0=pure green (0x07E0), c1=0, idx=all 0
        block3 = bytes([0xFF] * 8) + struct.pack("<HHI", 0x07E0, 0x0000, 0)
        z3 = zlib.compress(block3)
        im3 = wz.decode_canvas_rgba(z3, (4, 4, 1026, 0, 0, len(z3)))
        self.assertEqual(im3.shape, (4, 4, 4))
        self.assertEqual(tuple(int(v) for v in im3[0, 0]), (0, 255, 0, 255))

        # DXT5 4x4 block: a0=200, a1=100, abits=0 (use a0=200), c0=pure blue (0x001F), c1=0, idx=all 0
        block5 = bytes([200, 100, 0, 0, 0, 0, 0, 0]) + struct.pack("<HHI", 0x001F, 0x0000, 0)
        z5 = zlib.compress(block5)
        im5 = wz.decode_canvas_rgba(z5, (4, 4, 2050, 0, 0, len(z5)))
        self.assertEqual(im5.shape, (4, 4, 4))
        self.assertEqual(tuple(int(v) for v in im5[0, 0]), (0, 0, 255, 200))

    def test_index_img_top_and_parse_img_entry_with_offset(self):
        # 驗證大檔（含 img_off 位移）按需只解單一頂層鍵，結果與整份 parse_img 相同
        vec_a = bytes([0x73]) + _encode_ascii("Shape2D#Vector2D") + bytes([3, 4])
        vec_b = bytes([0x73]) + _encode_ascii("Shape2D#Vector2D") + bytes([7, 8])
        props = (
            bytes([3])
            + _prop_entry("skip_int", 3, bytes([9]))
            + _prop_entry("itemA", 9, struct.pack("<I", len(vec_a)) + vec_a)
            + _prop_entry("itemB", 9, struct.pack("<I", len(vec_b)) + vec_b)
        )
        img = bytes([0x73]) + _encode_ascii("Property") + bytes([0x00, 0x00]) + props
        padded = b"\x00" * 17 + img
        top = wz.index_img_top(padded, img_off=17)
        self.assertEqual(set(top), {"itemA", "itemB"})
        self.assertEqual(wz.parse_img_entry(padded, top["itemB"][0], img_off=17), Vector(7.0, 8.0))
        self.assertEqual(wz.parse_img(padded, img_off=17)["itemA"], Vector(3.0, 4.0))


if __name__ == "__main__":
    unittest.main()
