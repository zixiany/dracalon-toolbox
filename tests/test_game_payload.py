# -*- coding: utf-8 -*-
"""游戏 payload / 校验测试（新版接口：游戏、桌游、MOD）。"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import dracalon_game as dg  # noqa: E402


def base_game(**kw):
    game = {
        "name": "云海龙行",
        "intro": "玩家扮演幼龙穿梭浮空群岛的独立冒险游戏，飞行手感流畅。",
        "developers": ["星砾工坊"],
        "publishers": ["星砾工坊"],
        "release_date_text": "2025-12",
        "platforms": ["windows", "switch"],
        "store_url": "https://store.steampowered.com/app/990248/",
        "cover": "https://cdn.example.com/cover.jpg",
        "screenshots": [
            "https://cdn.example.com/1.jpg",
            {"url": "https://cdn.example.com/2.jpg", "caption": "飞行"},
        ],
        "social_links": [
            {"name": "Discord", "url": "https://discord.gg/example"},
            {"name": "访问网站", "url": "https://example.com"},
        ],
    }
    game.update(kw)
    return game


class PayloadTests(unittest.TestCase):
    def test_digital_defaults(self):
        p = dg.build_payload(base_game(), {}, max_screenshots=6)
        self.assertEqual(p["kind"], "digital")
        self.assertEqual(p["game_name"], "云海龙行")
        self.assertIn("platforms", p)
        self.assertEqual(p["authorization_type"], 3)
        self.assertEqual(p["authorization_confirmed"], 1)
        self.assertTrue(any(l["type"] == "steam" for l in p["external_links"]))
        self.assertTrue(any(l["type"] == "discord" for l in p["external_links"]))
        self.assertEqual(len(p["screenshots"]), 2)
        self.assertEqual(p["screenshots"][1]["caption"], "飞行")
        self.assertEqual(p["developer"], "星砾工坊")
        self.assertEqual(p["release_date_text"], "2025-12")
        self.assertEqual(dg.validate(p), [])

    def test_mod_requires_host_and_allows_no_platforms(self):
        game = base_game(platforms=[])
        p = dg.build_payload(game, {}, kind="mod", host_game_name="烬翼编年史",
                             links=[{"type": "nexusmods", "url": "https://www.nexusmods.com/x/1"}])
        self.assertEqual(p["kind"], "mod")
        self.assertEqual(p["host_game_name"], "烬翼编年史")
        self.assertNotIn("platforms", p)
        self.assertEqual(dg.validate(p), [])

    def test_mod_without_host_fails(self):
        p = dg.build_payload(base_game(), {}, kind="mod",
                             links=[{"type": "nexusmods", "url": "https://www.nexusmods.com/x/1"}])
        errors = dg.validate(p)
        self.assertTrue(any("所属游戏" in e for e in errors))

    def test_digital_without_platforms_falls_back_to_windows(self):
        p = dg.build_payload(base_game(platforms=[]), {}, kind="digital")
        self.assertEqual(p["platforms"], ["windows"])

    def test_tabletop(self):
        p = dg.build_payload(base_game(platforms=["tabletop"]), {}, kind="tabletop")
        self.assertEqual(p["kind"], "tabletop")
        self.assertEqual(p["platforms"], ["tabletop"])
        self.assertEqual(dg.validate(p), [])

    def test_relative_cover_and_screenshots(self):
        p = dg.build_payload(base_game(cover="/uploads/a.jpg",
                                       screenshots=["/uploads/s1.jpg"]), {})
        self.assertEqual(p["cover"], "/uploads/a.jpg")
        self.assertEqual(p["screenshots"][0]["url"], "/uploads/s1.jpg")
        self.assertEqual(dg.validate(p), [])

    def test_bad_cover_rejected(self):
        p = dg.build_payload(base_game(cover="ftp://x/a.jpg"), {})
        self.assertNotIn("cover", p)
        p["cover"] = "not-a-url"
        self.assertTrue(any("封面" in e for e in dg.validate(p)))

    def test_genre_tag_caps_and_strings(self):
        p = dg.build_payload(base_game(), {}, genre_ids=[1, "2", 3, 4, 5, 6],
                             tag_ids=[str(i) for i in range(30)])
        self.assertEqual(p["genre_ids"], ["1", "2", "3", "4", "5"])
        self.assertEqual(len(p["tag_ids"]), 20)
        self.assertTrue(all(isinstance(t, str) for t in p["tag_ids"]))

    def test_intro_length_after_html_strip(self):
        p = dg.build_payload(base_game(intro="<b>一二三四五六七八九十</b>"), {})
        self.assertEqual(dg.validate(p), [])
        p["intro"] = "<b>短</b>"
        self.assertTrue(any("10–5000" in e for e in dg.validate(p)))

    def test_link_rules(self):
        p = dg.build_payload(base_game(store_url=""), {},
                             links=[{"type": "bilibili", "url": "https://b.example/1"}])
        errors = dg.validate(p)
        self.assertTrue(any("获取途径" in e for e in errors))
        many = [{"type": "bilibili", "url": f"https://b.example/{i}"} for i in range(7)]
        p = dg.build_payload(base_game(), {}, links=many)
        self.assertLessEqual(len(p["external_links"]), 6)
        bad = dict(p)
        bad["external_links"] = many
        self.assertTrue(any("最多 6 条" in e for e in dg.validate(bad)))

    def test_kind_alias_falls_back_to_digital(self):
        self.assertEqual(dg.normalize_kind("MOD"), "mod")
        self.assertEqual(dg.normalize_kind("unknown"), "digital")
        self.assertEqual(dg.normalize_kind(None), "digital")

    def test_image_url_helper(self):
        self.assertTrue(dg.is_valid_image_url("https://a/b.jpg"))
        self.assertTrue(dg.is_valid_image_url("/uploads/b.jpg"))
        self.assertFalse(dg.is_valid_image_url("//cdn/b.jpg"))
        self.assertFalse(dg.is_valid_image_url("javascript:alert(1)"))


if __name__ == "__main__":
    unittest.main()