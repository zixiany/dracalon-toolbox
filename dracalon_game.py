#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
翼爪龙联「推荐游戏」接口（POST /v1/game/recommend）——新版（2026-07 文档）。

字段依据：https://www.dracalon.com/openapi/game
  * 必填：game_name / intro / external_links / authorization_type / authorization_confirmed
  * kind=digital（默认）/ tabletop（桌游）/ mod（游戏 MOD）
  * kind=mod 时必填 host_game_name（所属游戏名）；MOD 可不填 platforms
  * 可选：cover / developer / publisher / release_date_text / genre_ids / tag_ids / screenshots（≤8，可带 caption）
  * genre_ids ≤5、tag_ids ≤20，建议传字符串 ID（兼容整数，但字符串可避免 JS 精度丢失）
  * cover / screenshots 支持 http(s) 绝对 URL 或 "/" 开头的站内相对路径
  * 每个会员每天最多 30 条，按北京时间 0 点重置

命令行：
    python dracalon_game.py taxonomy
    python dracalon_game.py plan -i out/steam_3966510.json [--kind mod --host-game 某游戏]
    python dracalon_game.py send -i out/game_payload_3966510.json --yes

签名、错误码、配置读取直接复用 dracalon_upload.py，避免两套实现。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

from dracalon_upload import call_api, describe_error, load_config

KINDS = ["digital", "tabletop", "mod"]
KIND_LABELS = {"digital": "数字游戏", "tabletop": "桌游", "mod": "游戏 MOD"}
DEFAULT_KIND = "digital"

GET_TYPES = [
    "steam", "itch", "epic", "gog", "xbox", "playstation", "nintendo",
    "app_store", "google_play", "taptap", "nexusmods", "steam_workshop",
    "curseforge", "modrinth", "patreon", "netdisk", "official",
]
RELATED_TYPES = [
    "bilibili", "youtube", "twitter", "discord", "reddit", "weibo",
    "pixiv", "instagram", "other",
]
ALLOWED_PLATFORMS = ["windows", "macos", "linux", "ios", "android", "switch",
                     "ps5", "ps4", "xbox", "web", "tabletop"]
GET_TYPE_SET = set(GET_TYPES)
ALL_TYPE_SET = GET_TYPE_SET | set(RELATED_TYPES)

MAX_LINKS = 6
MAX_SCREENSHOTS = 8
MAX_GENRES = 5
MAX_TAGS = 20
DAILY_GAME_QUOTA = 30

DEFAULT_GAME_STATE = "state/dracalon_game_submissions.jsonl"
DEFAULT_GAME_TAXONOMY_CACHE = "state/dracalon_game_taxonomy.json"

# Steam「外部链接」区里的名字 → 翼爪龙联的链接类型
LINK_NAME_HINTS = {
    "discord": "discord",
    "youtube": "youtube",
    "twitter": "twitter",
    "instagram": "instagram",
    "reddit": "reddit",
    "bilibili": "bilibili",
    "weibo": "weibo",
    "pixiv": "pixiv",
    "patreon": "patreon",
    "itch": "itch",
    "nexus": "nexusmods",
    "curseforge": "curseforge",
    "modrinth": "modrinth",
    "创意工坊": "steam_workshop",
    "workshop": "steam_workshop",
    "网站": "official",
    "官网": "official",
    "website": "official",
    "official": "official",
}

LINK_DOMAIN_HINTS = [
    ("discord.gg", "discord"), ("discord.com", "discord"),
    ("youtube.com", "youtube"), ("youtu.be", "youtube"),
    ("twitter.com", "twitter"), ("x.com", "twitter"),
    ("instagram.com", "instagram"), ("reddit.com", "reddit"),
    ("bilibili.com", "bilibili"), ("b23.tv", "bilibili"),
    ("weibo.com", "weibo"), ("pixiv.net", "pixiv"),
    ("patreon.com", "patreon"), ("itch.io", "itch"),
    ("nexusmods.com", "nexusmods"), ("curseforge.com", "curseforge"),
    ("modrinth.com", "modrinth"),
    ("steamcommunity.com/workshop", "steam_workshop"),
    ("steamcommunity.com/sharedfiles", "steam_workshop"),
]


