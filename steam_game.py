#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Steam 商店页解析：把一款游戏的名称、封面、简介、截图、开发商等信息抓成结构化数据。

只解析商店页上的公开信息，不碰客户端、不碰库、不下载游戏内容。
一次只处理一个 appid（符合"一次一个游戏"的用法）。

命令行：
    python steam_game.py fetch https://store.steampowered.com/app/3966510/
    python steam_game.py fetch 3966510 --max-shots 6 -o out/game.json
    python steam_game.py fetch https://steamcommunity.com/sharedfiles/filedetails/?id=3362756221 -o out/workshop.json
    python steam_game.py parse "Steam 上的 喂龙高手.html" --max-shots 6 -o out/game.json
    python steam_game.py parse "Steam 创意工坊__Animated Dragon Portrait.html" -o out/workshop.json

界面会用 fetch_game() / fetch_workshop() / parse_steam_html() / parse_workshop_html()。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

STEAM_APP_RE = re.compile(r"/app/(\d+)")
WORKSHOP_ID_RE = re.compile(r"[?&]id=(\d+)")
WORKSHOP_URL = "https://steamcommunity.com/sharedfiles/filedetails/?id={item_id}"
STORE_URL = "https://store.steampowered.com/app/{appid}/"

try:
    from dracalon_net import DEFAULT_UA as UA
except Exception:
    UA = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )

TRADEMARK_RE = re.compile(r"[™®©]")

_STEAM_VERIFY = True
_STORE_SESSION = None
_WORKSHOP_SESSION = None


class SteamError(RuntimeError):
    pass


def name_variants(name: str) -> list[str]:
    """把 Steam 名称拆成查重用的别名。

    Steam 商店名常见「英文™ / 日文」这种多段写法，站内却可能是民间中文译名，
    例如 `Angels with Scaly Wings™ / 鱗羽の天使` ↔ 站内《鳞翼天使》。
    这里只做保守拆分：按 /、|、｜ 和换行切段，去掉商标符号，保留原串。
    """
    raw = str(name or "").strip()
    if not raw:
        return []
    parts = re.split(r"\s*[/|｜]\s*|\n+", raw)
    out: list[str] = []
    for part in [raw] + parts:
        p = TRADEMARK_RE.sub("", part)
        p = re.sub(r"\s+", " ", p).strip(" -–—·・")
        if len(p) >= 2 and p not in out:
            out.append(p)
    return out[:8]


def is_workshop_url(text: str) -> bool:
    s = str(text or "").strip().lower()
    return "steamcommunity.com" in s and (
        "sharedfiles/filedetails" in s or "workshop/filedetails" in s
    )


def parse_workshop_id(text: str) -> str:
    s = str(text or "").strip()
    m = WORKSHOP_ID_RE.search(s)
    if m:
        return m.group(1)
    if s.isdigit():
        return s
    raise SteamError(f"认不出创意工坊 id：{text}")


def parse_app_id(text: str) -> str:
    """从商店链接、app/数字、纯数字里取出 appid。"""
    text = (text or "").strip()
    m = STEAM_APP_RE.search(text)
    if m:
        return m.group(1)
    if text.isdigit():
        return text
    raise SteamError(f"认不出 appid：{text}")


def _clean_lines(text: str, limit: int = 5000) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    out: list[str] = []
    for line in text.split("\n"):
        line = re.sub(r"[ \t\u3000\xa0]+", " ", line).strip()
        if line:
            out.append(line)
    return "\n".join(out)[:limit]


