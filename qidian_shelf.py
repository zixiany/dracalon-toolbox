#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
起点中文网「我的书架」分组导出工具。

用途：把你自己账号下面某个书架分组（例如「新增但未上传」）里的书导出成
CSV / JSON / XLSX，方便整理、备份、导入其他书单工具。

设计原则（"无恶意"）：
  * 只读取你自己账号的书架列表页，不碰正文、不碰付费内容；
  * 使用真实浏览器 + 你自己的登录态，不伪造、不绕过登录；
  * 单次运行只发 1~2 个页面请求，页间有随机延时，不做并发、不做批量刷；
  * 不写入站点任何数据（不改分组、不置顶、不删除），只读。

用法：
    python qidian_shelf.py login                 # 第一次：弹出浏览器扫码登录
    python qidian_shelf.py groups                # 列出所有分组名和 ID
    python qidian_shelf.py crawl                 # 抓默认分组「新增但未上传」
    python qidian_shelf.py crawl -g 27842109     # 按分组 ID 抓
    python qidian_shelf.py crawl -g 年更 -f csv  # 按分组名抓，只出 CSV
    python qidian_shelf.py parse 书架.html       # 解析已经"另存为"的页面

依赖：Python 3.9+，playwright（pip install playwright），本机装有 Chrome 或 Edge。
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import re
import sys
import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional
from xml.sax.saxutils import escape as xml_escape

try:
    from dracalon_net import DEFAULT_UA as DETAIL_UA
except Exception:
    DETAIL_UA = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )

BASE = "https://my.qidian.com"
BOOKCASE = BASE + "/bookcase"
M_BOOK = "https://m.qidian.com/book/{bid}/"
DEFAULT_GROUP = "新增但未上传"
DEFAULT_PROFILE = ".qidian-profile"

UA_ZH = "zh-CN"

# 表格列（顺序即输出顺序）
COLUMNS = [
    "序号", "书名", "书号", "分类", "作者", "作者号",
    "最新章节", "章节号", "更新时间", "阅读状态", "阅读进度",
    "置顶", "VIP", "书籍链接", "最新章节链接",
]


# --------------------------------------------------------------------------
# 数据结构
# --------------------------------------------------------------------------
@dataclass
class Book:
    index: int = 0
    name: str = ""
    bid: str = ""
    category: str = ""
    author: str = ""
    author_id: str = ""
    last_chapter: str = ""
    chapter_id: str = ""
    update_time: str = ""
    read_status: str = ""      # 有更新 / 无更新 / 尚未阅读
    read_to: str = ""          # 读至第 N 章
    is_top: bool = False
    is_vip: bool = False

    @property
    def book_url(self) -> str:
        return f"https://www.qidian.com/book/{self.bid}/"

    @property
    def chapter_url(self) -> str:
        if self.bid and self.chapter_id:
            return f"https://www.qidian.com/chapter/{self.bid}/{self.chapter_id}/"
        return ""

    def as_row(self) -> list[Any]:
        return [
            self.index, self.name, self.bid, self.category, self.author, self.author_id,
            self.last_chapter, self.chapter_id, self.update_time, self.read_status,
            self.read_to, "是" if self.is_top else "", "是" if self.is_vip else "",
            self.book_url, self.chapter_url,
        ]

    def as_dict(self) -> dict[str, Any]:
        return {
            "序号": self.index,
            "书名": self.name,
            "书号": self.bid,
            "分类": self.category,
            "作者": self.author,
            "作者号": self.author_id,
            "最新章节": self.last_chapter,
            "章节号": self.chapter_id,
            "更新时间": self.update_time,
            "阅读状态": self.read_status,
            "阅读进度": self.read_to,
            "置顶": self.is_top,
            "VIP": self.is_vip,
            "书籍链接": self.book_url,
            "最新章节链接": self.chapter_url,
        }


@dataclass
class Shelf:
    group_name: str = ""
    gid: str = ""
    total: int = 0
    books: list[Book] = field(default_factory=list)
    source: str = ""

    def dedup(self) -> None:
        seen: set[str] = set()
        out: list[Book] = []
        for b in self.books:
            if b.bid and b.bid in seen:
                continue
            seen.add(b.bid)
            b.index = len(out) + 1
            out.append(b)
        self.books = out


# --------------------------------------------------------------------------
# HTML 解析
# --------------------------------------------------------------------------
def _text(el) -> str:
    return el.get_text(" ", strip=True) if el is not None else ""


def _attr(el, name: str) -> str:
    if el is None:
        return ""
    v = el.get(name) or ""
    return v.strip() if isinstance(v, str) else ""


def parse_sidebar_groups(html: str) -> list[dict[str, str]]:
    """从书架页左侧栏解析出自建分组：名称 + gid。"""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "lxml")
    groups: list[dict[str, str]] = []
    seen: set[str] = set()
    for a in soup.select("a.sideBar-list-a[href]"):
        href = _attr(a, "href")
        m = re.search(r"/bookcase/(\d+)/?$", href)
        if not m:
            continue
        gid = m.group(1)
        if gid in seen:
            continue
        seen.add(gid)
        name = _attr(a, "title") or _text(a)
        groups.append({"name": name, "gid": gid, "url": f"{BASE}/bookcase/{gid}"})
    return groups


