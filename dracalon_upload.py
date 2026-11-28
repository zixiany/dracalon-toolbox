#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
翼爪龙联（Dracalon）小说推荐工具 —— 把 qidian_shelf.py 爬到的书架书单提交为「推荐收录」。

接口依据：https://www.dracalon.com/openapi/novel
  POST /v1/novel/recommend   （需凭证被授权 novel.recommend）
  GET  /v1/novel/taxonomy    （任意有效凭证）

重要说明：
  这套 OpenAPI **没有上传正文的接口**。recommend 接口接收的是
  书名 / 作者 / 来源链接 / 封面 / 简介 / 分类 / 标签 / 字数 / 连载状态，
  提交后进入人工审核（status=0），由站方决定是否收录。
  所以本工具做的是「推荐收录 + 带上封面和简介」，不是搬运章节正文。

配额与规则：
  * 新版接口：每个会员每天最多 30 条，按北京时间 0 点重置；撤回的不计，其余不论审核
    结果都计入。本工具默认按 30 条本地限额（daily_quota=30，填 0 表示本地不设上限，
    最终仍以服务端为准）；服务端返回「今日推荐次数已达上限」会自动中止并记录；
  * source_url 已收录 / 已在审核队列 / 本人被驳回后 7 天内，都会被拒；
  * 提交成功只代表进入待审核。

用法：
    python dracalon_upload.py taxonomy         # 拉分类法，生成分类映射模板
    python dracalon_upload.py plan             # 只预览将要提交的内容（不发请求）
    python dracalon_upload.py send             # 真正提交（默认每天最多 30 条）
    python dracalon_upload.py send --limit 2   # 只提交 2 条
    python dracalon_upload.py sign-demo        # 打印待签名串，排查签名问题

凭证来源优先级：命令行环境变量 > 配置文件。
    set DRACALON_AK=xxx
    set DRACALON_SK=xxx
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote

import requests

try:
    from dracalon_net import DEFAULT_UA, RateLimiter
except Exception:  # 兼容单独拷走文件的情况
    DEFAULT_UA = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )

    class RateLimiter:  # type: ignore
        def __init__(self, min_interval: float = 0.0):
            self.min_interval = min_interval

        def wait(self) -> float:
            return 0.0

_API_LIMITERS: dict[float, RateLimiter] = {}
_API_SESSION = None


def _api_limiter(interval: float) -> RateLimiter:
    key = max(0.0, float(interval or 0.0))
    limiter = _API_LIMITERS.get(key)
    if limiter is None:
        limiter = RateLimiter(key)
        _API_LIMITERS[key] = limiter
    return limiter


def _api_session():
    """API 也复用 Session：keep-alive + 统一 UA，避免被 WAF 当成 python-requests。"""
    global _API_SESSION
    if _API_SESSION is None:
        session = requests.Session()
        session.headers.update({
            "User-Agent": DEFAULT_UA,
            "Accept": "application/json",
            "Accept-Language": "zh-CN,zh;q=0.9",
            "Accept-Encoding": "gzip, deflate",
        })
        _API_SESSION = session
    return _API_SESSION

DEFAULT_CONFIG_PATH = "dracalon_config.json"
DEFAULT_STATE = "state/dracalon_submissions.jsonl"

DEFAULTS: dict[str, Any] = {
    "base_url": "https://openapi.dracalon.com",
    "access_key": "",
    "access_key_secret": "",
    "input": "out/新增但未上传_detail.json",
    "covers": "",
    "category_map": {},
    "tag_ids": [],
    "publish_status": 0,
    "intro_template": "《{title}》由{author}创作，起点中文网{category}作品，最新章节《{last_chapter}》。",
    "daily_quota": 30,
    "interval_seconds": 3.0,
    "api_min_interval": 0.6,
    "timeout_seconds": 25,
    "state_file": DEFAULT_STATE,
}

STATUS_MAP = {
    "连载": 1, "连载中": 1,
    "完结": 2, "已完结": 2, "完本": 2,
    "断更": 3,
    "暂停": 4, "暂停更新": 4,
}

