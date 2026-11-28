# -*- coding: utf-8 -*-
"""节流 / 熔断 / 缓存 / 请求预算测试（全部离线，不访问网络）。"""
from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import dracalon_lookup as lk  # noqa: E402
import dracalon_net as net  # noqa: E402
import dracalon_upload as du  # noqa: E402
import steam_game as sg  # noqa: E402

TMP = Path(ROOT) / "work" / "tmp"
TMP.mkdir(parents=True, exist_ok=True)


class FakeResponse:
    def __init__(self, status=200, text="<html></html>"):
        self.status_code = status
        self.text = text


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = 0

    def get(self, *a, **kw):
        self.calls += 1
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class NetTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir=str(TMP)))
        self.guard_path = str(self.dir / "guard.json")

    def tearDown(self):
        for p in self.dir.rglob("*"):
            if p.is_file():
                p.unlink()
        self.dir.rmdir()

    def test_rate_limiter_serializes(self):
        limiter = net.RateLimiter(0.03)
        t0 = time.monotonic()
        limiter.wait()
        limiter.wait()
        self.assertGreaterEqual(time.monotonic() - t0, 0.025)

    def test_guard_trip_and_check(self):
        guard = net.SiteGuard(self.guard_path, cooldown=60)
        guard.check("https://www.dracalon.com/games")
        wait = guard.trip("https://www.dracalon.com/games", "HTTP 520", seconds=60)
        self.assertGreaterEqual(wait, 60)
        with self.assertRaises(net.SiteBlocked) as ctx:
            guard.check("https://www.dracalon.com/games")
        self.assertGreater(ctx.exception.retry_after, 0)
        self.assertTrue(guard.status("https://www.dracalon.com/games")["blocked"])

    def test_web_client_520_trips_and_short_circuits(self):
        fake = FakeSession([FakeResponse(520, ""), FakeResponse(200, "should-not-use")])
        orig = net._session_for
        net._session_for = lambda host: fake
        try:
            client = net.WebClient(min_interval=0, guard=net.SiteGuard(self.guard_path, cooldown=60))
            with self.assertRaises(net.SiteBlocked):
                client.get("https://www.dracalon.com/games")
            self.assertEqual(fake.calls, 1)
            with self.assertRaises(net.SiteBlocked):
                client.get("https://www.dracalon.com/games")
            self.assertEqual(fake.calls, 1, "熔断期间不应再发请求")
        finally:
            net._session_for = orig

    def test_web_client_404_is_not_block(self):
        fake = FakeSession([FakeResponse(404, "")])
        orig = net._session_for
        net._session_for = lambda host: fake
        try:
            client = net.WebClient(min_interval=0, guard=net.SiteGuard(self.guard_path, cooldown=60))
            with self.assertRaises(net.WebError):
                client.get("https://www.dracalon.com/games/x")
            self.assertFalse(client.guard.status("https://www.dracalon.com/games/x")["blocked"])
        finally:
            net._session_for = orig

    def test_map_cache_roundtrip_and_expiry(self):
        path = str(self.dir / "map.json")
        net.save_map_cache(path, "k", {"v": 1})
        data, stale = net.load_map_cache(path, "k", ttl=60)
        self.assertEqual(data, {"v": 1})
        self.assertFalse(stale)
        data2, stale2 = net.load_map_cache(path, "k", ttl=-1)
        self.assertIsNone(data2)
        data3, stale3 = net.load_map_cache(path, "k", ttl=-1, allow_stale=True)
        self.assertEqual(data3, {"v": 1})
        self.assertTrue(stale3)


class RequestBudgetTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(dir=str(TMP)))
        self.cfg = {
            "game_index_cache": str(self.dir / "game_index.json"),
            "game_search_cache": str(self.dir / "game_search.json"),
            "game_detail_cache": str(self.dir / "game_detail.json"),
            "novel_lookup_cache": str(self.dir / "novel_lookup.json"),
            "novel_index_cache": str(self.dir / "novel_index.json"),
            "novel_search_cache": str(self.dir / "novel_search.json"),
            "novel_lookup_max_requests": 3,
            "novel_lookup_interval": 0,
        }

    def tearDown(self):
        for p in self.dir.rglob("*"):
            if p.is_file():
                p.unlink()
        self.dir.rmdir()

    def test_no_credential_game_index_does_not_crawl(self):
        orig = lk._site_game_index
        called = {"n": 0}

        def bomb(*a, **kw):
            called["n"] += 1
            raise AssertionError("不应爬全量")

        lk._site_game_index = bomb
        try:
            items, channel = lk.game_index(self.cfg)
        finally:
            lk._site_game_index = orig
        self.assertEqual(items, [])
        self.assertEqual(channel, "no-index")
        self.assertEqual(called["n"], 0)

    def test_alias_lookup_only_searches_terms(self):
        orig_index = lk.game_index
        orig_search = lk.search_game_records
        calls: list[str] = []
        lk.game_index = lambda cfg=None, force=False, progress=None, **kw: ([], "no-index")
        lk.search_game_records = lambda keyword, cfg=None: calls.append(keyword) or []
        try:
            res = lk.find_game_matches(
                "Angels with Scaly Wings™ / 鱗羽の天使", kind="digital",
                aliases=sg.name_variants("Angels with Scaly Wings™ / 鱗羽の天使"),
                cfg=self.cfg,
            )
        finally:
            lk.game_index = orig_index
            lk.search_game_records = orig_search
        self.assertEqual(res["level"], "none")
        self.assertLessEqual(len(calls), 4)
        self.assertGreaterEqual(len(calls), 1)

    def test_novel_index_pagination(self):
        import dracalon_upload as du_mod

        cfg = dict(self.cfg, access_key="ak", access_key_secret="sk")
        calls = []

        def fake_call(cfg, method, path, query=None, body=None, retries=1):
            calls.append((path, dict(query or {})))
            page = int((query or {}).get("page") or 1)
            items = [
                {"title": f"书{page}a", "author": "作者", "slug": f"s{page}a"},
                {"title": f"书{page}b", "author": "作者", "slug": f"s{page}b"},
            ]
            return 200, {"code": 1, "data": {"total": 2, "items": items}}

        orig = du_mod.call_api
        du_mod.call_api = fake_call
        try:
            items, complete, total = lk.novel_index(cfg, force=True)
        finally:
            du_mod.call_api = orig
        self.assertEqual(len(items), 2)
        self.assertTrue(complete)
        self.assertEqual(total, 2)
        self.assertEqual(calls[0][0], "/v1/novel/list")
        self.assertEqual(calls[0][1]["limit"], 60)

    def test_novel_budget_marks_skipped(self):
        orig = lk.find_matches
        calls = {"n": 0}

        def fake(title, author, cfg=None, use_cache=True):
            calls["n"] += 1
            return {"level": "none", "matches": [], "channel": "site"}

        lk.find_matches = fake
        try:
            books = [{"书号": str(i), "书名": f"书{i}", "作者": f"作者{i}"} for i in range(5)]
            res = lk.check_books(books, self.cfg)
        finally:
            lk.find_matches = orig
        self.assertEqual(calls["n"], 3)
        self.assertEqual(sum(1 for r in res.values() if r["level"] == "skipped"), 2)
        self.assertEqual(sum(1 for r in res.values() if r["level"] == "none"), 3)

    def test_novel_cache_avoids_second_run(self):
        orig = lk.find_matches
        calls = {"n": 0}

        def fake(title, author, cfg=None, use_cache=True):
            calls["n"] += 1
            return {"level": "none", "matches": [], "channel": "site"}

        lk.find_matches = fake
        try:
            books = [{"书号": str(i), "书名": f"书{i}", "作者": f"作者{i}"} for i in range(2)]
            lk.check_books(books, self.cfg)
            lk.check_books(books, self.cfg)
        finally:
            lk.find_matches = orig
        self.assertEqual(calls["n"], 2, "第二次应命中缓存，不重复请求")

    def test_novel_index_complete_no_per_book_requests(self):
        orig_index = lk.novel_index
        orig_find = lk.find_matches
        lk.novel_index = lambda cfg=None, force=False, progress=None: ([
            {"title": "书一", "author": "作者甲", "url": "", "slug": "a", "source": "api"},
            {"title": "书二", "author": "作者乙", "url": "", "slug": "b", "source": "api"},
        ], True, 2)
        lk.find_matches = lambda *a, **kw: (_ for _ in ()).throw(AssertionError("不应逐本查"))
        try:
            books = [{"书号": "1", "书名": "书一", "作者": "作者甲"},
                     {"书号": "2", "书名": "书二", "作者": "作者乙"}]
            cfg = dict(self.cfg, access_key="ak", access_key_secret="sk")
            res = lk.check_books(books, cfg)
        finally:
            lk.novel_index = orig_index
            lk.find_matches = orig_find
        self.assertEqual(res["1"]["level"], "duplicate")
        self.assertEqual(res["2"]["level"], "duplicate")
        self.assertEqual(res["1"]["channel"], "api-index")