def _clean(text: Any, limit: int = 0) -> str:
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    return text[:limit] if limit else text


def _clean_intro(text: Any) -> str:
    text = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t\u3000\xa0]+", " ", ln).strip() for ln in text.split("\n")]
    return "\n".join(ln for ln in lines if ln).strip()


def kind_label(kind: str) -> str:
    return KIND_LABELS.get(kind, KIND_LABELS[DEFAULT_KIND])


def normalize_kind(value: Any) -> str:
    k = str(value or "").strip().lower()
    return k if k in KINDS else DEFAULT_KIND


def is_valid_image_url(url: Any) -> bool:
    """封面/截图地址：http(s) 绝对 URL，或以单个 "/" 开头的站内路径。"""
    s = str(url or "").strip()
    if s.startswith(("http://", "https://")):
        return True
    return s.startswith("/") and not s.startswith("//")


def guess_link_type(name: str, url: str) -> str:
    """把 Steam 的链接名/域名映射成接口允许的 type。"""
    n = _clean(name).lower()
    u = str(url or "").lower()
    if n in ("x", "twitter", "x (twitter)", "推特"):
        return "twitter"
    for key, ltype in LINK_NAME_HINTS.items():
        if key in n:
            return ltype
    for frag, ltype in LINK_DOMAIN_HINTS:
        if frag in u:
            return ltype
    return "other"


def links_from_game(game: dict[str, Any], max_links: int = MAX_LINKS) -> list[dict[str, str]]:
    """默认链接：Steam（获取途径）+ 商店页「外部链接」区里的社交/官网。

    接口最多 6 条，优先放已知平台，未知的归到 other 排后面。
    """
    links: list[dict[str, str]] = []
    workshop = str(game.get("workshop_url") or "").strip()
    if workshop.startswith(("http://", "https://")):
        links.append({"type": "steam_workshop", "url": workshop})
    host_store = str(game.get("host_store_url") or "").strip()
    if host_store.startswith(("http://", "https://")):
        links.append({"type": "steam", "url": host_store})
    store = str(game.get("store_url") or "").strip()
    if store.startswith(("http://", "https://")) and all(l["url"] != store for l in links):
        links.append({"type": "steam", "url": store})

    others: list[dict[str, str]] = []
    for item in game.get("social_links") or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        if any(existing["url"] == url for existing in links + others):
            continue
        others.append({"type": guess_link_type(item.get("name") or "", url), "url": url})

    known = [l for l in others if l["type"] != "other"]
    unknown = [l for l in others if l["type"] == "other"]
    links.extend(known)
    links.extend(unknown)
    return links[:max(1, max_links)]


def _cfg():
    """复用小说那边的配置文件（同一个 AK/SK）。"""
    cfg = load_config(SimpleNamespace(config=None))
    cfg.setdefault("game_state_file", DEFAULT_GAME_STATE)
    cfg.setdefault("game_taxonomy_cache", DEFAULT_GAME_TAXONOMY_CACHE)
    cfg.setdefault("game_daily_quota", DAILY_GAME_QUOTA)
    cfg.setdefault("max_screenshots", 6)
    return cfg


# --------------------------------------------------------------------------
# 分类法
# --------------------------------------------------------------------------
def taxonomy_cache_path(cfg: Optional[dict[str, Any]] = None) -> Path:
    cfg = cfg or {}
    return Path(str(cfg.get("game_taxonomy_cache") or DEFAULT_GAME_TAXONOMY_CACHE))


