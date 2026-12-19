"""maplestory.io 的時裝資料轉成紙娃娃格式（mapleexp.avatar_mio）。"""

from __future__ import annotations

import base64
import unittest

import helpers  # noqa: F401

from mapleexp import avatar_mio

PNG_A = base64.b64encode(b"picture-a").decode()
PNG_B = base64.b64encode(b"picture-b").decode()


def layer(image=PNG_A, x=10, y=20, position="cap", **points):
    return {"image": image, "origin": {"x": x, "y": y, "isEmpty": False}, "position": position,
            "mapOffset": {k: {"x": v[0], "y": v[1], "isEmpty": v == (0, 0)} for k, v in points.items()}}


def book(*frames):
    return {"frames": [{"effects": f} for f in frames]}


class ConvertTest(unittest.TestCase):
    def test_same_picture_in_several_frames_is_stored_once(self):
        item = {"equipGroup": "Cap", "frameBooks": {
            "stand1": book({"cap": layer(brow=(1, 2))}, {"cap": layer(brow=(1, 2))}),
            "walk1": book({"cap": layer(PNG_B, brow=(1, 2))}),
        }}
        data, parts = avatar_mio.convert(item)
        self.assertEqual(data["a"], {"stand1": [[0], [0]], "walk1": [[1]]})
        self.assertEqual(len(parts.rows), 2)
        self.assertEqual(parts.rows[0]["png"], b"picture-a")
        self.assertEqual(parts.rows[0]["origin"], [10, 20])

    def test_zero_points_are_kept(self):
        item = {"equipGroup": "Hair", "frameBooks": {"stand1": book({"hair": layer(position="hair", brow=(0, 0))})}}
        _, parts = avatar_mio.convert(item)
        self.assertEqual(parts.rows[0]["map"], {"brow": [0, 0]})

    def test_layers_without_a_picture_are_skipped(self):
        empty = {"origin": {"x": 0, "y": 0, "isEmpty": True}}
        item = {"equipGroup": "Hair", "frameBooks": {"stand1": book({"hair": layer(position="hair"), "hairShade": empty})}}
        data, parts = avatar_mio.convert(item)
        self.assertEqual(data["a"], {"stand1": [[0]]})

    def test_unknown_layer_goes_on_top_and_typos_are_cleaned(self):
        item = {"equipGroup": "Cape", "frameBooks": {"stand1": book({"a": layer(position="Cape"), "b": layer(PNG_B, position="mystery")})}}
        _, parts = avatar_mio.convert(item)
        self.assertEqual([r["z"] for r in parts.rows], ["cape", "characterEnd"])

    def test_items_with_only_default_become_one_frame(self):
        item = {"equipGroup": "Accessory", "frameBooks": {"default": book({"a": layer(position="accessoryFace")}, {"a": layer(PNG_B)})}}
        data, _ = avatar_mio.convert(item)
        self.assertEqual(data["a"], {"default": [[0]]})

    def test_face_uses_default_even_with_expressions(self):
        item = {"equipGroup": "Face", "frameBooks": {"default": book({"face": layer(position="face")}), "blink": book({"face": layer(PNG_B)})}}
        data, parts = avatar_mio.convert(item)
        self.assertEqual(data["a"], {"default": [[0]]})
        self.assertEqual(len(parts.rows), 1)

    def test_weapons_nest_under_their_type(self):
        item = {"equipGroup": "Weapon", "frameBooks": {},
                "frameBooksPerWeaponType": {"33": {"stand1": book({"weapon": layer(position="weapon", hand=(3, 4))})},
                                            "30": {"stand1": book({"weapon": layer(PNG_B, position="weapon")})}}}
        data, _ = avatar_mio.convert(item)
        self.assertEqual(list(data["w"]), ["30", "33"])
        self.assertEqual(data["w"], {"30": {"stand1": [[0]]}, "33": {"stand1": [[1]]}})

    def test_weapon_types_this_game_lacks_are_dropped(self):
        item = {"equipGroup": "Weapon", "frameBooks": {},
                "frameBooksPerWeaponType": {"30": {"stand1": book({"weapon": layer(position="weapon")})},
                                            "52": {"stand1": book({"weapon": layer(PNG_B, position="weapon")})}}}
        data, parts = avatar_mio.convert(item)
        self.assertEqual(list(data["w"]), ["30"])
        self.assertEqual(len(parts.rows), 1)                # 52 的圖也不存
        only_new = {"equipGroup": "Weapon", "frameBooks": {}, "frameBooksPerWeaponType": {"52": {"stand1": book({"weapon": layer()})}}}
        self.assertIsNone(avatar_mio.convert(only_new))

    def test_nothing_to_draw_gives_none(self):
        self.assertIsNone(avatar_mio.convert({"equipGroup": "Cap", "frameBooks": {}}))

    def test_blank_means_every_picture_is_tiny(self):
        self.assertTrue(avatar_mio.is_blank([(1, 1), (2, 1)]))
        self.assertFalse(avatar_mio.is_blank([(1, 1), (30, 40)]))

    def test_vslot_joins_the_slots(self):
        self.assertEqual(avatar_mio.vslot({"metaInfo": {"vslots": ["Cp", "H1", "H5"]}}), "CpH1H5")
        self.assertIsNone(avatar_mio.vslot({"metaInfo": {}}))

    def test_weapons_borrow_through_the_link_table(self):
        types, art = avatar_mio.weapon_entry(["30", "33"], {"31": 30, "33": 30, "43": 30})
        self.assertEqual(types, [30, 31, 33, 43])
        self.assertEqual(art, {"31": 30, "43": 30})


class FaceNameTest(unittest.TestCase):
    def test_color_words_come_off(self):
        self.assertEqual(avatar_mio.face_style_name("黑色很搶眼臉型"), "很搶眼臉型")
        self.assertEqual(avatar_mio.face_style_name("朦朧眼神整形(黑色瞳)"), "朦朧眼神整形")
        self.assertEqual(avatar_mio.face_style_name("黑眼圈整型（藍色眼）"), "黑眼圈整型")
        self.assertEqual(avatar_mio.face_style_name("華麗機器人安柏"), "華麗機器人安柏")


class MergeStylesTest(unittest.TestCase):
    def test_new_colors_join_their_style_and_new_styles_go_last(self):
        styles = [{"n": "基本冒險造型", "c": {"0": 30000, "2": 30002}, "ic": 0}]
        added, fresh = avatar_mio.merge_styles(styles, {30001: "x", 30002: "y", 30105: "羽翼造型", 30107: "z"},
                                               lambda i: i // 10, lambda i: i % 10)
        self.assertEqual(styles[0]["c"], {"0": 30000, "1": 30001, "2": 30002})     # 舊的顏色不動、照顏色排
        self.assertEqual(added, [(0, 30001)])
        self.assertEqual(styles[1], {"n": "羽翼造型", "c": {"5": 30105, "7": 30107}, "ic": None})
        self.assertEqual(fresh, [(1, 30105), (1, 30107)])


if __name__ == "__main__":
    unittest.main()
