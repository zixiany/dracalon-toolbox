# -*- coding: utf-8 -*-
"""Steam 创意工坊（MOD）解析、名称别名、别名查重测试（全部离线）。"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import dracalon_game as dg  # noqa: E402
import dracalon_lookup as lk  # noqa: E402
import steam_game as sg  # noqa: E402

FIXTURE = Path(ROOT) / "tests" / "fixtures" / "workshop.html"


class WorkshopParseTests(unittest.TestCase):
    def test_is_and_parse_id(self):
        self.assertTrue(sg.is_workshop_url(
            "https://steamcommunity.com/sharedfiles/filedetails/?id=3362756221"))
        self.assertTrue(sg.is_workshop_url(
            "https://steamcommunity.com/workshop/filedetails/?id=1"))
        self.assertFalse(sg.is_workshop_url(
            "https://store.steampowered.com/app/3966510/"))
        self.assertEqual(sg.parse_workshop_id(
            "https://steamcommunity.com/sharedfiles/filedetails/?id=3362756221"), "3362756221")
        self.assertEqual(sg.parse_workshop_id("3362756221"), "3362756221")
        with self.assertRaises(sg.SteamError):
            sg.parse_workshop_id("not-an-id")

    def test_name_variants(self):
        variants = sg.name_variants("Angels with Scaly Wings™ / 鱗羽の天使")
        self.assertIn("Angels with Scaly Wings / 鱗羽の天使", variants)
        self.assertIn("Angels with Scaly Wings", variants)
        self.assertIn("鱗羽の天使", variants)
        self.assertEqual(sg.name_variants(""), [])

    def test_parse_workshop_html(self):
        html = FIXTURE.read_text(encoding="utf-8")
        game = sg.parse_workshop_html(html, item_id="3362756221")
        self.assertEqual(game["source_type"], "workshop")
        self.assertEqual(game["kind"], "mod")
        self.assertEqual(game["name"], "Animated Dragon Portrait")
        self.assertEqual(game["host_game_name"], "Stellaris")
        self.assertEqual(game["host_appid"], "281990")
        self.assertEqual(game["host_store_url"], "https://store.steampowered.com/app/281990/")
        self.assertEqual(game["workshop_id"], "3362756221")
        self.assertEqual(game["authors"], ["Ever Universe"])
        self.assertEqual(game["tags"], ["Gameplay", "Species"])
        self.assertTrue(game["cover"].startswith("https://images.steamusercontent.com/"))
        self.assertNotIn("inline.png", game["intro"])  # 简介里的图片被剥掉
        self.assertIn("Dragon Empire", game["intro"])

    def test_load_game_local_workshop(self):
        game = sg.load_game(str(FIXTURE))
        self.assertEqual(game["source_type"], "workshop")
        self.assertEqual(game["screenshots_total"], 0)

    def test_build_payload_from_workshop(self):
        game = sg.parse_workshop_html(FIXTURE.read_text(encoding="utf-8"), item_id="3362756221")
        payload = dg.build_payload(game, {}, kind="mod",
                                   host_game_name=game["host_game_name"], max_screenshots=8)
        self.assertEqual(payload["kind"], "mod")
        self.assertEqual(payload["host_game_name"], "Stellaris")
        types = [l["type"] for l in payload["external_links"]]
        self.assertIn("steam_workshop", types)
        self.assertIn("steam", types)
        self.assertEqual(dg.validate(payload), [])


class AliasMatchTests(unittest.TestCase):
    def setUp(self):
        self._orig_index = lk.game_index
        self._orig_search = lk.search_game_records
        self._orig_detail = lk._game_detail_info
        lk.game_index = lambda cfg=None, force=False, progress=None, **kw: ([], "site")
        self.card = {
            "title": "鳞翼天使", "name": "", "i18n_title": "鳞翼天使",
            "slug": "angels-with-scaly-wings",
            "url": "https://www.dracalon.com/games/angels-with-scaly-wings",
            "kind": "digital", "host": "", "developer": "", "genre": "冒险", "source": "site",
        }

    def tearDown(self):
        lk.game_index = self._orig_index
        lk.search_game_records = self._orig_search
        lk._game_detail_info = self._orig_detail

    def test_alias_appid_confirms_duplicate(self):
        def fake_search(keyword, cfg=None):
            return [self.card] if keyword == "Angels with Scaly Wings" else []
        lk.search_game_records = fake_search
        lk._game_detail_info = lambda slug, cfg=None: {
            "title": "鳞翼天使", "url": self.card["url"],
            "appids": {"571880"}, "workshop_ids": set(), "channel": "site",
        }
        res = lk.find_game_matches(
            "Angels with Scaly Wings™ / 鱗羽の天使", kind="digital",
            aliases=sg.name_variants("Angels with Scaly Wings™ / 鱗羽の天使"),
            app_id="571880",
        )
        self.assertEqual(res["level"], "duplicate")
        self.assertEqual(res["matches"][0]["reason"], "别名匹配：Steam appid 一致")

    def test_alias_without_matching_id_is_possible(self):
        lk.search_game_records = lambda keyword, cfg=None: [self.card]
        lk._game_detail_info = lambda slug, cfg=None: {
            "title": "鳞翼天使", "url": self.card["url"],
            "appids": {"571880"}, "workshop_ids": set(), "channel": "site",
        }
        res = lk.find_game_matches(
            "Angels with Scaly Wings™ / 鱗羽の天使", kind="digital",
            aliases=sg.name_variants("Angels with Scaly Wings™ / 鱗羽の天使"),
            app_id="999999",
        )
        self.assertEqual(res["level"], "possible")
        self.assertEqual(res["matches"][0]["reason"], "站内搜索命中，但未确认同一作品")

    def test_alias_workshop_id_confirms_mod(self):
        mod_card = dict(self.card, title="某个汉化MOD名", slug="some-mod",
                        url="https://www.dracalon.com/games/some-mod", kind="mod", host="Stellaris")
        lk.search_game_records = lambda keyword, cfg=None: [mod_card]
        lk._game_detail_info = lambda slug, cfg=None: {
            "title": "某个汉化MOD名", "url": mod_card["url"],
            "appids": set(), "workshop_ids": {"3362756221"}, "channel": "site",
        }
        res = lk.find_game_matches(
            "Animated Dragon Portrait", kind="mod", host="Stellaris",
            aliases=sg.name_variants("Animated Dragon Portrait"),
            workshop_id="3362756221",
        )
        self.assertEqual(res["level"], "duplicate")
        self.assertEqual(res["matches"][0]["reason"], "别名匹配：创意工坊 id 一致")


if __name__ == "__main__":
    unittest.main()