def _status_from_link(link) -> tuple[str, str]:
    """返回 (阅读状态, 阅读进度)。"""
    if link is None:
        return "", ""
    cls = " ".join(link.get("class") or [])
    label = _text(link)
    title = _attr(link, "title")
    if "gray-unread" in cls or label == "尚未阅读":
        status = "尚未阅读"
    elif "yesReadStatus" in cls or label == "有更新":
        status = "有更新"
    elif "noReadStatus" in cls or label == "无更新":
        status = "无更新"
    else:
        status = label
    read_to = ""
    if title.startswith("读至"):
        read_to = title[2:].strip()
    return status, read_to


def parse_shelf_html(html: str, source: str = "") -> Shelf:
    """解析书架分组页的 HTML（在线页面或另存为的页面都适用）。"""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "lxml")

    title_el = soup.select_one("#shelfTitle")
    shelf = Shelf(
        group_name=_text(title_el),
        gid=_attr(title_el, "data-gid"),
        source=source,
    )
    total_el = soup.select_one("#elMoTotal")
    if total_el is not None and _text(total_el).isdigit():
        shelf.total = int(_text(total_el))
    table = soup.select_one("#shelfTable")
    if table is None:
        return shelf
    if not shelf.total:
        cnt = _attr(table, "data-count")
        shelf.total = int(cnt) if cnt.isdigit() else 0

    for row in table.select("tbody > tr"):
        b = Book()
        b.bid = _attr(row.select_one("td.col1 input[name=bookname]"), "value")

        name_a = row.select_one("td.col2 b a[data-bid]") or row.select_one("td.col2 b a")
        b.name = _text(name_a) or _attr(name_a, "title")

        cate = row.select_one("a.fen-category")
        b.category = _text(cate).strip("「」《》 ")

        author_a = row.select_one("a.shelf-table-author")
        if author_a is None:
            author_a = row.select_one("td.col4 a")
        b.author = _text(author_a) or _attr(author_a, "title")
        m = re.search(r"/author/(\d+)", _attr(author_a, "href"))
        b.author_id = m.group(1) if m else ""

        chap_a = row.select_one("a.shelf-table-chapter")
        b.last_chapter = _text(chap_a) or _attr(chap_a, "title")
        b.chapter_id = _attr(chap_a, "data-cid")
        if not b.chapter_id:
            m = re.search(r"/chapter/\d+/(\d+)/", _attr(chap_a, "href"))
            b.chapter_id = m.group(1) if m else ""

        b.update_time = _text(row.select_one("td.col3"))
        b.read_status, b.read_to = _status_from_link(row.select_one("td.col5 a"))
        b.is_top = row.select_one(".shelf-badge-top") is not None
        b.is_vip = row.select_one(".shelf-badge-vip") is not None

        if b.name or b.bid:
            shelf.books.append(b)

    shelf.dedup()
    return shelf


def shelf_from_json(data: dict, gid: str = "", group_name: str = "") -> Shelf:
    """把 /webcommon/bookshelf/booklist 接口返回的 JSON 转成 Shelf（分页用）。"""
    payload = data.get("data") if isinstance(data.get("data"), dict) else data
    items = payload.get("listInfo") or payload.get("list") or []
    shelf = Shelf(
        group_name=group_name,
        gid=gid,
        total=int(payload.get("totalCount") or 0),
        source="json",
    )
    for it in items:
        b = Book()
        b.bid = str(it.get("bid") or "")
        b.name = str(it.get("bName") or "")
        b.category = str(it.get("cateName") or "")
        b.author = str(it.get("bAuth") or "")
        b.author_id = str(it.get("authorId") or "")
        b.last_chapter = str(it.get("cnameLast") or "")
        b.chapter_id = str(it.get("cidLast") or "")
        b.update_time = str(it.get("timeStr") or it.get("time") or "")
        if it.get("isNewChapter") and not it.get("readCname"):
            b.read_status = "尚未阅读"
        elif it.get("isNewChapter"):
            b.read_status = "有更新"
        elif it.get("readCname") or b.update_time:
            b.read_status = "无更新"
        b.read_to = str(it.get("readCname") or "")
        b.is_top = bool(it.get("isTop"))
        b.is_vip = str(it.get("isVip")) == "1"
        if b.name or b.bid:
            shelf.books.append(b)
    shelf.dedup()
    return shelf


# --------------------------------------------------------------------------
# 作品介绍页（m.qidian.com/book/<bid>/）：简介、封面、字数、标签、连载状态
# --------------------------------------------------------------------------
def _clean_intro(text: str, limit: int = 5000) -> str:
    """把简介 HTML 片段洗成纯文本，保留段落。"""
    if not text:
        return ""
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</p\s*>", "\n", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    text = text.replace("&nbsp;", " ").replace("\u3000", " ").replace("\xa0", " ")
    for a, b in (("&lt;", "<"), ("&gt;", ">"), ("&amp;", "&"), ("&quot;", '"')):
        text = text.replace(a, b)
    lines = [ln.strip() for ln in text.splitlines()]
    text = "\n".join(ln for ln in lines if ln)
    return text[:limit]