def load_game_taxonomy_cache(cfg: Optional[dict[str, Any]] = None) -> Optional[dict[str, Any]]:
    path = taxonomy_cache_path(cfg)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def fetch_game_taxonomy(cfg: Optional[dict[str, Any]] = None,
                        lang: str = "zh-cn") -> Optional[dict[str, Any]]:
    """拉取 /v1/game/taxonomy 并缓存：tags / genres / platforms / kinds / dragon_paths / sorts。"""
    cfg = cfg or _cfg()
    print("拉取游戏分类法 /v1/game/taxonomy ……")
    try:
        status, payload = call_api(cfg, "GET", "/v1/game/taxonomy", query={"lang": lang})
    except SystemExit:
        raise
    except Exception as exc:
        print(f"  失败：{exc}")
        return None
    if status == 200 and str(payload.get("code")) == "1":
        data = payload.get("data") or {}
        path = taxonomy_cache_path(cfg)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  已缓存到 {path}")
        return data
    print(f"  失败：{describe_error(status, payload)}")
    return None


# --------------------------------------------------------------------------
# 组装 payload
# --------------------------------------------------------------------------
def _image_value(value: Any) -> str:
    value = str(value or "").strip()
    return value if is_valid_image_url(value) else ""


def _str_ids(values: Any, limit: int) -> list[str]:
    """把 id 列表统一成去重后的字符串（接口兼容整数，但字符串更安全）。"""
    if values is None:
        return []
    if not isinstance(values, (list, tuple, set)):
        values = [values]
    out: list[str] = []
    for v in values:
        if isinstance(v, dict):
            v = v.get("id")
        s = str(v if v is not None else "").strip()
        if not s or s in out:
            continue
        out.append(s)
        if len(out) >= limit:
            break
    return out


def _screenshot_items(values: Any, limit: int) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for item in values or []:
        if isinstance(item, dict):
            url = str(item.get("url") or item.get("image") or "").strip()
            caption = _clean(item.get("caption"), 200)
        else:
            url, caption = str(item or "").strip(), ""
        if not is_valid_image_url(url):
            continue
        entry = {"url": url[:500]}
        if caption:
            entry["caption"] = caption
        out.append(entry)
        if len(out) >= limit:
            break
    return out


def build_payload(game: dict[str, Any], cfg: Optional[dict[str, Any]] = None,
                  *, kind: str = DEFAULT_KIND,
                  host_game_name: str = "",
                  authorization_type: int = 3,
                  links: Optional[list[dict[str, str]]] = None,
                  intro: Optional[str] = None,
                  max_screenshots: Optional[int] = None,
                  genre_ids: Optional[list[Any]] = None,
                  tag_ids: Optional[list[Any]] = None) -> dict[str, Any]:
    """把 steam_game.py 抓到的数据（或手工填写的 dict）组装成接口要求的 payload。"""
    cfg = cfg or _cfg()
    kind = normalize_kind(kind or game.get("kind"))
    try:
        max_shots = int(cfg.get("max_screenshots") or 6)
    except (TypeError, ValueError):
        max_shots = 6
    if max_screenshots is not None:
        max_shots = max_screenshots
    max_shots = max(0, min(MAX_SCREENSHOTS, int(max_shots)))

    payload: dict[str, Any] = {
        "game_name": _clean(game.get("name") or game.get("game_name"), 120),
        "kind": kind,
        "intro": _clean_intro(intro if intro is not None else game.get("intro"))[:5000],
        "authorization_type": int(authorization_type),
        "authorization_confirmed": 1,
    }

    if kind == "mod":
        host = _clean(host_game_name or game.get("host_game_name"), 120)
        if host:
            payload["host_game_name"] = host

    # 平台：MOD 可为空；游戏/桌游至少一个（为空时兜底 windows，避免老数据丢失）
    plats = [p for p in (game.get("platforms") or []) if p in ALLOWED_PLATFORMS]
    if not plats and kind != "mod":
        plats = ["windows"]
    if plats:
        payload["platforms"] = plats

    # 链接
    url = str(game.get("store_url") or "").strip()
    if links is None:
        links = links_from_game(game)
    clean_links: list[dict[str, str]] = []
    for link in links:
        if not isinstance(link, dict):
            continue
        ltype = str(link.get("type") or "").strip()
        lurl = str(link.get("url") or "").strip()
        if ltype in ALL_TYPE_SET and lurl.startswith(("http://", "https://")):
            if any(existing["url"] == lurl for existing in clean_links):
                continue
            clean_links.append({"type": ltype, "url": lurl[:500]})
    clean_links = clean_links[:MAX_LINKS]
    if not any(l["type"] in GET_TYPE_SET for l in clean_links) and url:
        clean_links.insert(0, {"type": "steam", "url": url[:500]})
        clean_links = clean_links[:MAX_LINKS]
    payload["external_links"] = clean_links

    cover = _image_value(game.get("cover") or game.get("cover_image"))
    if cover:
        payload["cover"] = cover[:500]

    devs = [_clean(x) for x in (game.get("developers") or []) if _clean(x)]
    if not devs and game.get("developer"):
        devs = [_clean(game.get("developer"))]
    if devs:
        payload["developer"] = "、".join(devs)[:120]

    pubs = [_clean(x) for x in (game.get("publishers") or []) if _clean(x)]
    if not pubs and game.get("publisher"):
        pubs = [_clean(game.get("publisher"))]
    if pubs:
        payload["publisher"] = "、".join(pubs)[:120]

    release = _clean(game.get("release_date_text"), 40)
    if release:
        payload["release_date_text"] = release

    shots = _screenshot_items(game.get("screenshots"), max_shots)
    if shots:
        payload["screenshots"] = shots

    # 类型 / 标签：字符串 ID，上限 5 / 20
    if genre_ids is None:
        genre_ids = game.get("genre_ids")
    if tag_ids is None:
        tag_ids = game.get("tag_ids")
    genres = _str_ids(genre_ids, MAX_GENRES)
    if genres:
        payload["genre_ids"] = genres
    tags = _str_ids(tag_ids, MAX_TAGS)
    if tags:
        payload["tag_ids"] = tags
    return payload


