#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
站内查重：小说与游戏。

策略（按请求代价从低到高）：
  * 有 AccessKey：优先官方 OpenAPI（小说 /v1/novel/list、/detail，游戏 /v1/game/list、/detail）；
  * 没有凭证：只做少量站内搜索（标题/别名），**默认不再爬全量列表**；
  * 所有网页请求走 dracalon_net：串行、最小间隔、429/520 熔断；
  * 游戏/小说索引、搜索、详情、查重结果都有本地 TTL 缓存。

只读，不会写入站点任何东西。
"""

from __future__ import annotations

import json
import re
import time
import unicodedata
from typing import Any, Optional
from urllib.parse import urljoin

from dracalon_net import (
    DEFAULT_UA,
    SiteBlocked,
    SiteGuard,
    WebError,
    load_map_cache,
    save_map_cache,
    web_client,
)

SITE = "https://www.dracalon.com"
SITE_NOVEL = SITE + "/novel"
UA = DEFAULT_UA

_PUNCT = re.compile(r"[\s\u3000·:：,，。.、!！?？\-—_()（）\[\]【】「」『』《》〈〉\"'“”‘’/\\|+*#~]+")


def normalize(text: Any) -> str:
    """书名/作者归一化：全角转半角、去标点空白、小写。"""
    s = unicodedata.normalize("NFKC", str(text or ""))
    s = s.lower()
    return _PUNCT.sub("", s)


def _site_client(cfg: Optional[dict[str, Any]] = None):
    cfg = cfg or {}
    raw_interval = cfg.get("site_min_interval")
    return web_client(
        min_interval=float(raw_interval if raw_interval is not None else 1.5),
        guard_path=cfg.get("site_guard_file") or "state/site_guard.json",
        cooldown=int(cfg.get("site_cooldown") or 900),
    )


def _site_blocked(cfg: Optional[dict[str, Any]] = None) -> bool:
    try:
        return bool(_site_client(cfg).guard.status(SITE).get("blocked"))
    except Exception:
        return False


def _site_search(keyword: str, cfg: Optional[dict[str, Any]] = None,
                 timeout: int = 15) -> list[dict[str, str]]:
    """站内搜索小说卡片（带本地缓存 + 全站节流）。"""
    cfg = cfg or {}
    cache_path = cfg.get("novel_search_cache") or "state/novel_search_cache.json"
    cache_key = normalize(keyword)
    cached, stale = load_map_cache(cache_path, cache_key,
                                   int(cfg.get("novel_search_ttl") or 1800),
                                   allow_stale=True)
    if cached is not None and (not stale or _site_blocked(cfg)):
        return list(cached)

    from bs4 import BeautifulSoup

    resp = _site_client(cfg).get(SITE_NOVEL, params={"keyword": keyword}, timeout=timeout)
    soup = BeautifulSoup(resp.text, "lxml")
    out: list[dict[str, str]] = []
    for card in soup.select("article.dra-novel-card"):
        link = card.select_one(".dra-novel-card__title a")
        if not link:
            continue
        title = link.get_text(strip=True)
        href = link.get("href") or ""
        meta_el = card.select_one(".dra-novel-card__meta")
        meta = meta_el.get_text(" ", strip=True) if meta_el else ""
        author = re.split(r"[、,，]", meta)[0].strip() if meta else ""
        out.append({
            "title": title,
            "author": author,
            "url": urljoin(SITE, href) if href else "",
            "source": "site",
        })
    save_map_cache(cache_path, cache_key, out)
    return out


def _api_search(keyword: str, cfg: dict[str, Any], limit: int = 20) -> list[dict[str, str]]:
    """用 OpenAPI 列表接口搜索。调用失败时抛异常，由上层回退到网页。"""
    from dracalon_upload import call_api

    status, payload = call_api(cfg, "GET", "/v1/novel/list",
                               query={"keyword": keyword, "limit": limit})
    if status != 200 or str(payload.get("code")) != "1":
        raise RuntimeError(f"接口搜索失败：{payload.get('msg') or status}")
    data = payload.get("data") or {}
    out: list[dict[str, str]] = []
    for item in data.get("items") or []:
        out.append({
            "title": str(item.get("title") or ""),
            "author": str(item.get("author") or ""),
            "url": f"{SITE}/novel/{item.get('slug')}" if item.get("slug") else "",
            "source": "api",
        })
    return out


def search(keyword: str, cfg: Optional[dict[str, Any]] = None) -> tuple[list[dict[str, str]], str]:
    """返回 (结果列表, 实际使用的通道)。有凭证优先 API，失败或无凭证才用网页。"""
    use_api = bool(cfg and cfg.get("access_key") and cfg.get("access_key_secret"))
    if use_api:
        try:
            return _api_search(keyword, cfg), "api"
        except Exception:
            pass
    return _site_search(keyword, cfg), "site"


def _novel_cache_path(cfg: Optional[dict[str, Any]]) -> str:
    return str((cfg or {}).get("novel_lookup_cache") or "state/novel_lookup_cache.json")


def _novel_cache_key(title: str, author: str) -> str:
    return f"{normalize(title)}|{normalize(author)}"


def find_matches(title: str, author: str, cfg: Optional[dict[str, Any]] = None,
                 use_cache: bool = True) -> dict[str, Any]:
    """查一本。返回 {level: 'none'|'duplicate'|'possible'|'error', matches, channel}。

    结果按「书名+作者」缓存，默认 24 小时：同一批书重复查、或隔天再查都不重复请求。
    """
    key = normalize(title)
    if not key:
        return {"level": "none", "matches": [], "channel": ""}
    cache_path = _novel_cache_path(cfg)
    cache_key = _novel_cache_key(title, author)
    ttl = int((cfg or {}).get("novel_lookup_ttl") or 86400)
    if use_cache:
        cached, _stale = load_map_cache(cache_path, cache_key, ttl)
        if cached is not None:
            return dict(cached)
    try:
        results, channel = search(str(title or "")[:50], cfg)
    except Exception as exc:
        return {"level": "error", "matches": [], "channel": "",
                "error": str(exc)}
    matches = []
    for item in results:
        if normalize(item.get("title")) != key:
            continue
        item_author = normalize(item.get("author"))
        mine = normalize(author)
        if item_author and mine and item_author != mine:
            level = "possible"  # 同名不同作者，交给人工判断
        else:
            level = "duplicate"
        matches.append({**item, "level": level})
    if not matches:
        result = {"level": "none", "matches": [], "channel": channel}
    else:
        level = "duplicate" if any(m["level"] == "duplicate" for m in matches) else "possible"
        result = {"level": level, "matches": matches, "channel": channel}
    if use_cache and result.get("level") != "error":
        save_map_cache(cache_path, cache_key, result)
    return result


def _novel_index_cache_path(cfg: Optional[dict[str, Any]]) -> str:
    return str((cfg or {}).get("novel_index_cache") or "state/novel_index_cache.json")


def novel_index(cfg: Optional[dict[str, Any]] = None, force: bool = False,
                progress=None) -> tuple[list[dict[str, str]], bool, int]:
    """用 OpenAPI 拉小说全量索引（每页最多 60 条，默认最多 20 页=1200 本）。

    返回 (items, complete, total)。只有拿到凭证才有意义；没有凭证返回空。
    索引缓存 `novel_index_ttl` 默认 30 分钟，批量查重时通常只需几页请求，
    比「每本书搜一次」少很多请求。
    """
    from dracalon_net import load_json_cache, save_json_cache

    cfg = cfg or {}
    ttl = int(cfg.get("novel_index_ttl") or 1800)
    path = _novel_index_cache_path(cfg)
    if not force:
        doc, _stale = load_json_cache(path, ttl)
        if isinstance(doc, dict) and doc.get("items") is not None:
            return list(doc.get("items") or []), bool(doc.get("complete")), int(doc.get("total") or 0)
    if not (cfg.get("access_key") and cfg.get("access_key_secret")):
        return [], False, 0

    from dracalon_upload import call_api

    page_size = max(1, min(60, int(cfg.get("novel_index_page_size") or 60)))
    max_pages = max(1, min(200, int(cfg.get("novel_index_max_pages") or 20)))
    items: list[dict[str, str]] = []
    total = 0
    page = 1
    while page <= max_pages:
        status, payload = call_api(cfg, "GET", "/v1/novel/list",
                                   query={"page": page, "limit": page_size})
        if status != 200 or str(payload.get("code")) != "1":
            raise RuntimeError(f"小说列表失败：{payload.get('msg') or status}")
        data = payload.get("data") or {}
        batch = data.get("items") or []
        total = int(data.get("total") or 0)
        for it in batch:
            slug = str(it.get("slug") or "")
            items.append({
                "title": str(it.get("title") or ""),
                "author": str(it.get("author") or ""),
                "url": f"{SITE}/novel/{slug}" if slug else "",
                "slug": slug,
                "source": "api",
            })
        if progress:
            progress(page, max_pages, len(items))
        if not batch or len(items) >= total:
            break
        page += 1
    complete = bool(total and len(items) >= total)
    save_json_cache(path, {"items": items, "total": total, "complete": complete})
    return items, complete, total


def _novel_matches_from_records(title: str, author: str,
                                records: list[dict[str, str]]) -> list[dict[str, Any]]:
    key = normalize(title)
    if not key:
        return []
    matches: list[dict[str, Any]] = []
    for item in records:
        if normalize(item.get("title")) != key:
            continue
        item_author = normalize(item.get("author"))
        mine = normalize(author)
        level = "possible" if (item_author and mine and item_author != mine) else "duplicate"
        matches.append({**item, "level": level})
    return matches


def _novel_result_from_matches(matches: list[dict[str, Any]], channel: str) -> dict[str, Any]:
    if not matches:
        return {"level": "none", "matches": [], "channel": channel}
    level = "duplicate" if any(m["level"] == "duplicate" for m in matches) else "possible"
    return {"level": level, "matches": matches, "channel": channel}


def check_books(books: list[dict[str, Any]], cfg: Optional[dict[str, Any]] = None,
                interval: Optional[float] = None,
                progress=None) -> dict[str, dict[str, Any]]:
    """批量查重，返回 {书号: find_matches 结果}。progress(已查, 总数, 书名)。

    请求策略：
      * 有凭证：优先拉一次小说索引（默认最多 20 页 × 60 条 = 1200 本），本地匹配；
        索引完整时，后面几百本书都不再发请求；
      * 索引不完整或没凭证：逐本查，但带 24 小时结果缓存和每轮请求上限；
      * 相同书名+作者只查一次。
    """
    cfg = cfg or {}
    out: dict[str, dict[str, Any]] = {}
    total = len(books)
    use_api = bool(cfg.get("access_key") and cfg.get("access_key_secret"))
    if interval is None:
        raw_interval = cfg.get("novel_lookup_interval")
        interval = float(raw_interval if raw_interval is not None
                         else (0.5 if use_api else 1.5))
    budget_key = "novel_api_max_requests" if use_api else "novel_lookup_max_requests"
    budget = int(cfg.get(budget_key) or (100 if use_api else 20))
    requests_made = 0
    done_keys: dict[str, dict[str, Any]] = {}

    index_items: list[dict[str, str]] = []
    index_complete = False
    if use_api:
        try:
            index_items, index_complete, _total = novel_index(cfg)
        except Exception:
            index_items, index_complete = [], False

    for i, book in enumerate(books, 1):
        bid = str(book.get("书号") or (book.get("detail") or {}).get("book_id") or "")
        title = book.get("书名") or (book.get("detail") or {}).get("title") or ""
        author = book.get("作者") or (book.get("detail") or {}).get("author") or ""
        cache_key = _novel_cache_key(title, author)
        if cache_key in done_keys:
            out[bid] = dict(done_keys[cache_key])
            if progress:
                progress(i, total, title)
            continue

        result: Optional[dict[str, Any]] = None
        made_request = False
        if index_items:
            matches = _novel_matches_from_records(title, author, index_items)
            if matches:
                result = _novel_result_from_matches(matches, "api-index")
            elif index_complete:
                result = {"level": "none", "matches": [], "channel": "api-index"}
        if result is None:
            cached, _stale = load_map_cache(_novel_cache_path(cfg), cache_key,
                                            int(cfg.get("novel_lookup_ttl") or 86400))
            if cached is not None:
                result = dict(cached)
        if result is None:
            if requests_made >= budget:
                result = {"level": "skipped", "matches": [], "channel": "",
                          "reason": f"本轮请求上限 {budget} 本，稍后可再跑一次"}
            else:
                requests_made += 1
                made_request = True
                try:
                    result = find_matches(title, author, cfg, use_cache=False)
                except Exception as exc:
                    result = {"level": "error", "matches": [], "channel": "", "error": str(exc)}
                if result.get("level") != "error":
                    save_map_cache(_novel_cache_path(cfg), cache_key, result)
        out[bid] = result
        done_keys[cache_key] = result
        if progress:
            progress(i, total, title)
        if made_request and i < total and requests_made < budget and interval > 0:
            time.sleep(interval)
    return out


# --------------------------------------------------------------------------
# 游戏库查重（新版：GET /v1/game/list，或抓 https://www.dracalon.com/games）
# --------------------------------------------------------------------------
GAMES_PAGE = SITE + "/games"
GAME_INDEX_TTL = 3600
GAME_INDEX_MAX_PAGES = 10


def _game_cache_path(cfg: Optional[dict[str, Any]] = None) -> "Path":
    from pathlib import Path

    path = (cfg or {}).get("game_index_cache") or "state/game_index_cache.json"
    return Path(str(path))


def _load_game_cache(cfg: Optional[dict[str, Any]], ttl: int,
                     allow_stale: bool = False) -> Optional[dict[str, Any]]:
    import time

    path = _game_cache_path(cfg)
    if not path.exists():
        return None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        fetched = float(doc.get("fetched_at_ts") or 0)
        if not doc.get("items"):
            return None
        if ttl > 0 and time.time() - fetched > ttl and not allow_stale:
            return None
        return doc
    except Exception:
        return None


def _save_game_cache(cfg: Optional[dict[str, Any]], source: str, items: list[dict[str, str]]) -> None:
    import time

    path = _game_cache_path(cfg)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        doc = {
            "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "fetched_at_ts": time.time(),
            "source": source,
            "count": len(items),
            "items": items,
        }
        path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def _parse_game_cards(html: str) -> list[dict[str, str]]:
    """解析游戏库列表页的卡片：标题、slug、kind、所属游戏。"""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "lxml")
    out: list[dict[str, str]] = []
    for card in soup.select("article.dra-game-card"):
        link = card.select_one(".dra-game-card__title a[href^='/games/']")
        if not link:
            continue
        href = (link.get("href") or "").strip()
        if not href.startswith("/games/"):
            continue
        title = link.get_text(" ", strip=True)
        if not title:
            continue
        tag = card.select_one(".dra-game-card__modtag")
        kind = "mod" if tag and "mod" in tag.get_text(strip=True).lower() else "digital"
        host = ""
        if kind == "mod":
            host_el = card.select_one(".dra-game-card__metatext")
            host = host_el.get_text(" ", strip=True) if host_el else ""
        genre_el = card.select_one(".dra-game-card__meta")
        genre = genre_el.get_text(" ", strip=True) if genre_el else ""
        out.append({
            "title": title,
            "name": "",
            "i18n_title": title,
            "slug": href[len("/games/"):].strip("/"),
            "url": urljoin(SITE, href),
            "kind": kind,
            "host": host,
            "developer": "",
            "genre": genre,
            "source": "site",
        })
    return out


def _site_game_index(cfg: Optional[dict[str, Any]] = None, progress=None) -> list[dict[str, str]]:
    """逐页抓游戏库（仅显式全量查重时使用），页数有上限，请求有节流。"""
    cfg = cfg or {}
    max_pages = max(1, min(50, int(cfg.get("game_index_max_pages") or GAME_INDEX_MAX_PAGES)))
    client = _site_client(cfg)
    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for page in range(1, max_pages + 1):
        resp = client.get(GAMES_PAGE, params={"page": page}, timeout=15)
        cards = _parse_game_cards(resp.text)
        if not cards:
            break
        added = 0
        for rec in cards:
            if rec["url"] in seen:
                continue
            seen.add(rec["url"])
            items.append(rec)
            added += 1
        if progress:
            progress(page, max_pages, len(items))
        if not added:
            break
    return items


def _api_item_to_record(it: dict[str, Any]) -> dict[str, str]:
    i18n = it.get("i18n") or {}
    slug = str(it.get("slug") or "")
    return {
        "title": str(i18n.get("title") or it.get("name") or ""),
        "name": str(it.get("name") or ""),
        "i18n_title": str(i18n.get("title") or ""),
        "slug": slug,
        "url": f"{SITE}/games/{slug}" if slug else "",
        "kind": str(it.get("kind") or "digital"),
        "host": str(it.get("host_game_name") or ""),
        "developer": str(it.get("developer") or ""),
        "genre": "、".join(str(g.get("name") or "") for g in (it.get("genres") or [])),
        "source": "api",
    }


def _api_game_index(cfg: dict[str, Any], progress=None) -> list[dict[str, str]]:
    """用 OpenAPI /v1/game/list 分页拉全量（每页最多 48 条）。"""
    from dracalon_upload import call_api

    items: list[dict[str, str]] = []
    page = 1
    total = 0
    while page <= 1000:
        status, payload = call_api(cfg, "GET", "/v1/game/list",
                                   query={"page": page, "page_size": 48, "lang": "zh-cn"})
        if status != 200 or str(payload.get("code")) != "1":
            raise RuntimeError(f"接口列表失败：{payload.get('msg') or status}")
        data = payload.get("data") or {}
        batch = data.get("items") or []
        total = int(data.get("total") or 0)
        for it in batch:
            record = _api_item_to_record(it)
            if record["title"]:
                items.append(record)
        if progress:
            pages = max(1, (total + 47) // 48)
            progress(page, pages, len(items))
        if not batch or len(items) >= total:
            break
        page += 1
    return items


def game_index(cfg: Optional[dict[str, Any]] = None, force: bool = False,
               progress=None, allow_web_full: bool = False
               ) -> tuple[list[dict[str, str]], str]:
    """取游戏库清单（带缓存）。返回 (items, channel)。

    请求策略（按代价从低到高）：
      1. 缓存命中（默认 1 小时）→ 0 请求；
      2. 有凭证 → OpenAPI 全量 2 页（每页 48 条）；
      3. 没凭证 → **默认不爬全量**，返回 ([], "no-index")，由调用方按标题/别名搜索；
      4. 只有显式 force 或 allow_web_full 才逐页爬网页，且页数有上限。
    站点熔断时优先用旧缓存（标记 *-stale），绝不反复重试。
    """
    cfg = cfg or {}
    ttl = int(cfg.get("game_index_ttl") or GAME_INDEX_TTL)
    use_api = bool(cfg.get("access_key") and cfg.get("access_key_secret"))
    stale_doc = _load_game_cache(cfg, ttl, allow_stale=True)
    stale_items = list((stale_doc or {}).get("items") or [])
    stale_source = str((stale_doc or {}).get("source") or "cache")

    if not force:
        cached = _load_game_cache(cfg, ttl)
        # 有凭证时优先用 API 数据（带原名/开发商），别被网页缓存挡住
        if cached and not (use_api and str(cached.get("source")) == "site"):
            if progress:
                progress(0, 0, len(cached.get("items") or []))
            return list(cached.get("items") or []), str(cached.get("source") or "cache")

    if use_api:
        try:
            items = _api_game_index(cfg, progress=progress)
            if items:
                _save_game_cache(cfg, "api", items)
                return items, "api"
        except Exception:
            pass

    guard = SiteGuard(cfg.get("site_guard_file") or "state/site_guard.json",
                      cooldown=int(cfg.get("site_cooldown") or 900))
    blocked = bool(guard.status(GAMES_PAGE).get("blocked"))
    if stale_items and (blocked or not allow_web_full or not force):
        return stale_items, f"{stale_source}-stale"
    if not allow_web_full and not force:
        return [], "no-index"

    try:
        items = _site_game_index(cfg, progress=progress)
        _save_game_cache(cfg, "site", items)
        return items, "site"
    except SiteBlocked:
        if stale_items:
            return stale_items, f"{stale_source}-stale"
        raise


_DETAIL_CACHE: dict[tuple[str, str], dict[str, Any]] = {}


def _extract_steam_ids(text: str) -> tuple[set[str], set[str]]:
    """返回 (Steam appid 集合, 创意工坊 id 集合)。"""
    text = text or ""
    appids = set(re.findall(r"store\.steampowered\.com/app/(\d+)", text))
    workshop_ids = set(re.findall(
        r"steamcommunity\.com/(?:sharedfiles|workshop)/filedetails/?\?id=(\d+)", text
    ))
    return appids, workshop_ids


def _site_game_search(keyword: str, cfg: Optional[dict[str, Any]] = None) -> list[dict[str, str]]:
    """站内搜索一页游戏卡片（带缓存；keyword 匹配原名/开发商/发行商）。"""
    cfg = cfg or {}
    cache_path = cfg.get("game_search_cache") or "state/game_search_cache.json"
    cache_key = normalize(keyword)
    cached, stale = load_map_cache(cache_path, cache_key,
                                   int(cfg.get("game_search_ttl") or 1800),
                                   allow_stale=True)
    if cached is not None and (not stale or _site_blocked(cfg)):
        return list(cached)
    resp = _site_client(cfg).get(GAMES_PAGE, params={"keyword": keyword}, timeout=15)
    items = _parse_game_cards(resp.text)
    save_map_cache(cache_path, cache_key, items)
    return items


def _api_game_search(keyword: str, cfg: dict[str, Any]) -> list[dict[str, str]]:
    from dracalon_upload import call_api

    status, payload = call_api(cfg, "GET", "/v1/game/list",
                               query={"keyword": str(keyword or "")[:32], "page": 1,
                                      "page_size": 20, "lang": "zh-cn"})
    if status != 200 or str(payload.get("code")) != "1":
        raise RuntimeError(f"游戏搜索失败：{payload.get('msg') or status}")
    data = payload.get("data") or {}
    return [_api_item_to_record(it) for it in (data.get("items") or [])]


def search_game_records(keyword: str, cfg: Optional[dict[str, Any]] = None) -> list[dict[str, str]]:
    cfg = cfg or {}
    if cfg.get("access_key") and cfg.get("access_key_secret"):
        try:
            return _api_game_search(keyword, cfg)
        except Exception:
            pass
    return _site_game_search(keyword, cfg)


def _game_detail_info(slug: str, cfg: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """取一个站内游戏/MOD 详情，抽出标题与 Steam / 创意工坊 id。失败返回 {}。"""
    cfg = cfg or {}
    slug = str(slug or "").strip()
    if not slug:
        return {}
    channel = "api" if (cfg.get("access_key") and cfg.get("access_key_secret")) else "site"
    cache_key = (channel, slug)
    if cache_key in _DETAIL_CACHE:
        return _DETAIL_CACHE[cache_key]
    cache_path = cfg.get("game_detail_cache") or "state/game_detail_cache.json"
    disk_key = f"{channel}:{slug}"
    ttl = int(cfg.get("game_detail_ttl") or 3600)
    cached, stale = load_map_cache(cache_path, disk_key, ttl, allow_stale=True)
    if cached is not None and (not stale or _site_blocked(cfg)):
        _DETAIL_CACHE[cache_key] = dict(cached)
        return dict(cached)

    info: dict[str, Any] = {}
    if channel == "api":
        try:
            from dracalon_upload import call_api

            status, payload = call_api(cfg, "GET", "/v1/game/detail", query={"slug": slug})
            if status == 200 and str(payload.get("code")) == "1":
                data = payload.get("data") or {}
                i18n = data.get("i18n") or {}
                title = str(i18n.get("title") or data.get("name") or "")
                urls = []
                for link in data.get("external_links") or []:
                    if isinstance(link, dict) and link.get("url"):
                        urls.append(str(link["url"]))
                appids, workshop_ids = _extract_steam_ids("\n".join(urls))
                info = {
                    "title": title,
                    "url": f"{SITE}/games/{slug}",
                    "appids": appids,
                    "workshop_ids": workshop_ids,
                    "channel": "api",
                }
        except Exception:
            info = {}
    if not info:
        resp = _site_client(cfg).get(f"{SITE}/games/{slug}", timeout=15)
        html = resp.text
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "lxml")
        title_el = soup.select_one("h1") or soup.select_one("meta[property='og:title']")
        if title_el is not None:
            title = title_el.get("content") if title_el.name == "meta" else title_el.get_text(" ", strip=True)
        else:
            title = ""
        appids, workshop_ids = _extract_steam_ids(html)
        info = {
            "title": str(title or ""),
            "url": f"{SITE}/games/{slug}",
            "appids": appids,
            "workshop_ids": workshop_ids,
            "channel": "site",
        }
    if info:
        _DETAIL_CACHE[cache_key] = info
        save_map_cache(cache_path, disk_key, info)
    return info


def _alias_terms(title: str, aliases: Optional[list[str]]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for value in [title] + list(aliases or []):
        text = str(value or "").strip()
        key = normalize(text)
        if len(key) < 2 or key in seen:
            continue
        seen.add(key)
        out.append((text, key))
    return out[:6]


def _merge_matches(matches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按 url / slug 去重；同一目标同时有 possible 与 duplicate 时保留 duplicate。"""
    merged: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for m in matches:
        url = str(m.get("url") or "")
        if not url and m.get("slug"):
            url = f"{SITE}/games/{m['slug']}"
        key = url or str(m.get("title") or "")
        if key not in merged:
            merged[key] = m
            order.append(key)
        elif m.get("level") == "duplicate" and merged[key].get("level") != "duplicate":
            merged[key] = m
    return [merged[k] for k in order]