def parse_book_page(html: str) -> dict[str, Any]:
    """解析作品介绍页。

    优先读页面内嵌的 pageContext JSON（字段全、结构稳），
    读不到时退回 og:novel:* meta 标签，最后才用 CSS 兜底。
    """
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "lxml")
    info: dict[str, Any] = {}

    script = soup.find("script", id="vite-plugin-ssr_pageContext")
    if script and script.string:
        try:
            data = json.loads(script.string)
            page = data["pageContext"]["pageProps"]["pageData"]
            bi = page.get("bookInfo") or {}
            if bi:
                raw = {
                    "title": bi.get("bookName"),
                    "author": bi.get("authorName"),
                    "author_id": str(bi.get("authorId") or ""),
                    "chan_name": bi.get("chanName"),
                    "sub_cate": bi.get("subCateName"),
                    "status": bi.get("bookStatus"),
                    "word_count": int(bi.get("wordsCnt") or 0),
                    "word_count_text": str(bi.get("showWordsCnt") or ""),
                    "intro": _clean_intro(bi.get("desc") or ""),
                    "latest_chapter": str(bi.get("updChapterName") or ""),
                    "latest_chapter_id": str(bi.get("updChapterId") or ""),
                    "is_vip": bool(bi.get("isVip")),
                    "book_id": str(bi.get("bookId") or ""),
                }
                # 空值不写入，好让下面的 meta 兜底生效
                info.update({k: v for k, v in raw.items() if v is not None and v != ""})
            recent = page.get("recentChapters") or []
            if recent and recent[0].get("uT"):
                info["latest_chapter_time"] = recent[0]["uT"]
        except Exception:
            pass

    def meta(prop: str) -> str:
        el = soup.find("meta", attrs={"property": prop})
        return (el.get("content") or "").strip() if el else ""

    info.setdefault("title", meta("og:novel:book_name") or meta("og:title"))
    info.setdefault("author", meta("og:novel:author"))
    info.setdefault("status", meta("og:novel:status"))
    info.setdefault("chan_name", meta("og:novel:category"))
    info.setdefault("latest_chapter", meta("og:novel:latest_chapter_name"))
    info.setdefault("latest_chapter_time", meta("og:novel:update_time"))
    if not info.get("intro"):
        info["intro"] = _clean_intro(meta("og:description"))

    # 封面：og:image / ld+json 里通常是 180 或 600，统一升到 600
    cover = meta("og:image")
    if not cover:
        ld = soup.find("script", type="application/ld+json")
        if ld and ld.string and '"image"' in ld.string:
            try:
                cover = json.loads(ld.string)["@graph"][0].get("image") or ""
            except Exception:
                cover = ""
    if cover.startswith("//"):
        cover = "https:" + cover
    if cover:
        info["cover_small"] = cover
        info["cover"] = re.sub(r"/\d+$", "/600", cover)

    tags: list[str] = []
    for a in soup.select("div.tags-wrapper .tag a, .tags-wrapper .tag a"):
        name = a.get_text(strip=True)
        # 末尾那条「相似标签小说」是站内推荐入口，不是标签
        if not name or "相似标签" in name or name.endswith("小说排行榜"):
            continue
        if name not in tags:
            tags.append(name)
    if tags:
        info["tags"] = tags

    return {k: v for k, v in info.items() if v is not None and v != ""}


def fetch_book_detail(session, bid: str) -> Optional[dict[str, Any]]:
    """请求一本作品的介绍页；失败重试，最终失败返回 None。"""
    url = M_BOOK.format(bid=bid)
    for attempt in range(3):
        try:
            resp = session.get(url, timeout=25)
        except Exception:
            time.sleep(2 + attempt * 2)
            continue

        text = resp.text
        # m 站带 Referer 进来时，会返回一个几百字节的「跳到 PC 站」脚本页
        # （location.replace('https://www.qidian.com/book/...?source=m_jump')）。
        # 那个页面没有内容，而且 PC 站对脚本请求不友好，所以清掉 cookie 重试。
        if resp.status_code == 200 and len(text) < 3000 and "seo-jump-referrer" in text:
            session.cookies.clear()
            time.sleep(2 + attempt * 2)
            continue

        if resp.status_code == 200 and (
            "vite-plugin-ssr_pageContext" in text or "og:novel" in text
        ):
            detail = parse_book_page(text)
            if not detail.get("title"):
                time.sleep(2 + attempt * 2)
                continue
            detail.setdefault("book_id", str(bid))
            detail["source_url"] = f"https://www.qidian.com/book/{bid}/"
            return detail
        # 202 / 403 一般是 WAF，退避后再试
        time.sleep(3 + attempt * 3)
    return None