AUTH_HINTS = {
    "40101": "缺少认证头",
    "40102": "AccessKey 无效",
    "40103": "签名校验失败",
    "40104": "AccessKey 已过期",
    "40105": "IP 不在白名单",
    "40106": "该凭证未授权 novel.recommend",
    "40107": "请求被判定为重放（nonce 重复）",
    "40108": "时间戳超出 ±300 秒",
    "40109": "AccessKey 已禁用",
    "40110": "凭证绑定的会员已被禁用",
    "42901": "请求频率过高",
    "40404": "接口未开放（路径或方法不对）",
    "50301": "服务暂不可用",
}


# --------------------------------------------------------------------------
# 签名与请求
# --------------------------------------------------------------------------
def canonical_query(params: Optional[dict[str, Any]]) -> str:
    """按键名排序 + RFC3986 编码。空格、斜杠都要转义，和签名串保持一致。"""
    if not params:
        return ""
    parts = []
    for key in sorted(params):
        value = params[key]
        if value is None:
            continue
        parts.append(f"{quote(str(key), safe='')}={quote(str(value), safe='')}")
    return "&".join(parts)


def build_signature(method: str, path: str, query: Optional[dict[str, Any]],
                    raw_body: str, ak: str, sk: str,
                    timestamp: str, nonce: str) -> tuple[str, str]:
    """返回 (canonical_string, signature)。"""
    cq = canonical_query(query)
    body_hash = hashlib.sha256(raw_body.encode("utf-8")).hexdigest()
    canonical = "\n".join([method.upper(), path, cq, body_hash, ak, timestamp, nonce])
    sig = hmac.new(sk.encode("utf-8"), canonical.encode("utf-8"), hashlib.sha256).hexdigest()
    return canonical, sig


def call_api(cfg: dict[str, Any], method: str, path: str,
             query: Optional[dict[str, Any]] = None,
             body: Optional[dict[str, Any]] = None,
             retries: int = 1) -> tuple[int, dict[str, Any]]:
    """按官方签名规范发请求，返回 (http_status, 响应 JSON)。

    签名失败最常见的原因是 body 被序列化了两次。这里先序列化成 raw，
    对 raw 求 sha256，再把同一份 raw 原样发出去。

    默认只重试 1 次，并受 `api_min_interval` 节流（默认 0.6 秒 ≈ 100 次/分钟，
    低于单个凭证 120 次/分钟的官方默认上限）。
    """
    ak = str(cfg["access_key"])
    sk = str(cfg["access_key_secret"])
    if not ak or not sk:
        raise SystemExit(
            "缺少凭证。请设置环境变量 DRACALON_AK / DRACALON_SK，"
            "或在 dracalon_config.json 里填 access_key / access_key_secret。"
        )
    base = str(cfg["base_url"]).rstrip("/")
    timeout = float(cfg.get("timeout_seconds") or 25)
    min_interval = float(cfg.get("api_min_interval") if cfg.get("api_min_interval") is not None else 0.6)
    ua = str(cfg.get("user_agent") or DEFAULT_UA)
    raw = "" if body is None else json.dumps(body, ensure_ascii=False, separators=(",", ":"))
    cq = canonical_query(query)

    last_exc: Optional[Exception] = None
    for attempt in range(retries + 1):
        _api_limiter(min_interval).wait()
        timestamp = str(int(time.time()))
        nonce = secrets.token_hex(8)
        _, sig = build_signature(method, path, query, raw, ak, sk, timestamp, nonce)
        headers = {
            "X-Access-Key": ak,
            "X-Timestamp": timestamp,
            "X-Nonce": nonce,
            "X-Signature": sig,
            "X-Sign-Method": "HMAC-SHA256",
            "Accept": "application/json",
            "User-Agent": ua,
        }
        if raw:
            headers["Content-Type"] = "application/json"
        url = f"{base}{path}" + (f"?{cq}" if cq else "")
        try:
            resp = _api_session().request(
                method, url,
                data=raw.encode("utf-8") if raw else None,
                headers=headers, timeout=timeout,
            )
        except Exception as exc:  # 网络错误
            last_exc = exc
            if attempt < retries:
                time.sleep(2 + attempt * 2)
                continue
            return 0, {"code": 0, "msg": f"网络错误：{exc}"}

        try:
            payload = resp.json()
        except Exception:
            payload = {"code": 0, "msg": f"响应不是 JSON（HTTP {resp.status_code}）：{resp.text[:200]}"}

        code = payload.get("code")
        if resp.status_code == 429 or str(code) == "42901":
            if attempt < retries:
                wait = 20 + attempt * 20
                print(f"  触发限流，{wait} 秒后重试……")
                time.sleep(wait)
                continue
        if resp.status_code >= 500 and attempt < retries:
            time.sleep(3 + attempt * 3)
            continue
        return resp.status_code, payload

    return 0, {"code": 0, "msg": f"请求失败：{last_exc}"}


