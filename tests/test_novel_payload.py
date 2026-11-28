# -*- coding: utf-8 -*-
"""小说 payload 测试：字符串 ID、附图、封面、状态。"""
from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import dracalon_upload as du  # noqa: E402


def sample():
    row = {
        "书号": "1051597625",
        "书名": "权游：我耿二天命所归",
        "作者": "大先生吃大米",
        "分类": "轻小说",
        "书籍链接": "https://www.qidian.com/book/1051597625/",
        "最新章节": "第五十二章 家宴",
    }
    detail = {
        "title": "权游：我耿二天命所归",
        "author": "大先生吃大米",
        "book_id": "1051597625",
        "chan_name": "轻小说",
        "sub_cate": "衍生同人",
        "status": "连载",
        "word_count": 132639,
        "intro": "穿越成伊耿，本以为能成为征服者，来一次史诗般的征服之路。\n“什么叫我妈是阿莉森？”",
        "tags": ["穿越", "争霸"],
        "cover": "//bookcover.yuewen.com/qdbimg/349573/1051597625/180",
    }
    cfg = {
        "category_map": {},
        "tag_ids": [],
        "publish_status": 0,
        "intro_template": "《{title}》",
        "attachments": [],
    }
    taxonomy = {
        "categories": [
            {"id": 12, "code": "eastfantasy", "name": "东方玄幻"},
            {"id": "3", "code": "lightnovel", "name": "轻小说"},
        ],
        "tags": [
            {"id": 11, "code": "dragon-eastern", "name": "东方龙"},
            {"id": "15", "code": "time-travel", "name": "穿越"},
            {"id": "16", "code": "x", "name": "争霸"},
        ],
    }
    return row, detail, cfg, taxonomy


class NovelPayloadTests(unittest.TestCase):
    def test_ids_are_strings(self):
        row, detail, cfg, tax = sample()
        payload, reason = du.build_payload(row, detail, {}, cfg, tax)
        self.assertEqual(reason, "")
        self.assertEqual(payload["category_id"], "3")
        for tid in payload["tag_ids"]:
            self.assertIsInstance(tid, str)
        self.assertIn("15", payload["tag_ids"])

    def test_cover_https_upgrade(self):
        row, detail, cfg, tax = sample()
        payload, _ = du.build_payload(row, detail, {}, cfg, tax)
        self.assertTrue(payload["cover_image"].startswith("https://"))
        self.assertTrue(payload["cover_image"].endswith("/180"))

    def test_covers_override(self):
        row, detail, cfg, tax = sample()
        payload, _ = du.build_payload(row, detail, {"1051597625": "/uploads/cover.jpg"}, cfg, tax)
        self.assertEqual(payload["cover_image"], "/uploads/cover.jpg")

    def test_attachments(self):
        row, detail, cfg, tax = sample()
        detail["attachments"] = [
            "https://cdn.example.com/1.jpg",
            {"url": "/uploads/2.jpg", "name": "图2"},
            "not-a-url",
        ]
        payload, _ = du.build_payload(row, detail, {}, cfg, tax)
        self.assertEqual(payload["attachments"], ["https://cdn.example.com/1.jpg", "/uploads/2.jpg"])

    def test_attachment_limit(self):
        row, detail, cfg, tax = sample()
        detail["attachments"] = [f"https://cdn.example.com/{i}.jpg" for i in range(10)]
        payload, _ = du.build_payload(row, detail, {}, cfg, tax)
        self.assertEqual(len(payload["attachments"]), 6)

    def test_category_code_mapping(self):
        row, detail, cfg, tax = sample()
        cfg["category_map"] = {"轻小说": "lightnovel"}
        payload, _ = du.build_payload(row, detail, {}, cfg, tax)
        self.assertEqual(payload["category_id"], "3")

    def test_status_and_word_count(self):
        row, detail, cfg, tax = sample()
        detail["word_count"] = 0
        payload, _ = du.build_payload(row, detail, {}, cfg, tax)
        self.assertEqual(payload["publish_status"], 1)
        self.assertNotIn("word_count", payload)

    def test_relative_cover_rejected_from_invalid(self):
        row, detail, cfg, tax = sample()
        detail["cover"] = "javascript:x"
        payload, _ = du.build_payload(row, detail, {}, cfg, tax)
        self.assertNotIn("cover_image", payload)


if __name__ == "__main__":
    unittest.main()