def _detail_session():
    """注意：这里**不要**带 Referer。

    m.qidian.com 看到 Referer 会触发 seo 跳转，返回一个空壳脚本页，
    把请求甩到 www.qidian.com，而后者对脚本请求基本都回 202 人机验证。
    不带 Referer 时才会直接返回完整服务端渲染的页面。
    """
    import requests

    s = requests.Session()
    s.headers.update(
        {
            "User-Agent": DETAIL_UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
    )
    return s


def enrich_books(
    books: list[Book],
    interval: float = 1.8,
    limit: Optional[int] = None,
    only: Optional[set[str]] = None,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """逐本抓取介绍页，返回 ({bid: detail}, 失败的书名) 。"""
    session = _detail_session()
    details: dict[str, dict[str, Any]] = {}
    failed: list[str] = []
    done = 0
    total = len(books)
    for b in books:
        if only and b.bid not in only:
            continue
        if limit is not None and done >= limit:
            break
        done += 1
        print(f"  [{done}/{total}] {b.name} … ", end="", flush=True)
        detail = fetch_book_detail(session, b.bid)
        if detail:
            details[b.bid] = detail
            bits = [detail.get("chan_name", ""), detail.get("status", "")]
            if detail.get("word_count_text"):
                bits.append(detail["word_count_text"])
            print("OK " + " / ".join(x for x in bits if x))
        else:
            failed.append(b.name)
            print("失败（保留原数据）")
        time.sleep(random.uniform(interval, interval + 0.9))
    return details, failed


def detail_doc(shelf: Shelf, details: dict[str, dict[str, Any]]) -> dict[str, Any]:
    doc = {
        "group": shelf.group_name,
        "gid": shelf.gid,
        "total": shelf.total,
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "count": len(shelf.books),
        "books": [],
    }
    for b in shelf.books:
        row = b.as_dict()
        row["detail"] = details.get(b.bid, {})
        doc["books"].append(row)
    return doc


def book_from_dict(row: dict[str, Any]) -> Book:
    """从 qidian_shelf.py 导出的 JSON 行还原 Book。"""
    b = Book()
    b.index = int(row.get("序号") or 0)
    b.name = str(row.get("书名") or "")
    b.bid = str(row.get("书号") or "")
    b.category = str(row.get("分类") or "")
    b.author = str(row.get("作者") or "")
    b.author_id = str(row.get("作者号") or "")
    b.last_chapter = str(row.get("最新章节") or "")
    b.chapter_id = str(row.get("章节号") or "")
    b.update_time = str(row.get("更新时间") or "")
    b.read_status = str(row.get("阅读状态") or "")
    b.read_to = str(row.get("阅读进度") or "")
    b.is_top = bool(row.get("置顶"))
    b.is_vip = bool(row.get("VIP"))
    return b


def write_detail_files(out_dir: Path, stem: str, shelf: Shelf, details: dict[str, dict[str, Any]]) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    detail_path = out_dir / f"{stem}_detail.json"
    detail_path.write_text(
        json.dumps(detail_doc(shelf, details), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    covers_path = out_dir / f"{stem}_covers.json"
    covers = {
        bid: (d.get("cover") or d.get("cover_small"))
        for bid, d in details.items()
        if d.get("cover") or d.get("cover_small")
    }
    covers_path.write_text(json.dumps(covers, ensure_ascii=False, indent=2), encoding="utf-8")
    return [detail_path, covers_path]


# --------------------------------------------------------------------------
# 输出：CSV / JSON / XLSX
# --------------------------------------------------------------------------
def write_csv(path: Path, shelf: Shelf) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # utf-8-sig：Excel 直接双击打开不乱码
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(COLUMNS)
        for b in shelf.books:
            w.writerow(b.as_row())


def write_json(path: Path, shelf: Shelf) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = {
        "group": shelf.group_name,
        "gid": shelf.gid,
        "total": shelf.total,
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "count": len(shelf.books),
        "books": [b.as_dict() for b in shelf.books],
    }
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")


def _col_letter(idx: int) -> str:
    """1 -> A, 27 -> AA"""
    s = ""
    while idx > 0:
        idx, rem = divmod(idx - 1, 26)
        s = chr(65 + rem) + s
    return s


_XLSX_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def write_xlsx(path: Path, shelf: Shelf, widths: Optional[list[int]] = None) -> None:
    """不依赖 openpyxl 的最小 XLSX 写入：首行加粗蓝底、冻结首行、自动筛选。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    rows: list[list[Any]] = [COLUMNS] + [b.as_row() for b in shelf.books]
    widths = widths or [6, 34, 12, 10, 16, 12, 34, 12, 14, 10, 18, 6, 6, 46, 52]

    def cell(ref: str, value: Any, style: int) -> str:
        if value is None or value == "":
            return f'<c r="{ref}" s="{style}"/>'
        if isinstance(value, bool):
            value = "是" if value else ""
        if isinstance(value, (int, float)):
            return f'<c r="{ref}" s="{style}"><v>{value}</v></c>'
        return (
            f'<c r="{ref}" s="{style}" t="inlineStr">'
            f'<is><t xml:space="preserve">{xml_escape(str(value))}</t></is></c>'
        )

    parts: list[str] = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        f'<worksheet xmlns="{_XLSX_NS}">',
        '<sheetViews><sheetView workbookViewId="0">'
        '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
        "</sheetView></sheetViews>",
        '<sheetFormatPr defaultRowHeight="15"/>',
        "<cols>",
    ]
    for i, w in enumerate(widths, start=1):
        parts.append(f'<col min="{i}" max="{i}" width="{w}" customWidth="1"/>')
    parts.append("</cols><sheetData>")

    for r_i, row in enumerate(rows, start=1):
        style = 1 if r_i == 1 else 0
        ht = ' ht="22" customHeight="1"' if r_i == 1 else ""
        cells = "".join(
            cell(f"{_col_letter(c_i)}{r_i}", v, style) for c_i, v in enumerate(row, start=1)
        )
        parts.append(f'<row r="{r_i}"{ht}>{cells}</row>')

    last_col = _col_letter(len(COLUMNS))
    parts.append("</sheetData>")
    parts.append(f'<autoFilter ref="A1:{last_col}{len(rows)}"/>')
    parts.append("</worksheet>")
    sheet_xml = "".join(parts)

    styles_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<styleSheet xmlns="{_XLSX_NS}">
<fonts count="2"><font><sz val="11"/><name val="Calibri"/><family val="2"/></font><font><b/><sz val="11"/><color rgb="FFFFFFFF"/><name val="Calibri"/><family val="2"/></font></fonts>
<fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FF2F5597"/><bgColor indexed="64"/></patternFill></fill></fills>
<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>
<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>
<cellXfs count="2"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1" applyAlignment="1"><alignment vertical="center"/></xf></cellXfs>
<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>
</styleSheet>"""

    sheet_name = re.sub(r"[\[\]:*?/\\]", "_", shelf.group_name or "shelf")[:31] or "shelf"
    workbook_xml = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<workbook xmlns="{_XLSX_NS}" xmlns:r="{_REL_NS}">
<sheets><sheet name="{xml_escape(sheet_name)}" sheetId="1" r:id="rId1"/></sheets>
</workbook>"""

    content_types = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>
<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>
<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>
</Types>"""

    root_rels = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>
</Relationships>"""

    workbook_rels = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="{_REL_NS}/worksheet" Target="worksheets/sheet1.xml"/>
<Relationship Id="rId2" Type="{_REL_NS}/styles" Target="styles.xml"/>
</Relationships>"""

    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", root_rels)
        z.writestr("xl/workbook.xml", workbook_xml)
        z.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        z.writestr("xl/styles.xml", styles_xml)
        z.writestr("xl/worksheets/sheet1.xml", sheet_xml)


def _safe_stem(shelf: Shelf, name: Optional[str] = None) -> str:
    safe = re.sub(r'[\\/:*?"<>|]', "_", shelf.group_name or "书架").strip() or "书架"
    return name or f"{safe}_{datetime.now():%Y%m%d}"


def export(shelf: Shelf, out_dir: Path, formats: Iterable[str], stem: Optional[str] = None) -> list[Path]:
    stem = _safe_stem(shelf, stem)
    written: list[Path] = []
    for fmt in formats:
        fmt = fmt.lower()
        if fmt == "csv":
            p = out_dir / f"{stem}.csv"
            write_csv(p, shelf)
        elif fmt == "json":
            p = out_dir / f"{stem}.json"
            write_json(p, shelf)
        elif fmt in ("xlsx", "excel"):
            p = out_dir / f"{stem}.xlsx"
            write_xlsx(p, shelf)
        else:
            continue
        written.append(p)
    return written


# --------------------------------------------------------------------------
# 浏览器（Playwright）
# --------------------------------------------------------------------------
def _require_playwright():
    try:
        from playwright.sync_api import sync_playwright  # noqa: F401
    except ImportError:
        sys.exit(
            "缺少 playwright。请先执行：\n"
            "    pip install playwright\n"
            "    playwright install chromium   # 可选；本机有 Chrome/Edge 时可跳过\n"
        )
    from playwright.sync_api import sync_playwright

    return sync_playwright


def _pick_channel(preferred: str = "auto") -> Optional[str]:
    """优先用系统 Chrome，退化到 Edge；都找不到就让 Playwright 用自带内核。"""
    if preferred and preferred != "auto":
        return preferred
    candidates = [
        os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ]
    for exe in candidates:
        if Path(exe).exists():
            return "chrome"
    edge = [
        os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
    ]
    for exe in edge:
        if Path(exe).exists():
            return "msedge"
    return None


def _launch(sync_playwright, args):
    profile = Path(args.profile).expanduser().resolve()
    profile.mkdir(parents=True, exist_ok=True)
    kwargs: dict[str, Any] = dict(
        user_data_dir=str(profile),
        headless=bool(args.headless),
        locale=UA_ZH,
        viewport={"width": 1440, "height": 900},
        ignore_default_args=["--enable-automation"],
        args=["--disable-blink-features=AutomationControlled"],
    )
    channel = _pick_channel(args.channel)
    if channel:
        kwargs["channel"] = channel
    p = sync_playwright().start()
    try:
        ctx = p.chromium.launch_persistent_context(**kwargs)
    except Exception:
        p.stop()
        raise
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.set_default_timeout(30_000)
    return p, ctx, page


def _logged_in(page) -> bool:
    try:
        return bool(page.evaluate("() => {try { return !!(window.g_data && g_data.isLogin); } catch (e) { return false; }}"))
    except Exception:
        return False


def _login_state(page) -> Optional[bool]:
    """True/False：页面已经明确给出登录状态；None：还没加载出 g_data。"""
    try:
        return page.evaluate(
            "() => { try { if (window.g_data && typeof g_data.isLogin !== 'undefined') "
            "return !!g_data.isLogin; } catch (e) {} return null; }"
        )
    except Exception:
        return None


def _wait_login(page, timeout: float = 40.0) -> Optional[bool]:
    """等页面把登录状态读出来再判断。

    起点进书架前会先校验登录态，慢的时候要好几秒 g_data 才出现；
    之前只看一次就下结论，会把「还在读」误判成「没登录」。
    """
    start = time.time()
    while time.time() - start < timeout:
        state = _login_state(page)
        if state is not None:
            return bool(state)
        url = (page.url or "").lower()
        # 已经明确停在登录/验证页，就别死等满超时
        if time.time() - start > 3 and any(k in url for k in ("passport", "login", "captcha")):
            return False
        page.wait_for_timeout(800)
    return None


def _has_captcha(page) -> bool:
    try:
        return page.evaluate("() => document.documentElement.innerHTML.includes('TCaptcha')")
    except Exception:
        return False


def _goto(page, url: str, wait: str = "domcontentloaded") -> None:
    page.goto(url, wait_until=wait, timeout=60_000)
    page.wait_for_timeout(random.randint(800, 1600))


def cmd_login(args) -> int:
    if args.headless:
        sys.exit("登录需要可见窗口，请去掉 --headless。")
    sync_playwright = _require_playwright()
    p, ctx, page = _launch(sync_playwright, args)
    try:
        print("正在打开起点……")
        _goto(page, BASE + "/")
        state = _wait_login(page, 15)
        if state is True:
            print("当前浏览器配置已登录，无需重复扫码。")
            return 0

        print("\n请在刚打开的浏览器窗口里扫码登录（微信/QQ/起点 App 均可）。")
        print("登录成功后脚本会自动继续，无需关闭窗口。\n")
        deadline = time.time() + args.timeout
        last_hint = 0.0
        while time.time() < deadline:
            page.wait_for_timeout(3000)
            if _logged_in(page):
                print("检测到登录成功，登录态已保存到：", Path(args.profile).resolve())
                return 0
            if _has_captcha(page) and time.time() - last_hint > 15:
                print("页面出现了腾讯验证码，请在窗口里手动完成一次滑块验证。")
                last_hint = time.time()
            if int(deadline - time.time()) % 30 == 0:
                print(f"  等待登录中……剩余 {int(deadline - time.time())} 秒")
        print("等待登录超时。可以重试：python qidian_shelf.py login --timeout 600")
        return 2
    finally:
        try:
            ctx.close()
        finally:
            p.stop()


def _fetch_json_page(page, gid: str, page_no: int, num: int = 100) -> Optional[dict]:
    """在已登录的页面上下文里调用书架列表接口，用于超过 100 本时的翻页。"""
    js = """
    async ({gid, page, num}) => {
        const url = `/webcommon/bookshelf/booklist?gid=${gid}&sort=0&c=0&page=${page}&num=${num}`;
        const resp = await fetch(url, {credentials: 'include', headers: {'Accept': 'application/json'}});
        return await resp.text();
    }
    """
    try:
        text = page.evaluate(js, {"gid": gid, "page": page_no, "num": num})
        return json.loads(text)
    except Exception as exc:  # 接口变动 / 非 JSON 都走这里
        print(f"  [warn] 第 {page_no} 页接口读取失败：{exc}")
        return None


def cmd_crawl(args) -> int:
    sync_playwright = _require_playwright()
    p, ctx, page = _launch(sync_playwright, args)
    try:
        _goto(page, BOOKCASE)
        if _has_captcha(page):
            print("起点弹出了人机验证。请在弹出的浏览器窗口里完成一次验证，脚本会继续等待……")
            deadline = time.time() + args.timeout
            while time.time() < deadline and _has_captcha(page):
                page.wait_for_timeout(2000)
                if _logged_in(page):
                    break
        state = _wait_login(page, 40)
        if state is False:
            print("当前配置未登录。请先运行：python qidian_shelf.py login")
            return 2
        if state is None:
            print("等了 40 秒仍没读到登录状态：页面可能加载很慢，或被拦在验证页。")
            print("再试一次；如果反复出现，重新运行 login。")
            return 2

        # 解析分组：数字当 ID，否则按名称在侧栏里找
        group_arg = (args.group or DEFAULT_GROUP).strip()
        groups = parse_sidebar_groups(page.content())
        gid = ""
        gname = ""
        if group_arg.isdigit():
            gid = group_arg
            gname = next((g["name"] for g in groups if g["gid"] == gid), group_arg)
        else:
            exact = [g for g in groups if g["name"] == group_arg]
            fuzzy = [g for g in groups if group_arg in g["name"]]
            hit = exact or fuzzy
            if not hit:
                names = "、".join(g["name"] for g in groups) or "（无）"
                print(f"找不到分组「{group_arg}」。当前分组有：{names}")
                return 2
            gid, gname = hit[0]["gid"], hit[0]["name"]
            if len(hit) > 1:
                print(f"提示：名称匹配到多个分组，使用第一个「{gname}」({gid})")

        print(f"目标分组：{gname}（gid={gid}）")
        _goto(page, f"{BASE}/bookcase/{gid}")
        try:
            page.wait_for_selector("#shelfTable", timeout=30_000)
        except Exception:
            if _has_captcha(page):
                print("抓取分组页时又出现人机验证，请在窗口里完成验证后重新运行。")
            else:
                print("页面没有加载出书架表格，可能登录已失效，请重新运行 login。")
            return 2
        page.wait_for_timeout(random.randint(600, 1200))

        shelf = parse_shelf_html(page.content(), source=page.url)
        if not shelf.group_name:
            shelf.group_name = gname
        shelf.gid = shelf.gid or gid
        print(f"页面显示共 {shelf.total} 本，本次解析到 {len(shelf.books)} 本。")

        # 分组超过 100 本时首屏只直出 100 本，剩余走列表接口补齐
        if shelf.total > len(shelf.books):
            page_no = 2
            while len(shelf.books) < shelf.total and page_no <= 50:
                time.sleep(random.uniform(1.2, 2.4))
                data = _fetch_json_page(page, gid, page_no)
                if not data:
                    break
                extra = shelf_from_json(data, gid=gid, group_name=shelf.group_name)
                if not extra.books:
                    break
                before = len(shelf.books)
                shelf.books.extend(extra.books)
                shelf.dedup()
                print(f"  第 {page_no} 页：+{len(shelf.books) - before} 本")
                if len(shelf.books) <= before:
                    break
                page_no += 1

        if not shelf.books:
            print("分组为空，没有可导出的书。")
            return 0

        stem = _safe_stem(shelf, args.name)
        written = export(shelf, Path(args.out), args.format, stem=stem)
        _print_summary(shelf)

        if getattr(args, "detail", False):
            print("\n访问作品介绍页，补充简介 / 封面 / 字数 / 标签 ……")
            t0 = time.time()
            details, failed = enrich_books(
                shelf.books,
                interval=float(getattr(args, "detail_interval", 1.8) or 1.8),
            )
            written.extend(write_detail_files(Path(args.out), stem, shelf, details))
            print(f"介绍页抓取完成：成功 {len(details)} 本，失败 {len(failed)} 本，用时 {time.time() - t0:.0f}s")
            if failed:
                print("失败（已保留书架上的基础信息）：" + "、".join(failed))

        print("\n已导出：")
        for w in written:
            print("  ", w)
        return 0
    finally:
        try:
            ctx.close()
        finally:
            p.stop()


def cmd_groups(args) -> int:
    sync_playwright = _require_playwright()
    p, ctx, page = _launch(sync_playwright, args)
    try:
        _goto(page, BOOKCASE)
        state = _wait_login(page, 40)
        if state is False:
            print("当前配置未登录。请先运行：python qidian_shelf.py login")
            return 2
        if state is None:
            print("等了 40 秒仍没读到登录状态，请重试；反复出现就重新 login。")
            return 2
        groups = parse_sidebar_groups(page.content())
        if not groups:
            print("没解析到分组。")
            return 1
        width = max(len(g["name"]) for g in groups) + 2
        print(f"{'分组名'.ljust(width)}  gid")
        print("-" * (width + 14))
        for g in groups:
            print(f"{g['name'].ljust(width)}  {g['gid']}")
        return 0
    finally:
        try:
            ctx.close()
        finally:
            p.stop()


def cmd_parse(args) -> int:
    path = Path(args.file)
    if not path.exists():
        sys.exit(f"文件不存在：{path}")
    html = path.read_text(encoding="utf-8", errors="replace")
    shelf = parse_shelf_html(html, source=str(path))
    if not shelf.books:
        print("没有解析到书籍。请确认保存的是「我的书架」分组页面，且已完整加载。")
        return 1
    if args.group:
        keep = [b for b in shelf.books if args.group.lower() in b.name.lower() or args.group.lower() in b.author.lower()]
        for i, b in enumerate(keep, 1):
            b.index = i
        shelf.books = keep
    written = export(shelf, Path(args.out), args.format, stem=args.name)
    _print_summary(shelf)
    print("\n已导出：")
    for w in written:
        print("  ", w)
    return 0


def _find_export_json(out_dir: Path, prefer_detail: bool = False) -> Optional[Path]:
    """在 out/ 里找最近一次导出的 JSON；crawl 默认文件名带日期，这样不用手敲。"""
    if not out_dir.exists():
        return None
    files = [
        p for p in out_dir.glob("*.json")
        if p.name != "dracalon_plan.json" and not p.name.endswith("_covers.json")
    ]
    detail = [p for p in files if p.stem.endswith("_detail")]
    base = [p for p in files if not p.stem.endswith("_detail")]
    pool = (detail or base) if prefer_detail else (base or detail)
    return max(pool, key=lambda p: p.stat().st_mtime) if pool else None


def cmd_enrich(args) -> int:
    """给已导出的 JSON 补上作品介绍页的数据（简介、封面、字数、标签）。"""
    path = Path(args.input)
    if not path.exists():
        found = _find_export_json(Path(args.out))
        if found is None:
            sys.exit(f"文件不存在：{path}（先跑 crawl 生成 JSON）")
        print(f"没找到 {path}，改用最近一次导出：{found}")
        path = found
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        sys.exit(f"读不了 {path}：{exc}")
    rows = doc.get("books") or []
    if not rows:
        print("这个 JSON 里没有书籍数据。")
        return 1

    shelf = Shelf(
        group_name=str(doc.get("group") or ""),
        gid=str(doc.get("gid") or ""),
        total=int(doc.get("total") or len(rows)),
    )
    details: dict[str, dict[str, Any]] = {}
    todo: list[Book] = []
    for row in rows:
        b = book_from_dict(row)
        shelf.books.append(b)
        old = row.get("detail") or {}
        if old and not args.force:
            details[b.bid] = old
        else:
            todo.append(b)

    print(f"《{shelf.group_name}》共 {len(shelf.books)} 本：已有介绍页数据 {len(details)} 本，待抓 {len(todo)} 本。")
    if todo:
        got, failed = enrich_books(
            todo, interval=max(0.5, args.interval), limit=args.limit
        )
        details.update(got)
        if failed:
            print("失败（保留基础信息）：" + "、".join(failed))

    stem = args.name or re.sub(r"_detail$", "", path.stem)
    written = write_detail_files(Path(args.out), stem, shelf, details)
    print(f"\n完成：{len(details)}/{len(shelf.books)} 本拿到介绍页数据。已写出：")
    for w in written:
        print("  ", w)
    return 0


def _print_summary(shelf: Shelf) -> None:
    print(f"\n《{shelf.group_name}》共 {len(shelf.books)} 本：")
    for b in shelf.books:
        print(f"  {b.index:>2}. {b.name}  —— {b.author}  [{b.category}]  {b.read_status}")


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        description="导出起点「我的书架」某个分组（默认：新增但未上传）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add_common(sp):
        sp.add_argument("--profile", default=DEFAULT_PROFILE, help="浏览器配置目录（保存登录态）")
        sp.add_argument("--headless", action="store_true", help="无头模式（登录不能用）")
        sp.add_argument("--channel", default="auto", choices=["auto", "chrome", "msedge"], help="使用的浏览器内核")
        sp.add_argument("--timeout", type=int, default=300, help="等待扫码登录的秒数")

    add_common(sub.add_parser("login", help="扫码登录并保存登录态"))

    sp = sub.add_parser("groups", help="列出书架所有分组")
    add_common(sp)

    sp = sub.add_parser("crawl", help="抓取并导出某个分组")
    add_common(sp)
    sp.add_argument("-g", "--group", default=DEFAULT_GROUP, help="分组名或 gid（默认：新增但未上传）")
    sp.add_argument("-o", "--out", default="out", help="输出目录")
    sp.add_argument("-f", "--format", default="csv,json,xlsx", help="输出格式，逗号分隔：csv,json,xlsx")
    sp.add_argument("-n", "--name", default=None, help="输出文件名（不含扩展名）")
    sp.add_argument("--detail", action="store_true", help="同时访问每本书的介绍页，补充简介/封面/字数/标签")
    sp.add_argument("--detail-interval", type=float, default=1.8,
                    help="补详情时每本之间的间隔秒数（默认 1.8；调小更快但更容易触发验证）")

    sp = sub.add_parser("enrich", help="给已有 JSON 补抓作品介绍页（简介/封面/字数/标签）")
    sp.add_argument("-i", "--input", default="out/新增但未上传.json", help="crawl 导出的 JSON 文件")
    sp.add_argument("-o", "--out", default="out", help="输出目录")
    sp.add_argument("-n", "--name", default=None, help="输出文件名（不含扩展名）")
    sp.add_argument("--force", action="store_true", help="已有介绍页数据的也重新抓")
    sp.add_argument("--interval", type=float, default=1.8, help="每本之间的间隔秒数")
    sp.add_argument("--limit", type=int, default=None, help="本次最多抓几本")

    sp = sub.add_parser("parse", help="解析已保存的 HTML 页面")
    sp.add_argument("file", help="另存为的 HTML 文件")
    sp.add_argument("-o", "--out", default="out", help="输出目录")
    sp.add_argument("-f", "--format", default="csv,json,xlsx", help="输出格式，逗号分隔")
    sp.add_argument("-n", "--name", default=None, help="输出文件名（不含扩展名）")
    sp.add_argument("--group", default=None, help="只保留书名/作者包含该关键词的书")

    return ap


def main(argv: Optional[list[str]] = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    ap = build_parser()
    args = ap.parse_args(argv)
    if getattr(args, "format", None):
        args.format = [f.strip() for f in str(args.format).split(",") if f.strip()]
    if args.cmd == "login":
        return cmd_login(args)
    if args.cmd == "groups":
        return cmd_groups(args)
    if args.cmd == "crawl":
        return cmd_crawl(args)
    if args.cmd == "enrich":
        return cmd_enrich(args)
    if args.cmd == "parse":
        return cmd_parse(args)
    ap.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())