# --------------------------------------------------------------------------
# 配置 / 数据载入
# --------------------------------------------------------------------------
def load_config(args) -> dict[str, Any]:
    cfg = dict(DEFAULTS)
    path = Path(args.config) if args.config else Path(DEFAULT_CONFIG_PATH)
    if path.exists():
        try:
            cfg.update(json.loads(path.read_text(encoding="utf-8-sig")))
        except Exception as exc:
            sys.exit(f"配置文件解析失败：{path}：{exc}")
    elif args.config:
        sys.exit(f"配置文件不存在：{path}")

    # GUI「设置」里保存的加密凭据：优先于明文配置，低于环境变量
    try:
        import secure_store

        creds = secure_store.load_credentials()
    except Exception:
        creds = {}
    if creds.get("access_key"):
        cfg["access_key"] = creds["access_key"]
    if creds.get("access_key_secret"):
        cfg["access_key_secret"] = creds["access_key_secret"]
    if creds.get("base_url"):
        cfg["base_url"] = creds["base_url"]

    # 环境变量优先级最高（便于临时覆盖 / CI）
    if os.environ.get("DRACALON_AK"):
        cfg["access_key"] = os.environ["DRACALON_AK"]
    if os.environ.get("DRACALON_SK"):
        cfg["access_key_secret"] = os.environ["DRACALON_SK"]
    return cfg


def _find_input_json() -> Optional[Path]:
    """out/ 下最近一次导出的书单；优先带 detail 的。"""
    out = Path("out")
    if not out.exists():
        return None
    files = [
        p for p in out.glob("*.json")
        if p.name != "dracalon_plan.json"
        and not p.name.endswith("_covers.json")
        and not p.name.startswith("dracalon_")
    ]
    detail = [p for p in files if p.stem.endswith("_detail")]
    base = [p for p in files if not p.stem.endswith("_detail")]
    pool = detail or base
    return max(pool, key=lambda p: p.stat().st_mtime) if pool else None


def load_books(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if not path.exists():
        found = _find_input_json()
        if found is None:
            sys.exit(f"找不到输入文件：{path}\n先运行：python qidian_shelf.py crawl --detail")
        print(f"没找到 {path}，改用最近一次导出：{found}")
        path = found
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
    except Exception as exc:
        sys.exit(f"输入文件解析失败：{path}：{exc}")
    books = doc.get("books") or []
    if not books:
        sys.exit(f"{path} 里没有 books 数据。")
    return doc, books


def load_covers(cfg: dict[str, Any], cli_covers: Optional[str]) -> dict[str, str]:
    path_str = cli_covers or cfg.get("covers") or ""
    if not path_str:
        return {}
    path = Path(path_str)
    if not path.exists():
        print(f"[warn] 封面清单不存在：{path}，改用书籍详情里的封面")
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in data.items() if v}
    except Exception as exc:
        print(f"[warn] 封面清单解析失败：{exc}")
        return {}


def load_taxonomy_cache(cfg: dict[str, Any]) -> Optional[dict[str, Any]]:
    path = Path(cfg.get("taxonomy_cache") or "state/dracalon_taxonomy.json")
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def fetch_taxonomy(cfg: dict[str, Any]) -> Optional[dict[str, Any]]:
    print("拉取分类法 /v1/novel/taxonomy ……")
    status, payload = call_api(cfg, "GET", "/v1/novel/taxonomy")
    if status == 200 and str(payload.get("code")) == "1":
        data = payload.get("data") or {}
        path = Path(cfg.get("taxonomy_cache") or "state/dracalon_taxonomy.json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  已缓存到 {path}")
        return data
    print(f"  失败：{describe_error(status, payload)}")
    return None


