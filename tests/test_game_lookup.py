# -*- coding: utf-8 -*-
"""游戏站内查重测试：卡片解析、API 全量索引、匹配判定。"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import dracalon_lookup as lk  # noqa: E402

FIXTURE = """
<html><body>
<article class="dra-game-card">
  <div class="dra-game-card__cover"><img src="x"></div>
  <div class="dra-game-card__body">
    <h3 class="dra-game-card__title"><a href="/games/long-zhi-sheng-cun">龙之生存</a></h3>
    <div class="dra-game-card__metarow">
      <p class="dra-game-card__meta"><span class="dra-game-card__modtag">MOD</span>
      <span class="dra-game-card__metatext">Minecraft</span></p>
    </div>
  </div>
</article>
<article class="dra-game-card">
  <div class="dra-game-card__cover"><img src="y"></div>
  <div class="dra-game-card__body">
    <h3 class="dra-game-card__title"><a href="/games/long-yan-zhi-xia">龙焰之下</a></h3>
    <div class="dra-game-card__metarow">
      <p class="dra-game-card__meta">Roguelike</p>
    </div>
  </div>
</article>
</body></html>
"""


def fake_index():
    return [
        {"title": "龙焰之下", "name": "Dragon Flame", "i18n_title": "龙焰之下",
         "slug": "long-yan-zhi-xia", "url": "https://www.dracalon.com/games/long-yan-zhi-xia",
         "kind": "digital", "host": "", "developer": "某工作室", "source": "api"},
        {"title": "龙之生存", "name": "Dragon Survival", "i18n_title": "龙之生存",
         "slug": "long-zhi-sheng-cun", "url": "https://www.dracalon.com/games/long-zhi-sheng-cun",
         "kind": "mod", "host": "Minecraft", "developer": "龙迷", "source": "api"},
        {"title": "云海龙行", "name": "Cloudsea Sojourn", "i18n_title": "云海龙行",
         "slug": "cloudsea", "url": "https://www.dracalon.com/games/cloudsea",
         "kind": "digital", "host": "", "developer": "星砾工坊", "source": "api"},
    ]


class CardParseTests(unittest.TestCase):
    def test_parse_cards(self):
        cards = lk._parse_game_cards(FIXTURE)
        self.assertEqual(len(cards), 2)
        self.assertEqual(cards[0]["title"], "龙之生存")
        self.assertEqual(cards[0]["kind"], "mod")
        self.assertEqual(cards[0]["host"], "Minecraft")
        self.assertEqual(cards[0]["url"], "https://www.dracalon.com/games/long-zhi-sheng-cun")
        self.assertEqual(cards[1]["kind"], "digital")


class MatchTests(unittest.TestCase):
    def setUp(self):
        self._orig = lk.game_index
        lk.game_index = lambda cfg=None, force=False, progress=None, **kw: (fake_index(), "api")
        self._orig_search = lk.search_game_records
        lk.search_game_records = lambda keyword, cfg=None: []

    def tearDown(self):
        lk.game_index = self._orig
        lk.search_game_records = self._orig_search

    def test_exact_digital(self):
        res = lk.find_game_matches("龙焰之下", kind="digital")
        self.assertEqual(res["level"], "duplicate")
        self.assertEqual(res["matches"][0]["slug"], "long-yan-zhi-xia")

    def test_exact_mod_with_host(self):
        res = lk.find_game_matches("龙之生存", kind="mod", host="Minecraft")
        self.assertEqual(res["level"], "duplicate")
        self.assertEqual(res["matches"][0]["kind"], "mod")

    def test_original_name_match(self):
        res = lk.find_game_matches("Cloudsea Sojourn", kind="digital")
        self.assertEqual(res["level"], "duplicate")

    def test_partial_name_possible(self):
        res = lk.find_game_matches("龙焰", kind="digital")
        self.assertEqual(res["level"], "possible")

    def test_mod_host_mismatch_possible(self):
        res = lk.find_game_matches("龙之生存", kind="mod", host="泰拉瑞亚")
        self.assertEqual(res["level"], "possible")
        self.assertEqual(res["matches"][0]["reason"], "同名但所属游戏不同")

    def test_kind_mismatch_possible(self):
        res = lk.find_game_matches("龙之生存", kind="digital")
        self.assertEqual(res["level"], "possible")

    def test_none(self):
        res = lk.find_game_matches("完全无关的游戏名", kind="digital")
        self.assertEqual(res["level"], "none")

    def test_empty_name(self):
        res = lk.find_game_matches("  ")
        self.assertEqual(res["level"], "none")


class ApiIndexTests(unittest.TestCase):
    def test_pagination(self):
        pages = {
            1: {"code": 1, "data": {"total": 2, "items": [
                {"slug": "a", "name": "Alpha", "kind": "digital",
                 "i18n": {"title": "阿尔法"}, "developer": "Dev", "genres": [{"name": "动作"}]},
            ]}},
            2: {"code": 1, "data": {"total": 2, "items": [
                {"slug": "b", "name": "Beta", "kind": "mod", "host_game_name": "Alpha",
                 "i18n": {"title": "贝塔"}, "developer": "Dev"},
            ]}},
        }
        import dracalon_upload

        orig = dracalon_upload.call_api
        calls = []

        def fake_call(cfg, method, path, query=None, body=None, retries=2):
            calls.append((path, dict(query or {})))
            return 200, pages[int((query or {}).get("page", 1))]

        dracalon_upload.call_api = fake_call
        try:
            items = lk._api_game_index({"access_key": "ak", "access_key_secret": "sk"})
        finally:
            dracalon_upload.call_api = orig
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["title"], "阿尔法")
        self.assertEqual(items[0]["genre"], "动作")
        self.assertEqual(items[1]["host"], "Alpha")
        self.assertEqual(calls[0][0], "/v1/game/list")
        self.assertEqual(calls[0][1]["page_size"], 48)


if __name__ == "__main__":
    unittest.main()