def validate(payload: dict[str, Any]) -> list[str]:
    """按接口文档做客户端校验，返回错误列表（空列表表示没问题）。"""
    errors: list[str] = []

    name = str(payload.get("game_name") or "").strip()
    if not (1 <= len(name) <= 120):
        errors.append("游戏名称需要 1–120 字")

    kind = str(payload.get("kind") or DEFAULT_KIND)
    if kind not in KINDS:
        errors.append("推荐类型必须是 digital / tabletop / mod")

    intro_raw = str(payload.get("intro") or "").strip()
    intro = re.sub(r"<[^>]+>", "", intro_raw).strip()
    if not (10 <= len(intro) <= 5000):
        errors.append(f"推荐说明需要 10–5000 字（当前 {len(intro)} 字）")

    if kind == "mod":
        host = str(payload.get("host_game_name") or "").strip()
        if not (1 <= len(host) <= 120):
            errors.append("MOD 需要填写所属游戏名称（1–120 字）")

    plats = list(payload.get("platforms") or [])
    if kind != "mod" and not plats:
        errors.append("至少选择一个发行平台")
    bad = [p for p in plats if p not in ALLOWED_PLATFORMS]
    if bad:
        errors.append("不支持的平台：" + "、".join(map(str, bad)))

    links = payload.get("external_links") or []
    if not links:
        errors.append("至少填写一条获取途径链接（Steam / itch / Nexus 等）")
    if len(links) > MAX_LINKS:
        errors.append(f"外部链接最多 {MAX_LINKS} 条")
    if not any(isinstance(l, dict) and l.get("type") in GET_TYPE_SET for l in links):
        errors.append("至少要有一条「获取途径」类链接（steam/itch/nexusmods/官网…）")
    for link in links:
        if not isinstance(link, dict):
            errors.append("链接格式不对")
            continue
        if link.get("type") not in ALL_TYPE_SET:
            errors.append(f"链接类型不支持：{link.get('type')}")
        if not str(link.get("url") or "").startswith(("http://", "https://")):
            errors.append(f"链接地址必须是 http(s)：{link.get('url')}")

    auth = payload.get("authorization_type")
    if auth not in (1, 2, 3):
        errors.append("授权类型必须是 1 / 2 / 3")
    if payload.get("authorization_confirmed") != 1:
        errors.append("需要勾选授权承诺（authorization_confirmed=1）")

    cover = payload.get("cover")
    if cover:
        if not is_valid_image_url(cover):
            errors.append("封面必须是 http(s) 地址或以 / 开头的站内路径")
        elif len(str(cover)) > 500:
            errors.append("封面地址超过 500 字符")

    shots = payload.get("screenshots") or []
    if len(shots) > MAX_SCREENSHOTS:
        errors.append(f"截图最多 {MAX_SCREENSHOTS} 张")
    for s in shots:
        if not isinstance(s, dict) or not is_valid_image_url(s.get("url")):
            errors.append("截图地址必须是 http(s) 或以 / 开头的站内路径")

    genres = payload.get("genre_ids") or []
    if len(genres) > MAX_GENRES:
        errors.append(f"类型最多 {MAX_GENRES} 个")
    tags = payload.get("tag_ids") or []
    if len(tags) > MAX_TAGS:
        errors.append(f"标签最多 {MAX_TAGS} 个")

    for key, limit in (("developer", 120), ("publisher", 120), ("release_date_text", 40)):
        val = payload.get(key)
        if val and len(str(val)) > limit:
            errors.append(f"{key} 超过 {limit} 字符")
    return errors


