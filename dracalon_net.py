#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""访问站点的统一节流 / 熔断 / 会话复用。

目的：把「查重、详情、索引」这类站内请求收敛到一个入口，做到：
  * 全局串行 + 最小间隔，不并发轰炸；
  * 命中 429 / 503 / 520 / 522 / 524 立刻熔断并持久化，重启后也不继续打；
  * 复用 requests.Session，减少 TLS 握手；
  * 熔断期间快速失败，调用方可以退回旧缓存。

不依赖项目里的其它模块，便于单独测试。
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any, Optional

DEFAULT_GUARD_FILE = "state/site_guard.json"
DEFAULT_COOLDOWN = 900  # 15 分钟
BLOCK_STATUS = (403, 429, 503, 520, 522, 524)

# 不要用 python-requests 的默认 UA（会被站点 WAF 直接 520）。
# 统一用一个正常、稳定的桌面 Chrome UA；如需按站点白名单调整，改这里即可。
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


class SiteBlocked(RuntimeError):
    """站点处于熔断期，或本次请求被明确拒绝。"""

    def __init__(self, message: str, retry_after: int = 0):
        super().__init__(message)
        self.retry_after = max(0, int(retry_after or 0))


class WebError(RuntimeError):
    """普通的 HTTP / 网络失败（不触发熔断的那种）。"""


class RateLimiter:
    """线程安全的最小间隔节流器（默认同一时刻只允许一个请求）。"""

    def __init__(self, min_interval: float = 1.0):
        self.min_interval = max(0.0, float(min_interval))
        self._lock = threading.Lock()
        self._last = 0.0

    def wait(self) -> float:
        """阻塞到可以发下一个请求，返回实际等待秒数。"""
        with self._lock:
            now = time.monotonic()
            delay = self.min_interval - (now - self._last)
            if delay > 0:
                time.sleep(delay)
            else:
                delay = 0.0
            self._last = time.monotonic()
            return delay


class SiteGuard:
    """按 host 记录熔断截止时间，落盘到 state/site_guard.json。"""

    def __init__(self, path: Optional[str] = None, cooldown: int = DEFAULT_COOLDOWN):
        self.path = Path(path or DEFAULT_GUARD_FILE)
        self.cooldown = max(60, int(cooldown))
        self._lock = threading.Lock()

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save(self, data: dict[str, Any]) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    @staticmethod
    def host_key(url: str) -> str:
        try:
            from urllib.parse import urlparse

            return urlparse(str(url or "")).netloc.lower() or "unknown"
        except Exception:
            return "unknown"

    def check(self, url: str) -> None:
        key = self.host_key(url)
        with self._lock:
            rec = (self._load().get(key) or {})
        until = float(rec.get("blocked_until") or 0)
        left = int(until - time.time())
        if left > 0:
            reason = rec.get("reason") or "站点临时拒绝访问"
            raise SiteBlocked(f"{reason}，请约 {max(1, left // 60)} 分钟后再试", retry_after=left)

    def trip(self, url: str, reason: str, seconds: Optional[int] = None) -> int:
        key = self.host_key(url)
        wait = max(60, int(seconds or self.cooldown))
        with self._lock:
            data = self._load()
            rec = data.get(key) or {}
            if not isinstance(rec, dict):
                rec = {}
            rec.update({
                "blocked_until": time.time() + wait,
                "reason": reason,
                "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
                "cooldown_seconds": wait,
            })
            data[key] = rec
            self._save(data)
        return wait

    def status(self, url: str) -> dict[str, Any]:
        key = self.host_key(url)
        with self._lock:
            rec = self._load().get(key) or {}
        left = int(float(rec.get("blocked_until") or 0) - time.time())
        return {
            "host": key,
            "blocked": left > 0,
            "remaining": max(0, left),
            "reason": rec.get("reason") or "",
            "updated": rec.get("updated") or "",
        }


_SESSIONS: dict[str, Any] = {}
_SESSION_LOCK = threading.Lock()


def _session_for(host: str):
    import requests

    with _SESSION_LOCK:
        sess = _SESSIONS.get(host)
        if sess is None:
            sess = requests.Session()
            sess.headers.update({
                "User-Agent": DEFAULT_UA,
                "Accept-Language": "zh-CN,zh;q=0.9",
                "Accept-Encoding": "gzip, deflate",
            })
            _SESSIONS[host] = sess
        return sess