class FakeApiResponse:
    status_code = 200

    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


class FakeApiSession:
    def __init__(self):
        self.headers = []
        self.calls = 0

    def request(self, method, url, data=None, headers=None, timeout=None):
        self.calls += 1
        self.headers.append(dict(headers or {}))
        return FakeApiResponse({"code": 1, "msg": "ok", "data": {}})


class ApiUaTests(unittest.TestCase):
    def test_api_sends_non_python_ua(self):
        fake = FakeApiSession()
        orig = du._api_session
        du._api_session = lambda: fake
        old_limiters = dict(du._API_LIMITERS)
        try:
            cfg = {"access_key": "ak", "access_key_secret": "sk",
                   "base_url": "https://openapi.dracalon.com", "api_min_interval": 0}
            status, payload = du.call_api(cfg, "GET", "/v1/account/profile")
        finally:
            du._api_session = orig
            du._API_LIMITERS.clear()
            du._API_LIMITERS.update(old_limiters)
        self.assertEqual(status, 200)
        self.assertEqual(fake.calls, 1)
        ua = fake.headers[0].get("User-Agent", "")
        self.assertTrue(ua)
        self.assertNotIn("python-requests", ua.lower())
        self.assertEqual(ua, net.DEFAULT_UA)

    def test_user_agent_config_override(self):
        fake = FakeApiSession()
        orig = du._api_session
        du._api_session = lambda: fake
        old_limiters = dict(du._API_LIMITERS)
        try:
            cfg = {"access_key": "ak", "access_key_secret": "sk",
                   "base_url": "https://openapi.dracalon.com", "api_min_interval": 0,
                   "user_agent": "CustomTool/1.0"}
            du.call_api(cfg, "GET", "/v1/account/profile")
        finally:
            du._api_session = orig
            du._API_LIMITERS.clear()
            du._API_LIMITERS.update(old_limiters)
        self.assertEqual(fake.headers[0].get("User-Agent"), "CustomTool/1.0")


class SteamSessionTests(unittest.TestCase):
    def test_cert_failure_cached_for_process(self):
        orig_verify = sg._STEAM_VERIFY
        sg._STEAM_VERIFY = True
        fake = FakeSession([Exception("CERTIFICATE_VERIFY_FAILED boom"), FakeResponse(200, "ok")])
        try:
            text = sg._request_html(fake, "https://store.steampowered.com/app/1/")
            self.assertEqual(text, "ok")
            self.assertFalse(sg._STEAM_VERIFY)
            self.assertEqual(fake.calls, 2)
            # 第二次直接 verify=False，不再先失败一次
            fake2 = FakeSession([FakeResponse(200, "ok2")])
            self.assertEqual(sg._request_html(fake2, "https://store.steampowered.com/app/2/"), "ok2")
            self.assertEqual(fake2.calls, 1)
        finally:
            sg._STEAM_VERIFY = orig_verify


if __name__ == "__main__":
    unittest.main()