# --------------------------------------------------------------------------
# 账本
# --------------------------------------------------------------------------
def _load_ledger(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except Exception:
            continue
    return out


def ledger_path(cfg: Optional[dict[str, Any]] = None) -> Path:
    cfg = cfg or _cfg()
    return Path(cfg.get("game_state_file") or DEFAULT_GAME_STATE)


def _payload_urls(payload: dict[str, Any]) -> set[str]:
    urls: set[str] = set()
    for link in payload.get("external_links") or []:
        if isinstance(link, dict) and link.get("url"):
            urls.add(str(link["url"]).strip())
    return urls


def submitted_today_games(ledger: list[dict[str, Any]], today: str) -> int:
    return sum(1 for r in ledger if r.get("status") == "submitted" and r.get("date") == today)


def today_submitted_games(cfg: Optional[dict[str, Any]] = None) -> int:
    """本地账本里今天成功提交的条数（用于界面提示 30 条/日 配额）。"""
    cfg = cfg or _cfg()
    try:
        return submitted_today_games(_load_ledger(ledger_path(cfg)), date.today().isoformat())
    except Exception:
        return 0


def _payload_get_urls(payload: dict[str, Any]) -> set[str]:
    """只看「获取途径」类链接，避免不同游戏共用同一个社交链接导致误判。"""
    urls: set[str] = set()
    for link in payload.get("external_links") or []:
        if isinstance(link, dict) and link.get("type") in GET_TYPE_SET and link.get("url"):
            urls.add(str(link["url"]).strip())
    return urls


def already_submitted(payload: dict[str, Any], cfg: Optional[dict[str, Any]] = None) -> Optional[dict[str, Any]]:
    """账本里是否已有相同「获取途径」链接的记录（游戏 / MOD 通用）。"""
    cfg = cfg or _cfg()
    urls = _payload_get_urls(payload)
    if not urls:
        return None
    ledger = _load_ledger(ledger_path(cfg))
    terminal = ("submitted", "exists", "duplicate", "cooldown")
    for rec in ledger:
        if rec.get("status") not in terminal:
            continue
        rec_urls = {str(u) for u in (rec.get("get_links") or []) if u}
        if rec.get("steam_url"):
            rec_urls.add(str(rec["steam_url"]))
        if not rec_urls:
            rec_urls = {str(u) for u in (rec.get("external_links") or []) if u}
        if urls & rec_urls:
            return rec
    return None


def submit_payload(payload: dict[str, Any], cfg: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """真正提交。返回 {ok, status, code, msg, request_id, state, errors}。"""
    cfg = cfg or _cfg()
    errors = validate(payload)
    if errors:
        return {"ok": False, "status": 0, "code": 0, "msg": "；".join(errors), "errors": errors}

    dup = already_submitted(payload, cfg)
    if dup:
        return {"ok": False, "status": 0, "code": 0, "skipped": True,
                "msg": f"账本里有记录：{dup.get('status')}（{dup.get('time')}）"}

    if not str(cfg.get("access_key") or "").strip() or not str(cfg.get("access_key_secret") or "").strip():
        return {"ok": False, "status": 0, "code": 0,
                "msg": "缺少凭证：设置 DRACALON_AK / DRACALON_SK，或在「设置」里保存凭证"}

    try:
        status, resp = call_api(cfg, "POST", "/v1/game/recommend", body=payload)
    except SystemExit as exc:
        return {"ok": False, "status": 0, "code": 0, "msg": str(exc)}
    except Exception as exc:
        return {"ok": False, "status": 0, "code": 0, "msg": f"请求失败：{exc}"}
    code = resp.get("code")
    msg = str(resp.get("msg") or "")
    data = resp.get("data")
    request_id = str(data.get("request_id") or "") if isinstance(data, dict) else ""

    ok = status == 200 and str(code) == "1"
    if ok:
        state = "submitted"
    elif "已在站内" in msg:
        state = "exists"
    elif "已推荐过" in msg or "审核队列" in msg:
        state = "duplicate"
    elif "冷静期" in msg:
        state = "cooldown"
    elif "今日推荐次数已达上限" in msg:
        state = "quota"
    elif "暂未开放" in msg:
        state = "closed"
    else:
        state = "error"

    all_urls = _payload_urls(payload)
    get_urls = _payload_get_urls(payload)
    steam_url = next((u for u in all_urls if "steampowered.com" in u or "/app/" in u), "")
    record = {
        "time": datetime.now().isoformat(timespec="seconds"),
        "date": date.today().isoformat(),
        "app_id": _appid_from_url(steam_url),
        "game_name": payload.get("game_name"),
        "kind": payload.get("kind") or DEFAULT_KIND,
        "host_game_name": payload.get("host_game_name") or "",
        "steam_url": steam_url,
        "get_links": sorted(get_urls),
        "external_links": sorted(all_urls),
        "status": state,
        "code": code,
        "msg": msg or describe_error(status, resp),
        "request_id": request_id,
    }
    try:
        path = ledger_path(cfg)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        pass

    return {"ok": ok, "status": status, "code": code, "msg": msg,
            "request_id": request_id, "state": state}


def _appid_from_url(url: str) -> str:
    m = re.search(r"/app/(\d+)", url or "")
    return m.group(1) if m else ""


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def _payload_from_game_file(path: Path, args) -> dict[str, Any]:
    game = json.loads(path.read_text(encoding="utf-8-sig"))
    if "game_name" in game:
        payload = dict(game)
        payload.setdefault("kind", normalize_kind(getattr(args, "kind", None) or game.get("kind")))
        if payload.get("kind") == "mod" and not payload.get("host_game_name") and getattr(args, "host_game", ""):
            payload["host_game_name"] = args.host_game
        return payload
    kind = normalize_kind(getattr(args, "kind", None) or game.get("kind"))
    host = getattr(args, "host_game", "") or game.get("host_game_name") or ""
    return build_payload(
        game, _cfg(),
        kind=kind,
        host_game_name=str(host),
        authorization_type=args.auth,
        max_screenshots=args.max_shots,
    )


def cmd_check(args) -> int:
    """只读查重：对照站内游戏库，返回是否已收录/相似。"""
    from dracalon_lookup import find_game_matches

    raw = json.loads(Path(args.input).read_text(encoding="utf-8-sig"))
    payload = _payload_from_game_file(Path(args.input), args)
    aliases = list(raw.get("name_aliases") or [])
    app_id = str(raw.get("app_id") or "")
    workshop_id = str(raw.get("workshop_id") or "")
    for link in payload.get("external_links") or []:
        if not isinstance(link, dict):
            continue
        url = str(link.get("url") or "")
        if link.get("type") == "steam_workshop" and not workshop_id:
            m = re.search(r"[?&]id=(\d+)", url)
            if m:
                workshop_id = m.group(1)
        elif link.get("type") == "steam" and not app_id:
            m = re.search(r"/app/(\d+)", url)
            if m:
                app_id = m.group(1)
    res = find_game_matches(
        str(payload.get("game_name") or ""),
        kind=str(payload.get("kind") or DEFAULT_KIND),
        host=str(payload.get("host_game_name") or ""),
        developer=str(payload.get("developer") or ""),
        cfg=_cfg(),
        force=bool(args.force),
        aliases=aliases,
        app_id=app_id,
        workshop_id=workshop_id,
    )
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("level") == "none" else 1


def cmd_taxonomy(args) -> int:
    cfg = _cfg()
    data = fetch_game_taxonomy(cfg, lang=args.lang)
    if not data:
        return 1
    print(f"\n类型 {len(data.get('genres') or [])} 个：")
    for g in data.get("genres") or []:
        print(f"  id={str(g.get('id')):<8} code={str(g.get('code')):<24} {g.get('name')}")
    print(f"\n标签 {len(data.get('tags') or [])} 个：")
    for t in data.get("tags") or []:
        print(f"  id={str(t.get('id')):<8} code={str(t.get('code')):<24} {t.get('name')}")
    print("\n平台：" + "、".join(data.get("platforms") or []))
    print("作品形态：" + "、".join(data.get("kinds") or []))
    print("参与方式：" + "、".join(data.get("dragon_paths") or []))
    return 0


def cmd_plan(args) -> int:
    payload = _payload_from_game_file(Path(args.input), args)
    errors = validate(payload)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if errors:
        print("\n[校验未通过]")
        for e in errors:
            print("  -", e)
        return 1
    print("\n校验通过。确认无误后：python dracalon_game.py send -i <payload.json> --yes")
    if args.out:
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print("已写出：", out)
    return 0


def cmd_send(args) -> int:
    payload = _payload_from_game_file(Path(args.input), args)
    if not args.yes:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        print("\n[未提交] 这是预览。确实要提交请加 --yes。")
        return 2
    result = submit_payload(payload)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("ok") else 1


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="翼爪龙联游戏推荐（新版：支持游戏 / 桌游 / MOD）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("taxonomy", help="拉取游戏分类法并缓存")
    sp.add_argument("--lang", default="zh-cn", choices=["zh-cn", "en"])

    for name, func in (("plan", cmd_plan), ("send", cmd_send)):
        sp = sub.add_parser(name)
        sp.add_argument("-i", "--input", required=True, help="steam_game.py 的结果，或已组装好的 payload")
        sp.add_argument("--kind", default=None, choices=KINDS, help="digital 游戏 / tabletop 桌游 / mod 游戏 MOD（默认按输入数据判断）")
        sp.add_argument("--host-game", default="", help="kind=mod 时必填：MOD 所属的游戏名（默认取输入数据里的 host_game_name）")
        sp.add_argument("--auth", type=int, default=3, choices=(1, 2, 3), help="授权类型，默认 3 未获授权")
        sp.add_argument("--max-shots", type=int, default=6, help="最多几张截图（0-8）")
        sp.add_argument("-o", "--out", default="", help="plan 时把 payload 写到这个路径")
        if name == "send":
            sp.add_argument("--yes", action="store_true", help="确认真正提交")

    sp = sub.add_parser("check", help="只读查重：对照站内游戏库")
    sp.add_argument("-i", "--input", required=True, help="steam_game.py 的结果，或已组装好的 payload")
    sp.add_argument("--kind", default=None, choices=KINDS)
    sp.add_argument("--host-game", default="")
    sp.add_argument("--auth", type=int, default=3, choices=(1, 2, 3))
    sp.add_argument("--max-shots", type=int, default=6)
    sp.add_argument("--force", action="store_true",
                    help="忽略缓存并进行网页全量查重（较慢，可能增加站点请求，仅偶尔用）")
    return ap


def main(argv: Optional[list[str]] = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    args = build_parser().parse_args(argv)
    if args.cmd == "taxonomy":
        return cmd_taxonomy(args)
    if args.cmd == "plan":
        return cmd_plan(args)
    if args.cmd == "send":
        return cmd_send(args)
    if args.cmd == "check":
        return cmd_check(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