def describe_error(status: int, payload: dict[str, Any]) -> str:
    try:
        code = str(payload.get("code"))
    except Exception:
        code = "?"
    msg = str(payload.get("msg") or "")
    hint = AUTH_HINTS.get(code)
    rid = ""
    data = payload.get("data")
    if isinstance(data, dict) and data.get("request_id"):
        rid = f"，request_id={data['request_id']}"
    if hint:
        return f"HTTP {status} / code={code} {hint}（{msg}）{rid}"
    return f"HTTP {status} / code={code} {msg}{rid}".strip()


# --------------------------------------------------------------------------
# 账本（避免重复提交、统计每日配额）
# --------------------------------------------------------------------------
def load_ledger(path: Path) -> list[dict[str, Any]]:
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


def append_ledger(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")


def done_bids(ledger: list[dict[str, Any]]) -> set[str]:
    """已经处理过的书：成功的、重复的、已收录的，都不再重复浪费配额。"""
    keep = {"submitted", "exists", "duplicate", "cooldown"}
    return {str(r.get("bid")) for r in ledger if r.get("status") in keep and r.get("bid")}


def submitted_today(ledger: list[dict[str, Any]], today: str) -> int:
    return sum(1 for r in ledger if r.get("status") == "submitted" and r.get("date") == today)


# --------------------------------------------------------------------------
# 组装推荐内容
# --------------------------------------------------------------------------
def clean_text(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def clean_intro(text: str) -> str:
    """简介保留段落换行，只压缩行内空白。"""
    text = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t\u3000\xa0]+", " ", ln).strip() for ln in text.split("\n")]
    return "\n".join(ln for ln in lines if ln).strip()


def is_valid_image_url(url: Any) -> bool:
    """封面/附图地址：http(s) 绝对 URL，或以单个 "/" 开头的站内路径。"""
    s = str(url or "").strip()
    if s.startswith(("http://", "https://")):
        return True
    return s.startswith("/") and not s.startswith("//")


def normalize_attachments(values: Any, limit: int = 6) -> list[str]:
    """把附图字段统一成地址字符串列表（支持 str 或 {url, name, size}），最多 limit 张。"""
    if values is None:
        return []
    if not isinstance(values, (list, tuple)):
        values = [values]
    out: list[str] = []
    for item in values:
        if isinstance(item, dict):
            url = str(item.get("url") or "").strip()
        else:
            url = str(item or "").strip()
        if not is_valid_image_url(url) or url in out:
            continue
        out.append(url[:500])
        if len(out) >= limit:
            break
    return out


def resolve_category(chan_name: str, sub_cate: str, cfg: dict[str, Any],
                     taxonomy: Optional[dict[str, Any]]) -> Optional[str]:
    """把起点的「奇幻 / 另类幻想」映射到 Dracalon 的 category_id（字符串）。

    优先级：配置映射（可填 id 或 code）→ 分类 code 精确匹配 → 名称精确 → 名称包含。
    """
    mapping = cfg.get("category_map") or {}
    keys = [clean_text(sub_cate), clean_text(chan_name)]
    for key in keys:
        if not key:
            continue
        val = mapping.get(key)
        if val not in (None, ""):
            # 直接填的数字/字符串 ID 原样使用；填 code 的话继续去分类法里找
            sval = str(val).strip()
            if sval.isdigit():
                return sval

    if not taxonomy:
        return None
    cats = taxonomy.get("categories") or []

    def cat_id(cat: dict[str, Any]) -> Optional[str]:
        try:
            cid = cat.get("id")
            return str(cid).strip() if cid is not None and str(cid).strip() else None
        except Exception:
            return None

    for key in keys:
        if not key:
            continue
        for cat in cats:
            if str(cat.get("code") or "").lower() == key.lower():
                cid = cat_id(cat)
                if cid is not None:
                    return cid
        for cat in cats:
            if clean_text(cat.get("name")) == key:
                cid = cat_id(cat)
                if cid is not None:
                    return cid
        for cat in cats:
            name = clean_text(cat.get("name"))
            if name and (key in name or name in key):
                cid = cat_id(cat)
                if cid is not None:
                    return cid
    return None


def resolve_tags(detail: dict[str, Any], cfg: dict[str, Any],
                 taxonomy: Optional[dict[str, Any]], fuzzy: bool) -> list[str]:
    """配置里的 tag_ids + 起点标签和站内标签做匹配（默认只认精确同名），返回字符串 ID。"""
    ids: list[str] = []
    for raw in cfg.get("tag_ids") or []:
        s = str(raw if raw is not None else "").strip()
        if s and s not in ids:
            ids.append(s)

    if not taxonomy:
        return ids[:20]
    site_tags = taxonomy.get("tags") or []
    wanted = [clean_text(t) for t in (detail.get("tags") or [])]
    wanted += [clean_text(detail.get("sub_cate")), clean_text(detail.get("chan_name"))]
    wanted = [w for w in wanted if w]

    by_name = {clean_text(t.get("name")): t for t in site_tags}
    by_code = {str(t.get("code") or "").lower(): t for t in site_tags}
    for w in wanted:
        hit = by_name.get(w) or by_code.get(w.lower())
        if hit is None and fuzzy:
            hit = next(
                (t for t in site_tags
                 if clean_text(t.get("name")) and (w in clean_text(t.get("name")) or clean_text(t.get("name")) in w)),
                None,
            )
        if hit:
            tid = hit.get("id")
            tid_s = str(tid).strip() if tid is not None else ""
            if not tid_s or tid_s in ids:
                continue
            ids.append(tid_s)
            if len(ids) >= 20:
                break
    return ids[:20]


def map_publish_status(detail: dict[str, Any], cfg: dict[str, Any]) -> int:
    status = clean_text(detail.get("status"))
    if status:
        for key, value in STATUS_MAP.items():
            if key in status:
                return value
    try:
        return int(cfg.get("publish_status") or 0)
    except (TypeError, ValueError):
        return 0


def build_intro(row: dict[str, Any], detail: dict[str, Any], cfg: dict[str, Any]) -> str:
    intro = clean_intro(detail.get("intro"))
    if len(intro) >= 10:
        return intro[:5000]

    template = str(cfg.get("intro_template") or "")
    if not template:
        return ""
    text = (
        template.replace("{title}", clean_text(detail.get("title") or row.get("书名")))
        .replace("{author}", clean_text(detail.get("author") or row.get("作者")))
        .replace("{category}", clean_text(detail.get("chan_name") or row.get("分类")))
        .replace("{last_chapter}", clean_text(detail.get("latest_chapter") or row.get("最新章节")))
        .replace("{status}", clean_text(detail.get("status")))
    )
    text = clean_intro(text)
    return text if len(text) >= 10 else ""


def build_payload(row: dict[str, Any], detail: dict[str, Any], covers: dict[str, str],
                  cfg: dict[str, Any], taxonomy: Optional[dict[str, Any]],
                  fuzzy_tags: bool = False) -> tuple[Optional[dict[str, Any]], str]:
    """返回 (payload, 跳过原因)。payload 为 None 时表示这本书不能提交。"""
    bid = str(row.get("书号") or detail.get("book_id") or "")
    title = clean_text(detail.get("title") or row.get("书名"))
    if not title:
        return None, "缺书名"
    if not bid:
        return None, "缺书号"

    source_url = str(row.get("书籍链接") or detail.get("source_url") or "")
    if not source_url.startswith(("http://", "https://")):
        source_url = f"https://www.qidian.com/book/{bid}/"

    payload: dict[str, Any] = {
        "title": title[:200],
        "source_url": source_url[:500],
    }

    author = clean_text(detail.get("author") or row.get("作者"))
    if author:
        payload["author"] = author[:120]

    intro = build_intro(row, detail, cfg)
    if intro:
        payload["intro"] = intro

    cover = covers.get(bid) or str(detail.get("cover") or detail.get("cover_small") or "")
    if cover.startswith("//"):
        cover = "https:" + cover
    if is_valid_image_url(cover):
        payload["cover_image"] = cover[:500]

    cat_id = resolve_category(
        clean_text(detail.get("chan_name") or row.get("分类")),
        clean_text(detail.get("sub_cate")),
        cfg, taxonomy,
    )
    if cat_id:
        payload["category_id"] = str(cat_id)

    tag_ids = resolve_tags(detail, cfg, taxonomy, fuzzy_tags)
    if tag_ids:
        payload["tag_ids"] = [str(t) for t in tag_ids][:20]

    word_count = detail.get("word_count")
    try:
        word_count = int(word_count or 0)
    except (TypeError, ValueError):
        word_count = 0
    word_count = max(0, min(99999999, word_count))
    if word_count > 0:
        payload["word_count"] = word_count

    attachments = normalize_attachments(
        detail.get("attachments") or row.get("attachments") or cfg.get("attachments"), 6
    )
    if attachments:
        payload["attachments"] = attachments

    status = map_publish_status(detail, cfg)
    if status:
        payload["publish_status"] = status

    return payload, ""


# --------------------------------------------------------------------------
# 命令
# --------------------------------------------------------------------------
def cmd_taxonomy(args) -> int:
    cfg = load_config(args)
    data = fetch_taxonomy(cfg)
    if not data:
        return 1

    cats = data.get("categories") or []
    tags = data.get("tags") or []
    facets = data.get("facets") or []
    platforms = data.get("platforms") or []

    print(f"\n分类 {len(cats)} 个：")
    for c in cats:
        print(f"  id={str(c.get('id')):<6} code={str(c.get('code')):<22} {c.get('name')}")
    print(f"\n标签 {len(tags)} 个（按分组）：")
    for f in facets:
        print(f"  [{f.get('facet')}] {f.get('label')}: " + "、".join(
            f"{i.get('name')}({i.get('id')})" for i in (f.get("items") or [])
        ))
    if platforms:
        print("\n平台：" + "、".join(f"{p.get('name')}({p.get('code')})" for p in platforms))

    # 生成映射模板：键是起点常见分类，值留空待填（id 或 code）
    map_path = Path(args.map_out or "dracalon_category_map.json")
    existing = {}
    if map_path.exists():
        try:
            existing = json.loads(map_path.read_text(encoding="utf-8"))
        except Exception:
            existing = {}
    template = dict(existing)
    for name in ("奇幻", "轻小说", "玄幻", "都市", "仙侠", "历史", "科幻", "悬疑", "游戏", "体育"):
        template.setdefault(name, "")
    map_path.write_text(json.dumps(template, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n分类映射模板已写出：{map_path}")
    print("把值填成上面列出的 id（数字）或 code（字符串），再跑 plan/send。")
    return 0


def _select(books: list[dict[str, Any]], ledger: list[dict[str, Any]],
            args, cfg: dict[str, Any], respect_quota: bool = True
            ) -> tuple[list[dict[str, Any]], set[str], Optional[int]]:
    """挑出本次要处理的書，返回 (选中列表, 已跳过的 bid 集合, 今日剩余配额)。

    respect_quota=True 时，提交数量不超过今日剩余配额（真正发送时用）；
    预览时可以关掉，方便在配额用完后先看内容。
    """
    done = done_bids(ledger)
    today = date.today().isoformat()
    used = submitted_today(ledger, today)
    quota = int(cfg.get("daily_quota") or 0)
    # 0 = 本地不限制（最终仍受服务端 30 条/日 配额约束，超出会返回「今日推荐次数已达上限」）
    # 「今日推荐次数已达上限」，到时候按错误处理即可。
    remaining: Optional[int] = max(0, quota - used) if quota > 0 else None

    selected = []
    skipped = set()
    only = {x.strip() for x in str(getattr(args, "only", "") or "").split(",") if x.strip()}
    for row in books:
        bid = str(row.get("书号") or (row.get("detail") or {}).get("book_id") or "")
        if only and bid not in only:
            continue
        if bid in done and not getattr(args, "include_done", False):
            skipped.add(bid)
            continue
        selected.append(row)

    requested = getattr(args, "limit", None)
    limit: Optional[int] = max(0, int(requested)) if requested is not None else None
    if respect_quota and remaining is not None:
        limit = remaining if limit is None else min(limit, remaining)
    if limit is not None:
        selected = selected[:limit]
    return selected, skipped, remaining


def _row_bid(row: dict[str, Any]) -> str:
    return str(row.get("书号") or (row.get("detail") or {}).get("book_id") or "")


def _render_plan(payloads: list[dict[str, Any]], remaining: Optional[int], total: int) -> None:
    quota_text = f"今日剩余配额 {remaining} 条" if remaining is not None else "未设每日上限"
    print(f"\n本次准备提交 {len(payloads)} 本；{quota_text}；账本里还有 {total} 本待处理。\n")
    for i, item in enumerate(payloads, 1):
        print(f"[{i}] {item['payload'].get('title')}")
        print(json.dumps(item["payload"], ensure_ascii=False, indent=2))
        print()


def cmd_plan(args) -> int:
    cfg = load_config(args)
    doc, books = load_books(Path(args.input or cfg["input"]))
    covers = load_covers(cfg, args.covers)
    taxonomy = load_taxonomy_cache(cfg)
    if taxonomy is None:
        print("[提示] 还没有分类法缓存，分类/标签会留空。先跑 taxonomy 可以补上。\n")

    ledger = load_ledger(Path(cfg.get("state_file") or DEFAULT_STATE))
    selected, skipped, remaining = _select(books, ledger, args, cfg, respect_quota=False)

    payloads = []
    for row in selected:
        detail = row.get("detail") or {}
        payload, reason = build_payload(row, detail, covers, cfg, taxonomy, args.fuzzy_tags)
        if payload is None:
            print(f"[skip] {row.get('书名') or '?'}：{reason}")
            continue
        payloads.append({"bid": _row_bid(row), "payload": payload})

    if not payloads:
        print("没有可提交的书（可能都提交过了，或今日配额已用完）。")
        return 3 if (remaining is not None and remaining <= 0) else 0

    if remaining is not None and remaining <= 0:
        print(f"[注意] 今日 {cfg.get('daily_quota')} 条配额已用完，下面只是预览；要到明天才能发。\n")

    _render_plan(payloads, remaining, len(books) - len(skipped))
    quota = int(cfg.get("daily_quota") or 0)
    if quota > 0:
        days = (len(books) - len(skipped) + quota - 1) // quota
        print(f"按每天 {quota} 条配额，剩余书单大约需要 {days} 天提交完。")
    else:
        print("未设每日上限（配置里 daily_quota=0），确认无误可以一次全部提交。")
    print("确认无误后运行：python dracalon_upload.py send")

    if args.save:
        out = Path("out/dracalon_plan.json")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payloads, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"预览内容已保存：{out}")
    return 0


def cmd_send(args) -> int:
    cfg = load_config(args)
    doc, books = load_books(Path(args.input or cfg["input"]))
    covers = load_covers(cfg, args.covers)
    taxonomy = load_taxonomy_cache(cfg)
    if taxonomy is None:
        print("[提示] 没有分类法缓存，分类/标签会留空（不影响提交）。\n")

    state_path = Path(cfg.get("state_file") or DEFAULT_STATE)
    ledger = load_ledger(state_path)
    selected, skipped, remaining = _select(books, ledger, args, cfg)

    if remaining is not None and remaining <= 0:
        print(f"今日配额已用完（{cfg.get('daily_quota')} 条/天），明天再来。")
        return 3
    if not selected:
        print("没有需要提交的书。")
        return 0

    if remaining is None:
        print(f"本次提交 {len(selected)} 本（未设每日上限）。")
    else:
        print(f"本次提交 {len(selected)} 本，今日剩余配额 {remaining} 条。")
    interval = float(cfg.get("interval_seconds") or 3.0)
    ok = skip = fail = 0
    stop_reason = ""

    for idx, row in enumerate(selected, 1):
        bid = _row_bid(row)
        detail = row.get("detail") or {}
        payload, reason = build_payload(row, detail, covers, cfg, taxonomy, args.fuzzy_tags)
        if payload is None:
            print(f"[{idx}] 跳过：{reason}")
            skip += 1
            continue

        title = payload.get("title")
        print(f"[{idx}/{len(selected)}] 提交《{title}》… ", end="", flush=True)
        status, resp = call_api(cfg, "POST", "/v1/novel/recommend", body=payload)
        code = resp.get("code")
        msg = str(resp.get("msg") or "")
        request_id = ""
        data = resp.get("data")
        if isinstance(data, dict):
            request_id = str(data.get("request_id") or "")

        record = {
            "time": datetime.now().isoformat(timespec="seconds"),
            "date": date.today().isoformat(),
            "bid": bid,
            "title": title,
            "status": "error",
            "code": code,
            "msg": msg,
            "request_id": request_id,
        }

        if status == 200 and str(code) == "1":
            ok += 1
            record["status"] = "submitted"
            print("已进入待审核")
        elif str(code) in ("40101", "40102", "40103", "40104", "40105",
                           "40106", "40107", "40108", "40109", "40110"):
            fail += 1
            record["status"] = "error"
            print("鉴权失败")
            stop_reason = describe_error(status, resp)
        elif "今日推荐次数已达上限" in msg:
            record["status"] = "error"
            print("今日配额已用完")
            stop_reason = "今日推荐次数已达上限"
        elif "已存在于站内" in msg:
            skip += 1
            record["status"] = "exists"
            print("站内已收录")
        elif "已推荐过" in msg or "审核队列" in msg:
            skip += 1
            record["status"] = "duplicate"
            print("之前已提交过")
        elif "冷静期" in msg:
            skip += 1
            record["status"] = "cooldown"
            print("在冷静期内")
        else:
            fail += 1
            record["status"] = "error"
            print(f"失败：{msg or '未知错误'}")
            if str(code) == "0" and "标签" in msg:
                # 标签无效时去掉标签重试一次
                payload.pop("tag_ids", None)
                print("  去掉 tag_ids 后重试一次 … ", end="", flush=True)
                status2, resp2 = call_api(cfg, "POST", "/v1/novel/recommend", body=payload)
                if str(resp2.get("code")) == "1":
                    ok += 1
                    fail -= 1
                    record.update(status="submitted", code=1, msg=str(resp2.get("msg") or ""))
                    print("成功")
                else:
                    print("仍然失败：", resp2.get("msg"))

        append_ledger(state_path, record)
        if stop_reason:
            break
        if idx < len(selected):
            time.sleep(interval)

    print(f"\n完成：成功 {ok}，跳过 {skip}，失败 {fail}。账本：{state_path}")
    if stop_reason:
        print("已中止：" + stop_reason)
        return 4
    return 0 if fail == 0 else 1


def cmd_sign_demo(args) -> int:
    cfg = load_config(args)
    path = "/v1/novel/taxonomy"
    ts = "1700000000"
    nonce = "0123456789abcdef"
    canonical, sig = build_signature(
        "GET", path, {}, "", str(cfg.get("access_key") or "AK_DEMO"),
        str(cfg.get("access_key_secret") or "SK_DEMO"), ts, nonce,
    )
    print("待签名串（7 行，\\n 连接）：")
    print("-" * 60)
    print(canonical)
    print("-" * 60)
    print("签名（HMAC-SHA256，小写 hex）：")
    print(sig)
    print("\n注意：timestamp / nonce 每次请求都要变，这里只是演示算法。")
    return 0


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="翼爪龙联小说推荐工具（提交书架书单，不是上传正文）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add_common(sp):
        sp.add_argument("--config", default=None,
                        help="配置文件路径（默认 dracalon_config.json，不存在则用内置默认值）")
        sp.add_argument("--input", default=None, help="qidian_shelf.py 导出的 JSON（含 detail）")
        sp.add_argument("--covers", default=None, help="封面清单 JSON（bid -> url）")
        sp.add_argument("--limit", type=int, default=None, help="本次最多提交几本")
        sp.add_argument("--only", default="", help="只处理这些书号，逗号分隔")
        sp.add_argument("--include-done", action="store_true", help="已提交过的也重新处理")
        sp.add_argument("--fuzzy-tags", action="store_true", help="标签用包含匹配（更宽松）")

    sp = sub.add_parser("taxonomy", help="拉分类法并生成分类映射模板")
    add_common(sp)
    sp.add_argument("--map-out", default="dracalon_category_map.json", help="映射模板输出路径")

    sp = sub.add_parser("plan", help="预览将要提交的内容，不发请求")
    add_common(sp)
    sp.add_argument("--save", action="store_true", help="把预览内容存到 out/dracalon_plan.json")

    sp = sub.add_parser("send", help="真正提交推荐（默认每天最多 30 条）")
    add_common(sp)

    sp = sub.add_parser("sign-demo", help="打印待签名串，排查签名问题")
    sp.add_argument("--config", default=None, help="配置文件路径")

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
    if args.cmd == "sign-demo":
        return cmd_sign_demo(args)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())