def _clean_description(node) -> str:
    """把「关于此游戏」洗成纯文本：去掉图片、标题，保留段落和列表。

    不能直接 get_text("\n")，否则行内 <span>/<a> 也会被拆成换行，
    中文句子会被切碎。这里只给块级元素补换行，行内元素保持连续。
    """
    from bs4 import BeautifulSoup

    # 复制一份，避免破坏原 soup
    frag = BeautifulSoup(str(node), "lxml")
    body = frag.select_one("#game_area_description") or frag
    for tag in body.find_all("img"):
        tag.decompose()
    for tag in body.find_all(["h1", "h2", "h3"]):
        tag.decompose()
    for tag in body.find_all("br"):
        tag.replace_with("\n")
    for tag in body.find_all(["p", "div", "li", "ul", "ol", "tr"]):
        tag.insert_before("\n")
        tag.insert_after("\n")
    for li in body.find_all("li"):
        li.insert_before("• ")
    return _clean_lines(body.get_text(""))


def _extract_social_links(soup) -> list[dict[str, str]]:
    """抓 Steam 商店页「外部链接」区：Discord / X / YouTube / 官网 等。

    Steam 会把这些链接套一层 steamcommunity.com/linkfilter?u=...，
    真实地址在 data-tooltip-text 或 u 参数里。
    """
    from urllib.parse import parse_qs, urlparse

    from bs4 import BeautifulSoup

    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for a in soup.select("a.linkbar[href]"):
        classes = a.get("class") or []
        if "responsive_chevron_right" in classes:
            continue  # 商店站内导航（新闻、讨论区），不是外部链接

        href = (a.get("href") or "").strip()
        url = (a.get("data-tooltip-text") or "").strip()
        if not url and "linkfilter" in href:
            q = parse_qs(urlparse(href).query).get("u")
            if q:
                url = q[0]
        if not url and href.startswith(("http://", "https://")) and "steamcommunity.com" not in href:
            url = href
        if not url.startswith(("http://", "https://")):
            continue
        if url in seen:
            continue

        name = ""
        span = a.select_one("span.social_account")
        if span:
            name = span.get_text(strip=True)
        if not name:
            # 例如「访问网站」，文字直接写在 a 里，带一个 ico_external_link 图片
            clone = BeautifulSoup(str(a), "lxml")
            for im in clone.find_all("img"):
                im.decompose()
            name = re.sub(r"\s+", " ", clone.get_text(" ", strip=True)).strip()
        if not name:
            name = urlparse(url).netloc
        seen.add(url)
        out.append({"name": name, "url": url})
    return out


def parse_steam_html(html: str, appid: Optional[str] = None) -> dict[str, Any]:
    """解析 Steam 商店页。找不到游戏名时抛 SteamError（通常是年龄门/失效页）。"""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "lxml")

    name_el = soup.select_one("#appHubAppName") or soup.select_one(".apphub_AppName")
    if name_el is None:
        if "agecheck" in html or "年龄" in html or "mature" in html.lower():
            raise SteamError("这是年龄验证页，需要带 cookie 重新请求")
        raise SteamError("页面里没找到游戏名，可能不是商店页或被拦截")

    name = name_el.get_text(strip=True)

    cover = ""
    img = soup.select_one("img.game_header_image_full")
    if img:
        cover = (img.get("src") or "").strip()
    if not cover:
        meta = soup.find("meta", attrs={"property": "og:image"})
        if meta:
            cover = (meta.get("content") or "").strip()

    desc_el = soup.select_one("#game_area_description")
    intro = _clean_description(desc_el) if desc_el else ""

    screenshots: list[str] = []
    car = soup.select_one('[data-featuretarget="gamehighlight-desktopcarousel"]')
    if car:
        try:
            props = json.loads(car.get("data-props") or "{}")
            for shot in props.get("screenshots") or []:
                url = shot.get("full") or shot.get("standard") or shot.get("thumbnail")
                if not url:
                    continue
                url = url.split("?")[0]
                if url not in screenshots:
                    screenshots.append(url)
        except Exception:
            pass

    devs: list[str] = []
    dev_el = soup.select_one("#developers_list")
    if dev_el:
        devs = [a.get_text(strip=True) for a in dev_el.select("a") if a.get_text(strip=True)]

    pubs: list[str] = []
    for row in soup.select("div.dev_row"):
        if row.select_one("#developers_list"):
            continue
        for a in row.select("a"):
            text = a.get_text(strip=True)
            if text and text not in pubs:
                pubs.append(text)

    release = ""
    rd = soup.select_one(".release_date .date")
    if rd:
        release = re.sub(r"\s+", " ", rd.get_text(" ", strip=True)).strip()

    tags: list[str] = []
    for a in soup.select("a.app_tag"):
        classes = a.get("class") or []
        if "add_button" in classes:
            continue
        text = re.sub(r"\s+", " ", a.get_text(" ", strip=True)).strip()
        if text and text not in tags:
            tags.append(text)

    platforms: list[str] = []
    for cls, code in (("win", "windows"), ("mac", "macos"), ("linux", "linux")):
        if soup.select_one(f".platform_img.{cls}") and code not in platforms:
            platforms.append(code)

    if not platforms:
        platforms = ["windows"]

    real_appid = appid or ""
    if not real_appid:
        m = re.search(r"store\.steampowered\.com/app/(\d+)", html)
        real_appid = m.group(1) if m else ""

    return {
        "source_type": "game",
        "app_id": str(real_appid),
        "name": name,
        "name_aliases": name_variants(name),
        "cover": cover,
        "intro": intro,
        "screenshots": screenshots,
        "developers": devs,
        "publishers": pubs,
        "release_date_text": release,
        "tags": tags,
        "platforms": platforms,
        "social_links": _extract_social_links(soup),
        "store_url": STORE_URL.format(appid=real_appid) if real_appid else "",
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
    }