class WebClient:
    """公开网页请求入口：节流 + 熔断 + 会话复用。"""

    def __init__(self, min_interval: float = 1.5, guard: Optional[SiteGuard] = None,
                 timeout: int = 15):
        self.limiter = RateLimiter(min_interval)
        self.guard = guard or SiteGuard()
        self.timeout = timeout

    def get(self, url: str, params: Optional[dict[str, Any]] = None,
            timeout: Optional[int] = None):
        """返回 requests.Response；429/5xx 会熔断并抛 SiteBlocked。"""
        self.guard.check(url)
        self.limiter.wait()
        sess = _session_for(SiteGuard.host_key(url))
        try:
            resp = sess.get(url, params=params, timeout=timeout or self.timeout)
        except Exception as exc:
            # 网络错误不直接熔断（可能只是本机断网），但抛给调用方
            raise WebError(f"请求失败：{exc}") from exc
        if resp.status_code in BLOCK_STATUS or resp.status_code >= 500:
            wait = self.guard.trip(url, f"HTTP {resp.status_code}")
            raise SiteBlocked(
                f"站点返回 HTTP {resp.status_code}，已暂停对该站点的请求约 {max(1, wait // 60)} 分钟",
                retry_after=wait,
            )
        if resp.status_code != 200:
            raise WebError(f"HTTP {resp.status_code}：{url}")
        return resp


_SHARED: dict[tuple[float, str], WebClient] = {}
_SHARED_LOCK = threading.Lock()


def web_client(min_interval: float = 1.5, guard_path: Optional[str] = None,
               cooldown: int = DEFAULT_COOLDOWN) -> WebClient:
    """进程内共享的 WebClient（同一组参数复用同一个节流器）。"""
    key = (float(min_interval), str(guard_path or DEFAULT_GUARD_FILE))
    with _SHARED_LOCK:
        client = _SHARED.get(key)
        if client is None:
            client = WebClient(min_interval=key[0],
                               guard=SiteGuard(guard_path, cooldown=cooldown))
            _SHARED[key] = client
        return client


def load_json_cache(path: str | Path, ttl: int, allow_stale: bool = False
                    ) -> tuple[Optional[Any], bool]:
    """读 JSON 缓存。返回 (data, stale)；没有或过期且不允许 stale 时 data=None。"""
    p = Path(path)
    if not p.exists():
        return None, False
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        ts = float(doc.get("ts") or 0)
        fresh = (time.time() - ts) <= max(0, int(ttl))
        if fresh or allow_stale:
            return doc.get("data"), not fresh
    except Exception:
        pass
    return None, False


def save_json_cache(path: str | Path, data: Any) -> None:
    p = Path(path)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"ts": time.time(), "data": data}, ensure_ascii=False),
                     encoding="utf-8")
    except Exception:
        pass


def load_map_cache(path: str | Path, key: str, ttl: int, allow_stale: bool = False
                   ) -> tuple[Optional[Any], bool]:
    """读「一个文件里放 {key: 值}」的简单缓存。返回 (data, stale)。"""
    p = Path(path)
    if not p.exists():
        return None, False
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
        entry = (doc.get("items") or {}).get(str(key))
        if not isinstance(entry, dict):
            return None, False
        fresh = (time.time() - float(entry.get("ts") or 0)) <= max(0, int(ttl))
        if fresh or allow_stale:
            return entry.get("data"), not fresh
    except Exception:
        pass
    return None, False


def save_map_cache(path: str | Path, key: str, data: Any, max_items: int = 500) -> None:
    """写「一个文件里放 {key: 值}」的简单缓存；超过 max_items 时丢最旧的。"""
    p = Path(path)
    try:
        doc = {"items": {}}
        if p.exists():
            try:
                old = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(old, dict) and isinstance(old.get("items"), dict):
                    doc = old
            except Exception:
                pass
        items = doc.setdefault("items", {})
        items[str(key)] = {"ts": time.time(), "data": data}
        if len(items) > max_items:
            ordered = sorted(items.items(), key=lambda kv: float((kv[1] or {}).get("ts") or 0))
            for old_key, _ in ordered[: len(items) - max_items]:
                items.pop(old_key, None)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
