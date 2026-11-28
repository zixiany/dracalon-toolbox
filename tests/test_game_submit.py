# -*- coding: utf-8 -*-
"""游戏提交 / 账本 / 错误状态测试（全部使用假 call_api，不联网）。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import dracalon_game as dg  # noqa: E402

TMP = Path(ROOT) / "work" / "tmp"
TMP.mkdir(parents=True, exist_ok=True)


def sample():
    game = {
        "name": "苍鳞羽翼外观扩展包",
        "intro": "为龙族角色补充多套双翼动作与鳞片配色的社区模组，内容均为公开宣传素材。",
        "developers": ["鳞羽工坊"],
        "publishers": [],
        "platforms": [],
        "screenshots": [],
        "store_url": "",
        "social_links": [{"name": "Nexus Mods", "url": "https://www.nexusmods.com/emberwing/10001"}],
    }
    return game


class SubmitTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=str(TMP))
        self.cfg = {
            "access_key": "ak",
            "access_key_secret": "sk",
            "game_state_file": str(Path(self.dir) / "ledger.jsonl"),
        }
        self.payload = dg.build_payload(sample(), self.cfg, kind="mod", host_game_name="烬翼编年史")

    def tearDown(self):
        for p in Path(self.dir).rglob("*"):
            if p.is_file():
                p.unlink()
        Path(self.dir).rmdir()

    def test_payload_is_valid(self):
        self.assertEqual(dg.validate(self.payload), [])

    def test_submit_success_and_ledger(self):
        with patch.object(dg, "call_api", return_value=(
                200, {"code": 1, "msg": "Submit success", "data": {"request_id": "rid-1"}})):
            res = dg.submit_payload(self.payload, self.cfg)
        self.assertTrue(res["ok"])
        self.assertEqual(res["state"], "submitted")
        lines = Path(self.cfg["game_state_file"]).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        rec = json.loads(lines[0])
        self.assertEqual(rec["kind"], "mod")
        self.assertEqual(rec["host_game_name"], "烬翼编年史")
        self.assertEqual(rec["get_links"], ["https://www.nexusmods.com/emberwing/10001"])
        self.assertTrue(rec["date"])

    def test_same_get_link_is_skipped_from_ledger(self):
        rec = {
            "time": "2026-11-27T10:00:00", "date": "2026-11-27",
            "game_name": "苍鳞羽翼外观扩展包",
            "get_links": ["https://www.nexusmods.com/emberwing/10001"],
            "status": "submitted",
        }
        Path(self.cfg["game_state_file"]).write_text(
            json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
        res = dg.submit_payload(self.payload, self.cfg)
        self.assertTrue(res.get("skipped"))
        with patch.object(dg, "call_api") as mocked:
            dg.submit_payload(self.payload, self.cfg)
        mocked.assert_not_called()

    def test_social_link_alone_does_not_skip(self):
        rec = {
            "time": "x", "date": "2026-11-27",
            "external_links": ["https://discord.gg/shared"],
            "status": "submitted",
        }
        Path(self.cfg["game_state_file"]).write_text(
            json.dumps(rec, ensure_ascii=False) + "\n", encoding="utf-8")
        self.assertIsNone(dg.already_submitted(self.payload, self.cfg))

    def test_quota_state(self):
        with patch.object(dg, "call_api", return_value=(
                200, {"code": 0, "msg": "今日推荐次数已达上限，请明天再来"})):
            res = dg.submit_payload(self.payload, self.cfg)
        self.assertFalse(res["ok"])
        self.assertEqual(res["state"], "quota")

    def test_closed_state(self):
        with patch.object(dg, "call_api", return_value=(
                200, {"code": 0, "msg": "游戏推荐功能暂未开放"})):
            res = dg.submit_payload(self.payload, self.cfg)
        self.assertEqual(res["state"], "closed")

    def test_duplicate_state(self):
        with patch.object(dg, "call_api", return_value=(
                200, {"code": 0, "msg": "你已推荐过该游戏，请耐心等待审核"})):
            res = dg.submit_payload(self.payload, self.cfg)
        self.assertEqual(res["state"], "duplicate")


if __name__ == "__main__":
    unittest.main()