def parse_workshop_html(html: str, item_id: Optional[str] = None) -> dict[str, Any]:
    """解析 Steam 创意工坊物品页（MOD）。

    返回的 dict 与 parse_steam_html 兼容，另带：
      kind="mod"、workshop_id、workshop_url、host_game_name、host_appid、host_store_url
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "lxml")
    title_el = soup.select_one(".workshopItemTitle") or soup.select_one("#workshopItemTitle")
    if title_el is None:
        low = html.lower()
        if "steamcommunity.com" in low and ("sign in" in low or "登录" in html):
            raise SteamError("创意工坊页面要求登录，当前无法读取")
        raise SteamError("页面里没找到创意工坊标题，可能不是创意工坊页面")
    name = title_el.get_text(" ", strip=True)

    wid = str(item_id or "")
    if not wid:
        m = WORKSHOP_ID_RE.search(html)
        wid = m.group(1) if m else ""
    workshop_url = WORKSHOP_URL.format(item_id=wid) if wid else ""

    desc_el = soup.select_one(".workshopItemDescription") or soup.select_one("#highlightContent")
    intro = _clean_description(desc_el) if desc_el else ""

    cover = ""
    meta = soup.find("meta", attrs={"property": "og:image"})
    if meta:
        cover = (meta.get("content") or "").strip()
    if not cover:
        img = soup.select_one("img#previewImage") or soup.select_one("img.workshopItemPreviewImageEnlargeable")
        src = (img.get("src") or "").strip() if img else ""
        if src.startswith(("http://", "https://")):
            cover = src

    host_name = ""
    apphub = soup.select_one(".apphub_AppName")
    if apphub:
        host_name = apphub.get_text(" ", strip=True)
    host_appid = ""
    bc = soup.select_one(".breadcrumbs")
    if bc:
        first = bc.select_one("a[href*='steamcommunity.com/app/']")
        if first:
            m = re.search(r"/app/(\d+)", first.get("href") or "")
            if m:
                host_appid = m.group(1)
            if not host_name:
                host_name = first.get_text(" ", strip=True)

    author = ""
    fb = soup.select_one(".friendBlockContent")
    if fb:
        author = re.sub(
            r"\s*(离线|在线|游戏中|Offline|Online|In-Game)\s*$", "",
            fb.get_text(" ", strip=True),
        ).strip()

    tags: list[str] = []
    for a in soup.select("a[href*='requiredtags']"):
        text = a.get_text(" ", strip=True)
        if text and text not in tags:
            tags.append(text)

    lefts = [x.get_text(" ", strip=True) for x in soup.select(".detailsStatsContainerLeft .detailsStatLeft")]
    rights = [x.get_text(" ", strip=True) for x in soup.select(".detailsStatsContainerRight .detailsStatRight")]
    stats = dict(zip(lefts, rights))
    posted = stats.get("发表于") or stats.get("Posted") or ""
    updated = stats.get("更新日期") or stats.get("Updated") or ""

    social_links = [{"name": "Steam 创意工坊", "url": workshop_url}] if workshop_url else []
    return {
        "source_type": "workshop",
        "kind": "mod",
        "workshop_id": wid,
        "workshop_url": workshop_url,
        "app_id": "",
        "host_appid": host_appid,
        "host_store_url": STORE_URL.format(appid=host_appid) if host_appid else "",
        "host_game_name": host_name,
        "name": name,
        "name_aliases": name_variants(name),
        "cover": cover,
        "intro": intro,
        "screenshots": [],
        "developers": [],
        "publishers": [],
        "release_date_text": "",
        "workshop_posted": posted,
        "workshop_updated": updated,
        "authors": [author] if author else [],
        "tags": tags,
        "platforms": [],
        "social_links": social_links,
        "store_url": "",
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
    }


def fetch_workshop(source: str, timeout: int = 25) -> dict[str, Any]:
    """抓取一个 Steam 创意工坊物品（MOD）。source 可以是链接或物品 id。"""
    import requests

    item_id = parse_workshop_id(source)
    session = _workshop_session()
    url = WORKSHOP_URL.format(item_id=item_id)
    html = _request_html(session, url, timeout=timeout, what="Steam 创意工坊页")
    game = parse_workshop_html(html, item_id=item_id)
    game["workshop_url"] = url
    if game.get("social_links"):
        game["social_links"] = [{"name": "Steam 创意工坊", "url": url}]
    return game


def _store_session():
    """进程内复用商店会话（cookies + keep-alive），减少 TLS 握手。"""
    global _STORE_SESSION
    if _STORE_SESSION is None:
        import requests

        session = requests.Session()
        session.headers.update({
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
        })
        session.cookies.update({
            "birthtime": "628956001",
            "mature_content": "1",
            "wants_mature_content": "1",
            "lastagecheckage": "1-0-1989",
        })
        _STORE_SESSION = session
    return _STORE_SESSION


def _workshop_session():
    global _WORKSHOP_SESSION
    if _WORKSHOP_SESSION is None:
        import requests

        session = requests.Session()
        session.headers.update({
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
        })
        _WORKSHOP_SESSION = session
    return _WORKSHOP_SESSION


def _request_html(session, url: str, timeout: int = 25, what: str = "Steam 页面") -> str:
    """GET 一个公开页面；证书链不被 Python 信任时退回 verify=False。

    一旦确认本机证书链有问题，本进程后续请求直接跳过校验，避免每次首请求都
    先失败一次（用户看到的就是「每次抓取都多等 0.3~1 秒」）。
    """
    global _STEAM_VERIFY
    if _STEAM_VERIFY:
        try:
            resp = session.get(url, timeout=timeout)
        except Exception as exc:
            text = str(exc)
            if "CERTIFICATE_VERIFY_FAILED" in text or "SSL" in text:
                try:
                    import urllib3

                    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
                except Exception:
                    pass
                _STEAM_VERIFY = False
                print(f"[warn] {what} 证书校验失败，后续改用不校验证书的方式读取公开页面")
                try:
                    resp = session.get(url, timeout=timeout, verify=False)
                except Exception as exc2:
                    raise SteamError(f"请求失败：{exc2}") from exc2
            else:
                raise SteamError(f"请求失败：{exc}") from exc
    else:
        try:
            resp = session.get(url, timeout=timeout, verify=False)
        except Exception as exc:
            raise SteamError(f"请求失败：{exc}") from exc
    if resp.status_code != 200:
        raise SteamError(f"HTTP {resp.status_code}：{url}")
    return resp.text


def fetch_page(appid: str, lang: str = "schinese", timeout: int = 25) -> str:
    """请求商店页；带上年龄 cookie，避免成人向游戏卡在年龄门。"""
    session = _store_session()
    url = STORE_URL.format(appid=appid) + f"?l={lang}"
    return _request_html(session, url, timeout=timeout, what="Steam 商店页")


def fetch_game(appid_or_url: str, lang: str = "schinese", max_shots: int = 6) -> dict[str, Any]:
    appid = parse_app_id(appid_or_url)
    html = fetch_page(appid, lang=lang)
    game = parse_steam_html(html, appid=appid)
    game["store_url"] = STORE_URL.format(appid=appid)
    game["screenshots_total"] = len(game.get("screenshots") or [])
    game["screenshots"] = game["screenshots"][: max(0, int(max_shots))]
    return game


def load_game(source: str, max_shots: int = 6) -> dict[str, Any]:
    """source 可以是本地 HTML 文件、商店链接、创意工坊链接或 appid。"""
    path = Path(source)
    if path.exists() and path.is_file():
        html = path.read_text(encoding="utf-8", errors="replace")
        if "workshopItemTitle" in html or "steamcommunity.com/sharedfiles/filedetails" in html:
            game = parse_workshop_html(html)
            game["screenshots_total"] = 0
            return game
        game = parse_steam_html(html)
        game["screenshots_total"] = len(game.get("screenshots") or [])
        game["screenshots"] = game["screenshots"][: max(0, int(max_shots))]
        return game
    if is_workshop_url(source):
        game = fetch_workshop(source)
        game["screenshots_total"] = 0
        return game
    return fetch_game(source, max_shots=max_shots)


def main(argv: Optional[list[str]] = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    ap = argparse.ArgumentParser(description="Steam 商店页解析（一次一款游戏）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    for name in ("fetch", "parse"):
        sp = sub.add_parser(name)
        sp.add_argument("source", help="商店链接 / 创意工坊链接 / appid / 本地 HTML 文件")
        sp.add_argument("--max-shots", type=int, default=6, help="最多保留几张截图（0-8）")
        sp.add_argument("-o", "--out", default="", help="输出 JSON 路径")

    args = ap.parse_args(argv)
    try:
        game = load_game(args.source, max_shots=max(0, min(8, args.max_shots)))
    except SteamError as exc:
        print(f"失败：{exc}")
        return 1

    out = Path(args.out) if args.out else Path("out") / f"steam_{game.get('app_id') or game.get('workshop_id') or 'game'}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(game, ensure_ascii=False, indent=2), encoding="utf-8")

    if game.get("source_type") == "workshop":
        print(f"{game['name']}（创意工坊 {game.get('workshop_id') or '?'}，所属游戏：{game.get('host_game_name') or '?'}）")
    else:
        print(f"{game['name']}（appid {game['app_id']}）")
    print(f"  封面: {game['cover']}")
    print(f"  简介: {len(game['intro'])} 字")
    print(f"  截图: {len(game['screenshots'])}/{game.get('screenshots_total', 0)} 张")
    print(f"  开发/发行: {', '.join(game['developers']) or '-'} / {', '.join(game['publishers']) or '-'}")
    print(f"  发售: {game['release_date_text'] or '-'}；平台: {', '.join(game['platforms'])}")
    print(f"  标签: {'、'.join(game['tags'][:8]) or '-'}")
    print(f"已写出：{out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())