def find_game_matches(title: str, kind: str = "digital", host: str = "",
                      developer: str = "", cfg: Optional[dict[str, Any]] = None,
                      force: bool = False, progress=None,
                      aliases: Optional[list[str]] = None,
                      app_id: str = "", workshop_id: str = "") -> dict[str, Any]:
    """查一款游戏/MOD 是否已在站内。

    返回 {level: none|duplicate|possible|error, matches: [...], channel, checked, error?}。
    判定：
      * 站内标题归一化后完全相同 → duplicate（kind 不同降为 possible）；
      * 标题互相包含或同开发商相似 → possible；
      * 别名（Steam 多语言名拆出的英文/日文段）搜索命中后，会打开站内详情页，
        比对 Steam appid / 创意工坊 id：一致 → duplicate，否则 → possible。
    """
    key = normalize(title)
    if not key:
        return {"level": "none", "matches": [], "channel": "", "checked": 0}
    try:
        # force=True 才允许网页全量爬取；普通查重绝不拉全量
        items, channel = game_index(cfg, force=force, progress=progress,
                                    allow_web_full=bool(force))
    except Exception as exc:
        return {"level": "error", "matches": [], "channel": "", "checked": 0, "error": str(exc)}

    mine_kind = str(kind or "digital").lower()
    mine_dev = normalize(developer)
    alias_keys = {normalize(a) for a in (aliases or [])}
    alias_keys.discard("")
    query_keys = {key} | alias_keys
    matches: list[dict[str, Any]] = []
    for rec in items:
        titles = {normalize(rec.get(k)) for k in ("title", "name", "i18n_title")}
        titles.discard("")
        if not titles:
            continue
        rec_kind = str(rec.get("kind") or "digital").lower()
        level = ""
        reason = ""
        hit_keys = query_keys & titles
        if hit_keys:
            via_alias = key not in titles
            if rec_kind == mine_kind:
                if (mine_kind == "mod" and host and rec.get("host")
                        and normalize(host) != normalize(rec.get("host"))):
                    level, reason = "possible", "同名但所属游戏不同"
                else:
                    level, reason = "duplicate", ("别名匹配：站内原名/译名一致" if via_alias
                                                  else "同名同类型")
            else:
                level, reason = "possible", "同名但类型不同"
        else:
            for nt in titles:
                if len(nt) < 2 or len(key) < 2:
                    continue
                if key in nt or nt in key:
                    level, reason = "possible", "名称相似"
                    break
            if not level and mine_dev and normalize(rec.get("developer")) == mine_dev:
                for nt in titles:
                    if len(nt) >= 4 and (key[:4] in nt or nt[:4] in key):
                        level, reason = "possible", "同开发商且名称相似"
                        break
        if level:
            matches.append({**rec, "level": level, "reason": reason})

    # 站内标题/原名里完全没有命中时，用别名再搜一遍，并用详情页 id 确认
    alias_checked: list[str] = []
    if not matches:
        for term, term_key in _alias_terms(title, aliases):
            alias_checked.append(term)
            before = len(matches)
            try:
                records = search_game_records(term, cfg)
            except SiteBlocked as exc:
                if not matches:
                    return {"level": "error", "matches": [], "channel": channel,
                            "checked": len(items), "alias_checked": alias_checked,
                            "error": str(exc)}
                break
            except Exception:
                continue
            candidates: list[dict[str, str]] = []
            for rec in records:
                rec_titles = {normalize(rec.get(k)) for k in ("title", "name", "i18n_title")}
                rec_titles.discard("")
                if term_key in rec_titles:
                    candidates.append(rec)
            # 精确关键词只返回很少结果时，也当作候选交给详情页确认
            if not candidates and 0 < len(records) <= 2:
                candidates = list(records)
            for rec in candidates[:2]:
                try:
                    detail = _game_detail_info(rec.get("slug") or "", cfg)
                except SiteBlocked as exc:
                    if not matches:
                        return {"level": "error", "matches": [], "channel": channel,
                                "checked": len(items), "alias_checked": alias_checked,
                                "error": str(exc)}
                    detail = {}
                if not detail:
                    continue
                hit_reason = ""
                if app_id and str(app_id) in detail.get("appids", set()):
                    hit_reason = "别名匹配：Steam appid 一致"
                elif workshop_id and str(workshop_id) in detail.get("workshop_ids", set()):
                    hit_reason = "别名匹配：创意工坊 id 一致"
                else:
                    detail_title = normalize(detail.get("title"))
                    if detail_title and (
                        detail_title == term_key
                        or any(normalize(a) == detail_title for a in (aliases or []))
                    ):
                        hit_reason = "别名匹配：站内标题一致"
                if hit_reason:
                    matches.append({
                        **rec,
                        "level": "duplicate",
                        "reason": hit_reason,
                        "appids": sorted(detail.get("appids") or []),
                        "workshop_ids": sorted(detail.get("workshop_ids") or []),
                    })
                    break
                matches.append({
                    **rec,
                    "level": "possible",
                    "reason": "站内搜索命中，但未确认同一作品",
                })
            # 已经找到候选（无论 duplicate 还是 possible）就停，避免继续换别名搜
            if len(matches) > before:
                break

    matches = _merge_matches(matches)
    if not matches:
        return {"level": "none", "matches": [], "channel": channel,
                "checked": len(items), "alias_checked": alias_checked}
    matches.sort(key=lambda m: 0 if m.get("level") == "duplicate" else 1)
    matches = matches[:12]
    level = "duplicate" if any(m["level"] == "duplicate" for m in matches) else "possible"
    return {"level": level, "matches": matches, "channel": channel,
            "checked": len(items), "alias_checked": alias_checked}


def summarize(results: dict[str, dict[str, Any]]) -> tuple[int, int, int]:
    """返回 (已收录, 同名待确认, 查询失败) 的数量。"""
    dup = sum(1 for r in results.values() if r.get("level") == "duplicate")
    possible = sum(1 for r in results.values() if r.get("level") == "possible")
    errors = sum(1 for r in results.values() if r.get("level") == "error")
    return dup, possible, errors