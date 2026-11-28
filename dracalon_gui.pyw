#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
翼爪龙联工具箱：主界面 → 小说库 / 游戏库。

小说页：起点书架抓取 → 简介/封面 → 推荐提交（复用 qidian_shelf.py / dracalon_upload.py）
游戏页：一次抓一款 Steam 游戏 → 人工审核简介和截图 → 推荐提交（steam_game.py / dracalon_game.py）

双击本文件启动（.pyw 用 pythonw，无黑框）；`python dracalon_gui.pyw --selftest` 只开一下就关，用来自检。
"""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import sys
import threading
import traceback
import time
import webbrowser
from datetime import date
from pathlib import Path
from types import SimpleNamespace

if getattr(sys, "frozen", False):
    ROOT = Path(sys.executable).resolve().parent
else:
    ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def _core_deps_missing() -> list[str]:
    missing: list[str] = []
    for name in ("requests", "bs4", "lxml"):
        try:
            __import__(name)
        except Exception:
            missing.append(name)
    return missing


def _bootstrap_runtime() -> list[str]:
    """当前解释器缺解析依赖时，尝试用附近 .venv 里的解释器重新启动自己。

    dist 目录默认不带 .venv；放在开发目录里时可以直接复用工作区的 .venv，
    免得用户先手动装依赖。找不到可用 .venv 时返回仍缺失的依赖名。
    """
    missing = _core_deps_missing()
    if not missing or getattr(sys, "frozen", False):
        return missing
    if os.environ.get("DRACALON_REEXEC") == "1":
        return missing
    # --run / --check-playwright 需要当前控制台的 stdout，不能转到 pythonw
    if any(a in ("--run", "--check-playwright") for a in sys.argv[1:]):
        return missing
    candidates = []
    for base in (ROOT, ROOT.parent, ROOT.parent.parent):
        for exe_name in ("pythonw.exe", "python.exe"):
            candidates.append(base / ".venv" / "Scripts" / exe_name)
    for exe in candidates:
        if not exe.exists():
            continue
        env = os.environ.copy()
        env["DRACALON_REEXEC"] = "1"
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            # Windows 上 os.execve 有时会让 GUI 进程异常退出，改成起子进程后本进程退出
            subprocess.Popen(
                [str(exe), str(Path(__file__).resolve())] + sys.argv[1:],
                cwd=str(ROOT), env=env, close_fds=True,
            )
            raise SystemExit(0)
        except SystemExit:
            raise
        except Exception:
            continue
    return missing


MISSING_DEPS = _bootstrap_runtime()


def _asset_path(name: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", ROOT))
    return base / "assets" / name


def _cli_cmd(module: str, args: list[str]) -> list[str]:
    """打包后没有独立的 python.exe，改为用本 exe 的 --run 入口跑模块。"""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--run", module] + list(args)
    return [_python_exe(), f"{module}.py"] + list(args)


COVER_DIR = ROOT / "state" / "imgcache"
LOG_FILE = ROOT / "state" / "gui.log"

try:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
except Exception:
    pass

# 打包后 Playwright 在系统 Temp 里建目录可能被拒（EPERM），
# 统一把临时目录指到程序自己的 state/tmp，保证浏览器能起来。
if getattr(sys, "frozen", False):
    _TMP_DIR = ROOT / "state" / "tmp"
    try:
        _TMP_DIR.mkdir(parents=True, exist_ok=True)
        os.environ["TEMP"] = str(_TMP_DIR)
        os.environ["TMP"] = str(_TMP_DIR)
    except Exception:
        pass
class _LogStream:
    """pythonw 下没有 stdout：每次写入现开现关，避免长期占用 gui.log。"""

    def __init__(self, path: Path):
        self.path = path

    def write(self, text: str) -> int:
        try:
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(text)
        except Exception:
            pass
        return len(text or "")

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False


if sys.stdout is None:
    sys.stdout = _LogStream(LOG_FILE)
if sys.stderr is None:
    sys.stderr = sys.stdout

import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog

try:
    import qidian_shelf as qs
except Exception:
    qs = None
try:
    import dracalon_upload as du
except Exception:
    du = None
try:
    import steam_game as sg
except Exception:
    sg = None
try:
    import dracalon_game as dg
except Exception:
    dg = None
try:
    import secure_store
except Exception:
    secure_store = None
try:
    import dracalon_lookup as lk
except Exception:
    lk = None

try:
    from dracalon_net import DEFAULT_UA as IMG_UA
except Exception:
    IMG_UA = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )

try:
    import requests
except Exception:
    requests = None

try:
    from PIL import Image, ImageTk
    HAS_PIL = True
except Exception:
    Image = ImageTk = None
    HAS_PIL = False

FONT = ("Microsoft YaHei UI", 9)
FONT_BOLD = ("Microsoft YaHei UI", 9, "bold")
FONT_BIG = ("Microsoft YaHei UI", 16, "bold")
MONO = ("Consolas", 9)

DEFAULT_GROUP = "新增但未上传"


def _python_exe() -> str:
    exe = Path(sys.executable)
    if exe.name.lower().startswith("pythonw"):
        cand = exe.with_name("python.exe")
        if cand.exists():
            return str(cand)
    return str(exe)


def _append_log(text: str) -> None:
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {text}\n")
    except Exception:
        pass


class BasePage(ttk.Frame):
    """带日志、后台任务和队列轮询的页面基类。"""

    def __init__(self, master, app):
        super().__init__(master)
        self.app = app
        self.queue: queue.Queue = queue.Queue()
        self.busy = False
        self.proc: subprocess.Popen | None = None
        self.buttons: list[ttk.Widget] = []
        self.log: tk.Text | None = None
        self._build()
        self.after(120, self._drain)

    # ---- 子类实现 ----
    def _build(self) -> None:  # pragma: no cover
        raise NotImplementedError

    def _on_done(self, code: int) -> None:
        pass

    def _handle(self, kind: str, msg: tuple) -> None:
        pass

    # ---- 通用 ----
    def _log(self, text: str) -> None:
        if self.log is None:
            return
        self.log.configure(state="normal")
        self.log.insert("end", text)
        self.log.see("end")
        self.log.configure(state="disabled")
        _append_log(text.rstrip())

    def _set_busy(self, busy: bool) -> None:
        self.busy = busy
        state = "disabled" if busy else "normal"
        for btn in self.buttons:
            try:
                btn.configure(state=state)
            except tk.TclError:
                pass
        if hasattr(self, "btn_stop"):
            try:
                self.btn_stop.configure(state="normal" if busy else "disabled")
            except tk.TclError:
                pass
        if getattr(self, "progress", None) is not None:
            if busy:
                self.progress.start(12)
            else:
                self.progress.stop()

    def _run(self, args: list[str], label: str) -> None:
        if self.busy:
            messagebox.showinfo("忙", "还有任务在跑，等它结束。", parent=self)
            return
        self._set_busy(True)
        self._log(f"\n=== {label} ===\n$ {' '.join(args)}\n")

        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"
        creation = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0

        def worker():
            try:
                proc = subprocess.Popen(
                    args, cwd=str(ROOT), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="replace", bufsize=1,
                    creationflags=creation, env=env,
                )
            except Exception as exc:
                self.queue.put(("log", f"[启动失败] {exc}\n"))
                self.queue.put(("done", 1))
                return
            self.proc = proc
            try:
                for line in proc.stdout:
                    self.queue.put(("log", line))
            except Exception as exc:
                self.queue.put(("log", f"[读取输出失败] {exc}\n"))
            code = proc.wait()
            self.proc = None
            self.queue.put(("done", code))

        threading.Thread(target=worker, daemon=True).start()

    def _stop(self) -> None:
        if self.proc is not None:
            try:
                self.proc.terminate()
                self._log("已请求停止当前任务。\n")
            except Exception as exc:
                self._log(f"停止失败：{exc}\n")

    def _drain(self) -> None:
        try:
            while True:
                msg = self.queue.get_nowait()
                kind = msg[0]
                if kind == "log":
                    self._log(msg[1])
                elif kind == "done":
                    self._log(f"--- 结束，退出码 {msg[1]} ---\n")
                    self._set_busy(False)
                    self._on_done(msg[1])
                else:
                    self._handle(kind, msg)
        except queue.Empty:
            pass
        except tk.TclError:
            return
        try:
            self.after(120, self._drain)
        except tk.TclError:
            pass


# ==========================================================================
# 首页
# ==========================================================================
class SettingsPage(BasePage):
    """接口凭证设置：可视化填写，DPAPI 加密落盘，禁止复制。"""

    def _build(self) -> None:
        self.revealed = False
        self._hide_job = None
        self._from_store = False
        self.progress = None

        self.columnconfigure(0, weight=1)

        head = ttk.Frame(self, padding=(18, 14, 18, 4))
        head.grid(row=0, column=0, sticky="ew")
        ttk.Label(head, text="设置", font=FONT_BIG).pack(anchor="w")
        ttk.Label(head, foreground="#666", text="凭证加密保存在本机。").pack(anchor="w", pady=(4, 0))

        box = ttk.LabelFrame(self, text=" 翼爪龙联 OpenAPI 凭证 ", padding=14)
        box.grid(row=1, column=0, sticky="new", padx=18, pady=(10, 8))
        box.columnconfigure(1, weight=1)

        self.ak_var = tk.StringVar()
        self.sk_var = tk.StringVar()
        self.base_var = tk.StringVar()

        ttk.Label(box, text="AccessKey").grid(row=0, column=0, sticky="w", padx=(0, 10), pady=6)
        self.ak_entry = ttk.Entry(box, textvariable=self.ak_var, show="•", width=58)
        self.ak_entry.grid(row=0, column=1, sticky="ew", pady=6)
        self.ak_entry.configure(exportselection=False)

        ttk.Label(box, text="AccessKey Secret").grid(row=1, column=0, sticky="w", padx=(0, 10), pady=6)
        self.sk_entry = ttk.Entry(box, textvariable=self.sk_var, show="•", width=58)
        self.sk_entry.grid(row=1, column=1, sticky="ew", pady=6)
        self.sk_entry.configure(exportselection=False)

        ttk.Label(box, text="接口地址").grid(row=2, column=0, sticky="w", padx=(0, 10), pady=6)
        ttk.Entry(box, textvariable=self.base_var, width=58).grid(row=2, column=1, sticky="ew", pady=6)
        ttk.Label(box, foreground="#888", text="留空用默认 https://openapi.dracalon.com").grid(
            row=3, column=1, sticky="w", pady=(0, 6))

        for widget in (self.ak_entry, self.sk_entry):
            self._block_copy(widget)

        bar = ttk.Frame(box)
        bar.grid(row=4, column=0, columnspan=2, sticky="w", pady=(8, 0))
        self.btn_reveal = ttk.Button(bar, text="显示", width=6, command=self._toggle_reveal)
        self.btn_reveal.pack(side="left", padx=(0, 8))
        self.btn_save = ttk.Button(bar, text="保存并加密", command=self._save)
        self.btn_save.pack(side="left", padx=(0, 6))
        self.btn_verify = ttk.Button(bar, text="验证凭证（只读）", command=self._verify)
        self.btn_verify.pack(side="left", padx=(0, 6))
        self.btn_clear = ttk.Button(bar, text="清除凭据", command=self._clear)
        self.btn_clear.pack(side="left")

        self.status_var = tk.StringVar(value="未设置")
        ttk.Label(box, textvariable=self.status_var, foreground="#1a6b3c").grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(10, 0))

        warn = ttk.Frame(self, padding=(18, 0, 18, 8))
        warn.grid(row=2, column=0, sticky="ew")
        self.plain_label = ttk.Label(warn, foreground="#a15c00", text="")
        self.plain_label.pack(side="left")
        self.btn_del_plain = ttk.Button(warn, text="删除明文配置", command=self._delete_plain)
        self.btn_del_plain.pack(side="left", padx=(8, 0))
        self.btn_del_plain.pack_forget()

        notes = ttk.LabelFrame(self, text=" 说明 ", padding=12)
        notes.grid(row=3, column=0, sticky="new", padx=18, pady=(0, 12))
        ttk.Label(
            notes, justify="left", foreground="#555",
            text=(
                "· 保存后加密写入 state/credentials.dat，输入框清空。\n"
                "· 「显示」临时解密，15 秒后自动隐藏。\n"
                "· 输入框禁止复制；但这只挡顺手复制，挡不住截屏或读取内存。\n"
                "· 加密绑定当前 Windows 用户，换用户或换机器都解不开。"
            ),
        ).pack(anchor="w")

        self.buttons = [self.btn_reveal, self.btn_save, self.btn_verify, self.btn_clear]
        self._refresh_status()

    # -- 复制拦截 --------------------------------------------------------
    def _block_copy(self, widget) -> None:
        for seq in ("<Control-c>", "<Control-C>", "<<Copy>>",
                    "<Control-x>", "<Control-X>", "<<Cut>>",
                    "<Button-3>", "<Shift-Insert>"):
            try:
                widget.bind(seq, lambda e: "break")
            except tk.TclError:
                pass

    # -- 状态 ------------------------------------------------------------
    def _refresh_status(self) -> None:
        if secure_store is None:
            self.status_var.set("加密模块不可用")
            return
        self.status_var.set(secure_store.describe_status())
        plain = ROOT / "dracalon_config.json"
        if plain.exists():
            self.plain_label.configure(text="检测到明文配置文件 dracalon_config.json，建议删除。")
            self.btn_del_plain.pack(side="left", padx=(8, 0))
        else:
            self.plain_label.configure(text="")
            self.btn_del_plain.pack_forget()

    def _delete_plain(self) -> None:
        path = ROOT / "dracalon_config.json"
        if not path.exists():
            self._refresh_status()
            return
        if not messagebox.askyesno("删除明文配置", f"删除 {path.name}？\n加密凭据不受影响。", parent=self):
            return
        try:
            path.unlink()
            self._refresh_status()
            messagebox.showinfo("已删除", "明文配置已删除。", parent=self)
        except Exception as exc:
            messagebox.showerror("删除失败", str(exc), parent=self)

    # -- 显示 / 隐藏 -----------------------------------------------------
    def _toggle_reveal(self) -> None:
        if self.revealed:
            self._hide()
            return
        if secure_store is None:
            messagebox.showerror("不可用", "secure_store.py 导入失败。", parent=self)
            return
        if not self.ak_var.get().strip() and not self.sk_var.get().strip():
            creds = secure_store.load_credentials()
            if not creds.get("access_key"):
                messagebox.showinfo("没有凭据", "先填写并保存，或当前还没有保存过。", parent=self)
                return
            self.ak_var.set(creds.get("access_key") or "")
            self.sk_var.set(creds.get("access_key_secret") or "")
            if not self.base_var.get().strip():
                self.base_var.set(creds.get("base_url") or "")
            self._from_store = True
        self.ak_entry.configure(show="")
        self.sk_entry.configure(show="")
        self.revealed = True
        self.btn_reveal.configure(text="隐藏")
        self._hide_job = self.after(15000, self._hide)

    def _hide(self) -> None:
        if self._hide_job is not None:
            try:
                self.after_cancel(self._hide_job)
            except Exception:
                pass
            self._hide_job = None
        self.ak_entry.configure(show="•")
        self.sk_entry.configure(show="•")
        self.revealed = False
        self.btn_reveal.configure(text="显示")
        if self._from_store:
            self.ak_var.set("")
            self.sk_var.set("")
            self._from_store = False

    def on_show(self) -> None:
        self._hide()
        self._refresh_status()

    # -- 保存 / 清除 / 验证 ----------------------------------------------
    def _clear_fields(self) -> None:
        self.ak_var.set("")
        self.sk_var.set("")
        self.base_var.set("")
        self.revealed = False
        self.btn_reveal.configure(text="显示")
        self.ak_entry.configure(show="•")
        self.sk_entry.configure(show="•")

    def _save(self) -> None:
        if secure_store is None:
            messagebox.showerror("不可用", "secure_store.py 导入失败。", parent=self)
            return
        ak = self.ak_var.get().strip()
        sk = self.sk_var.get().strip()
        if not ak or not sk:
            messagebox.showwarning("填写不完整", "AccessKey 和 Secret 都需要填写。", parent=self)
            return
        try:
            path = secure_store.save_credentials(ak, sk, self.base_var.get().strip())
        except Exception as exc:
            messagebox.showerror("保存失败", str(exc), parent=self)
            return
        self._clear_fields()
        self._refresh_status()
        messagebox.showinfo("已保存", f"已加密写入：\n{path}", parent=self)

    def _clear(self) -> None:
        if secure_store is None:
            return
        if not messagebox.askyesno("清除凭据", "删除本机保存的加密凭据？", parent=self):
            return
        try:
            secure_store.clear_credentials()
        except Exception as exc:
            messagebox.showerror("清除失败", str(exc), parent=self)
            return
        self._clear_fields()
        self._refresh_status()

    def _verify(self) -> None:
        if du is None:
            messagebox.showerror("不可用", "dracalon_upload.py 导入失败。", parent=self)
            return
        try:
            cfg = du.load_config(SimpleNamespace(config=None))
        except SystemExit as exc:
            messagebox.showerror("配置错误", str(exc), parent=self)
            return
        if not cfg.get("access_key") or not cfg.get("access_key_secret"):
            messagebox.showwarning("没有凭据", "先保存 AccessKey / Secret。", parent=self)
            return
        self._set_busy(True)

        def worker():
            try:
                status, resp = du.call_api(cfg, "GET", "/v1/account/profile")
                self.queue.put(("verify", (status, resp)))
            except BaseException as exc:
                self.queue.put(("verify", (0, {"code": 0, "msg": str(exc)})))

        threading.Thread(target=worker, daemon=True).start()

    def _handle(self, kind: str, msg: tuple) -> None:
        if kind != "verify":
            return
        self._set_busy(False)
        status, resp = msg[1]
        code = resp.get("code")
        if status == 200 and str(code) == "1":
            user = (resp.get("data") or {}).get("user") or {}
            name = user.get("nickname") or user.get("username") or "?"
            messagebox.showinfo("凭证有效", f"绑定会员：{name}", parent=self)
        else:
            messagebox.showerror("验证失败", du.describe_error(status, resp), parent=self)


class HomePage(ttk.Frame):
    def __init__(self, master, app):
        super().__init__(master, padding=24)
        self.app = app
        ttk.Label(self, text="翼爪龙联工具箱", font=FONT_BIG).pack(anchor="w", pady=(0, 20))

        cards = ttk.Frame(self)
        cards.pack(fill="x")

        novel = ttk.LabelFrame(cards, text=" 小说库 ", padding=20)
        novel.pack(side="left", fill="both", expand=True, padx=(0, 12))
        ttk.Button(novel, text="进入小说上传", command=lambda: self.app.show("novel")).pack(anchor="w")

        game = ttk.LabelFrame(cards, text=" 游戏库 ", padding=20)
        game.pack(side="left", fill="both", expand=True)
        ttk.Button(game, text="进入游戏上传", command=lambda: self.app.show("game")).pack(anchor="w")

        ttk.Label(self, foreground="#777", text="首次使用请到「设置」填写 AccessKey。").pack(
            anchor="w", pady=(16, 0))


# ==========================================================================
# 小说页
# ==========================================================================
class NovelPage(BasePage):
    def _build(self) -> None:
        self.books: list[dict] = []
        self.rows_by_iid: dict[str, dict] = {}
        self.checked: set[str] = set()
        self.dup_info: dict[str, dict] = {}
        self._check_after_crawl = False
        self._photo = None
        self._cover_cache: dict[str, object] = {}
        self.progress = None

        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)

        top = ttk.Frame(self, padding=(12, 10, 12, 4))
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(6, weight=1)

        ttk.Label(top, text="分组").grid(row=0, column=0, padx=(0, 6))
        self.group_var = tk.StringVar(value=DEFAULT_GROUP)
        ttk.Entry(top, textvariable=self.group_var, width=18).grid(row=0, column=1, padx=(0, 12))

        self.btn_login = ttk.Button(top, text="① 登录", command=self._login)
        self.btn_login.grid(row=0, column=2, padx=3)
        self.btn_crawl = ttk.Button(top, text="② 抓书架", command=self._crawl)
        self.btn_crawl.grid(row=0, column=3, padx=3)
        self.btn_enrich = ttk.Button(top, text="③ 补详情", command=self._enrich)
        self.btn_enrich.grid(row=0, column=4, padx=3)
        self.btn_taxonomy = ttk.Button(top, text="拉分类法", command=self._taxonomy)
        self.btn_taxonomy.grid(row=0, column=5, padx=(14, 3), sticky="w")
        self.btn_stop = ttk.Button(top, text="停止", command=self._stop, state="disabled")
        self.btn_stop.grid(row=0, column=7, padx=3)

        status = ttk.Frame(self, padding=(12, 0, 12, 6))
        status.grid(row=1, column=0, sticky="ew")
        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(status, textvariable=self.status_var, foreground="#555").pack(side="left")
        self.progress = ttk.Progressbar(status, mode="indeterminate", length=160)
        self.progress.pack(side="right")

        paned = ttk.Panedwindow(self, orient="horizontal")
        paned.grid(row=2, column=0, sticky="nsew", padx=12)

        left = ttk.Frame(paned)
        left.columnconfigure(0, weight=1)
        left.rowconfigure(0, weight=1)
        paned.add(left, weight=3)

        cols = ("sel", "name", "author", "cat", "words", "status", "dup", "updated", "chapter")
        self.tree = ttk.Treeview(left, columns=cols, show="headings", selectmode="browse")
        headings = {"sel": "选", "name": "书名", "author": "作者", "cat": "分类",
                    "words": "字数", "status": "状态", "dup": "查重",
                    "updated": "更新", "chapter": "最新章节"}
        widths = {"sel": 40, "name": 270, "author": 110, "cat": 90,
                  "words": 80, "status": 70, "dup": 72, "updated": 100, "chapter": 240}
        for c in cols:
            self.tree.heading(c, text=headings[c])
            self.tree.column(c, width=widths[c], stretch=c in ("name", "chapter"),
                             anchor="center" if c in ("sel", "words", "status", "dup") else "w")
        self.tree.tag_configure("dup", background="#ffeceb")
        self.tree.tag_configure("possible", background="#fff7e0")
        vsb = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        self.tree.bind("<Button-1>", self._on_click)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", self._on_double)

        right = ttk.Frame(paned, width=330)
        right.columnconfigure(0, weight=1)
        right.rowconfigure(1, weight=1)
        paned.add(right, weight=1)

        cover_box = ttk.Frame(right, padding=(8, 6))
        cover_box.grid(row=0, column=0, sticky="ew")
        self.cover_label = tk.Label(cover_box, text="选中一本书查看封面", anchor="center",
                                    background="#eceef1", foreground="#777", width=34, height=12)
        self.cover_label.pack(fill="x")
        self.cover_hint = tk.StringVar(value="")
        ttk.Label(cover_box, textvariable=self.cover_hint, foreground="#888", wraplength=300).pack(
            anchor="w", pady=(4, 0))

        intro_box = ttk.Frame(right, padding=(8, 4))
        intro_box.grid(row=1, column=0, sticky="nsew")
        intro_box.columnconfigure(0, weight=1)
        intro_box.rowconfigure(0, weight=1)
        self.intro = tk.Text(intro_box, wrap="word", font=FONT, height=10, relief="flat",
                             background="#fbfbfc", foreground="#333")
        self.intro.grid(row=0, column=0, sticky="nsew")
        self.intro.configure(state="disabled")

        actions = ttk.Frame(self, padding=(12, 8))
        actions.grid(row=3, column=0, sticky="ew")
        self.btn_all = ttk.Button(actions, text="全选", command=self._check_all)
        self.btn_all.pack(side="left", padx=(0, 4))
        self.btn_none = ttk.Button(actions, text="清空", command=self._check_none)
        self.btn_none.pack(side="left", padx=(0, 14))
        self.btn_dup = ttk.Button(actions, text="查重", command=self._check_duplicates)
        self.btn_dup.pack(side="left", padx=(0, 10))
        self.btn_preview = ttk.Button(actions, text="预览提交内容", command=self._preview)
        self.btn_preview.pack(side="left", padx=(0, 6))
        self.btn_send = ttk.Button(actions, text="提交勾选的推荐", style="Accent.TButton", command=self._send)
        self.btn_send.pack(side="left")
        ttk.Button(actions, text="打开 out 目录", command=lambda: self._open_dir(ROOT / "out")).pack(side="right")
        ttk.Button(actions, text="刷新列表", command=self._refresh_all).pack(side="right", padx=(0, 8))

        self._make_log(self, height=6)
        self.buttons = [self.btn_login, self.btn_crawl, self.btn_enrich, self.btn_taxonomy,
                        self.btn_dup, self.btn_preview, self.btn_send, self.btn_all, self.btn_none]

        self._refresh_all()
        self._log("小说页就绪。第一次使用先点「① 登录」。\n")

    def _make_log(self, parent, height: int = 7) -> tk.Text:
        box = ttk.Frame(self)
        box.grid(row=4, column=0, sticky="ew", padx=12, pady=(0, 8))
        box.columnconfigure(0, weight=1)
        text = tk.Text(box, height=height, font=MONO, wrap="word", relief="flat",
                       background="#1f2430", foreground="#d7dae0", insertbackground="#fff")
        text.grid(row=0, column=0, sticky="ew")
        sb = ttk.Scrollbar(box, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=sb.set)
        sb.grid(row=0, column=1, sticky="ns")
        text.configure(state="disabled")
        self.log = text
        return text

    # ---- 数据 ----
    def _load_books(self) -> None:
        self.books = []
        if qs is None:
            self._log("[错误] qidian_shelf.py 导入失败\n")
            return
        try:
            path = qs._find_export_json(ROOT / "out", prefer_detail=True)
        except Exception:
            path = None
        if not path:
            return
        try:
            doc = json.loads(path.read_text(encoding="utf-8-sig"))
            self.books = doc.get("books") or []
        except Exception as exc:
            self._log(f"[错误] 载入 {path} 失败：{exc}\n")
            self.books = []

    def _refresh_all(self) -> None:
        self._load_books()
        self._fill_table()
        self._set_status()

    def _fill_table(self) -> None:
        for iid in self.tree.get_children():
            self.tree.delete(iid)
        self.rows_by_iid.clear()
        self.checked.clear()
        self.dup_info = {}
        for idx, row in enumerate(self.books, 1):
            detail = row.get("detail") or {}
            bid = str(row.get("书号") or detail.get("book_id") or "")
            iid = bid or f"row{idx}"
            if iid in self.rows_by_iid:
                iid = f"{iid}_{idx}"
            self.rows_by_iid[iid] = row
            words = detail.get("word_count_text") or ""
            if not words and isinstance(detail.get("word_count"), int):
                words = f"{detail['word_count'] / 10000:.1f}万"
            self.tree.insert("", "end", iid=iid, values=(
                "☐", row.get("书名") or detail.get("title") or "",
                row.get("作者") or detail.get("author") or "",
                detail.get("chan_name") or row.get("分类") or "", words,
                detail.get("status") or "", "",
                row.get("更新时间") or "", row.get("最新章节") or "",
            ))
        if not self.books:
            self._show_intro("还没有书单。先点「① 登录」，再点「② 抓书架」。")

    def _set_status(self) -> None:
        submitted = 0
        quota = 0
        if du is not None:
            try:
                cfg = du.load_config(SimpleNamespace(config=None))
                quota = int(cfg.get("daily_quota") or 0)
                ledger = du.load_ledger(Path(cfg.get("state_file") or "state/dracalon_submissions.jsonl"))
                submitted = du.submitted_today(ledger, date.today().isoformat())
            except Exception:
                submitted = 0
        dup = sum(1 for r in self.dup_info.values() if r.get("level") == "duplicate")
        possible = sum(1 for r in self.dup_info.values() if r.get("level") == "possible")
        extra = f" ｜ 已收录 {dup} ／ 同名 {possible}" if (dup or possible) else ""
        quota_text = f" / {quota}" if quota else ""
        self.status_var.set(
            f"书单 {len(self.books)} 本 ｜ 已勾选 {len(self.checked)} 本 ｜ 今日已提交 {submitted}{quota_text} 条{extra}"
        )

    # ---- 表格交互 ----
    def _on_click(self, event):
        if self.tree.identify("region", event.x, event.y) != "cell":
            return
        if self.tree.identify_column(event.x) != "#1":
            return
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        if iid in self.checked:
            self.checked.discard(iid)
            self.tree.set(iid, "sel", "☐")
        else:
            self.checked.add(iid)
            self.tree.set(iid, "sel", "☑")
        self._set_status()
        return "break"

    def _on_select(self, _event=None) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        iid = sel[0]
        row = self.rows_by_iid.get(iid)
        if not row:
            return
        detail = row.get("detail") or {}
        self._show_intro(detail.get("intro") or "（还没有简介，点「③ 补详情」）")
        self._show_cover(iid, detail.get("cover") or detail.get("cover_small") or "")

    def _on_double(self, event):
        row = self.rows_by_iid.get(self.tree.identify_row(event.y))
        if not row:
            return
        bid = str(row.get("书号") or "")
        if bid:
            webbrowser.open(f"https://m.qidian.com/book/{bid}/")

    def _show_intro(self, text: str) -> None:
        self.intro.configure(state="normal")
        self.intro.delete("1.0", "end")
        self.intro.insert("1.0", text)
        self.intro.configure(state="disabled")

    def _show_cover(self, iid: str, url: str) -> None:
        self.cover_hint.set("")
        if not url:
            self.cover_label.configure(image="", text="这本书没有封面信息", width=34, height=12)
            self._photo = None
            return
        if not HAS_PIL:
            self.cover_label.configure(image="", text="未安装 Pillow，无法显示缩略图\n双击行可在浏览器里看",
                                       width=34, height=12)
            self.cover_hint.set(url)
            return
        if iid in self._cover_cache:
            self.cover_label.configure(image=self._cover_cache[iid], text="", width=300, height=380)
            self._photo = self._cover_cache[iid]
            return
        self.cover_label.configure(image="", text="封面加载中…", width=34, height=12)
        threading.Thread(target=self._fetch_cover, args=(iid, url), daemon=True).start()

    def _fetch_cover(self, iid: str, url: str) -> None:
        if requests is None:
            self.queue.put(("cover_fail", iid, url))
            return
        COVER_DIR.mkdir(parents=True, exist_ok=True)
        path = COVER_DIR / f"{iid}.jpg"
        try:
            if not path.exists():
                resp = requests.get(url, timeout=10, headers={"User-Agent": IMG_UA})
                resp.raise_for_status()
                path.write_bytes(resp.content)
            self.queue.put(("cover_ok", iid, str(path)))
        except Exception:
            self.queue.put(("cover_fail", iid, url))

    def _handle(self, kind: str, msg: tuple) -> None:
        if kind == "cover_ok":
            try:
                img = Image.open(msg[2])
                img.thumbnail((300, 380))
                photo = ImageTk.PhotoImage(img)
                self._cover_cache[msg[1]] = photo
                if self.tree.selection() and self.tree.selection()[0] == msg[1]:
                    self.cover_label.configure(image=photo, text="", width=300, height=380)
                    self._photo = photo
            except Exception:
                pass
        elif kind == "cover_fail":
            self.cover_label.configure(image="", text="封面加载失败", width=34, height=12)
            self.cover_hint.set(msg[2])
        elif kind == "dup_progress":
            i, total, title = msg[1]
            self.status_var.set(f"查重 {i}/{total}：{title}")
        elif kind == "dup":
            self._apply_dup(msg[1])

    def _checked_rows(self) -> list[dict]:
        return [self.rows_by_iid[i] for i in self.checked if i in self.rows_by_iid]

    def _check_all(self) -> None:
        for iid in self.rows_by_iid:
            self.checked.add(iid)
            self.tree.set(iid, "sel", "☑")
        self._set_status()

    def _check_none(self) -> None:
        for iid in list(self.checked):
            self.tree.set(iid, "sel", "☐")
        self.checked.clear()
        self._set_status()

    # ---- 查重 ----
    def _set_checked(self, iid: str, on: bool) -> None:
        if on:
            self.checked.add(iid)
            self.tree.set(iid, "sel", "☑")
        else:
            self.checked.discard(iid)
            self.tree.set(iid, "sel", "☐")

    def _check_duplicates(self) -> None:
        if lk is None:
            messagebox.showerror("缺少模块", "dracalon_lookup.py 导入失败。", parent=self)
            return
        if self.busy:
            messagebox.showinfo("忙", "等当前任务结束。", parent=self)
            return
        if not self.books:
            messagebox.showinfo("没有书单", "先抓取书架。", parent=self)
            return

        cfg: dict = {}
        if du is not None:
            try:
                cfg = du.load_config(SimpleNamespace(config=None))
            except SystemExit:
                cfg = {}
        channel = "api" if cfg.get("access_key") and cfg.get("access_key_secret") else "site"
        self._set_busy(True)
        self._log(f"\n=== 查重（{'OpenAPI' if channel == 'api' else '小说库网页'}）===\n")
        books = list(self.books)

        def worker():
            try:
                res = lk.check_books(
                    books, cfg,
                    progress=lambda i, total, title: self.queue.put(("dup_progress", (i, total, title))),
                )
                self.queue.put(("dup", res))
            except Exception as exc:
                self.queue.put(("log", f"[查重失败] {exc}\n"))
                self.queue.put(("done", 1))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_dup(self, results: dict) -> None:
        self._set_busy(False)
        self.dup_info = results or {}
        dup = possible = errors = skipped = 0
        lines: list[str] = []

        for iid, row in self.rows_by_iid.items():
            bid = str(row.get("书号") or (row.get("detail") or {}).get("book_id") or "")
            info = self.dup_info.get(bid) or {}
            level = info.get("level")
            label = ""
            tags: tuple = ()
            if level == "duplicate":
                label, tags = "已收录", ("dup",)
                dup += 1
            elif level == "possible":
                label, tags = "同名", ("possible",)
                possible += 1
            elif level == "error":
                label = "失败"
                errors += 1
            elif level == "skipped":
                label = "未查"
                skipped += 1
            self.tree.set(iid, "dup", label)
            self.tree.item(iid, tags=tags)

            if level in ("duplicate", "possible"):
                self._set_checked(iid, False)
                match = (info.get("matches") or [{}])[0]
                title = row.get("书名") or match.get("title") or "?"
                author = match.get("author") or row.get("作者") or "未知作者"
                lines.append(f"· {title}（{author}）")

        if dup or possible:
            self._log(f"查重：已收录 {dup} 本，同名待确认 {possible} 本"
                      + (f"，查询失败 {errors} 本" if errors else "")
                      + (f"，未检查 {skipped} 本（已达本轮请求上限）" if skipped else "") + "\n")
            text = "站内可能已经存在这些书：\n\n" + "\n".join(lines[:12])
            if len(lines) > 12:
                text += f"\n… 共 {len(lines)} 本"
            text += "\n\n已默认从本次提交中移除。要保留它们吗？\n（选「是」保留，选「否」保持移除）"
            if messagebox.askyesno("查重警告", text, parent=self):
                for iid, row in self.rows_by_iid.items():
                    bid = str(row.get("书号") or (row.get("detail") or {}).get("book_id") or "")
                    if (self.dup_info.get(bid) or {}).get("level") in ("duplicate", "possible"):
                        self._set_checked(iid, True)
                self._log("已保留重复项。\n")
        else:
            self._log("查重完成：未发现站内已有条目"
                      + (f"（{errors} 本查询失败）" if errors else "")
                      + (f"（{skipped} 本因本轮请求上限未检查，可稍后再跑）" if skipped else "") + "。\n")
        self._set_status()

    # ---- 任务 ----
    def _login(self) -> None:
        self._run(_cli_cmd("qidian_shelf", ["login", "--timeout", "600"]),
                  "扫码登录（在弹出的浏览器窗口里操作）")

    def _crawl(self) -> None:
        group = self.group_var.get().strip()
        args = _cli_cmd("qidian_shelf", ["crawl", "--detail", "--detail-interval", "1.2"])
        if group:
            args += ["-g", group]
        self._check_after_crawl = True
        self._run(args, f"抓取书架「{group or '默认'}」并补介绍页")

    def _enrich(self) -> None:
        self._run(_cli_cmd("qidian_shelf", ["enrich", "--interval", "1.2"]), "补介绍页")

    def _taxonomy(self) -> None:
        self._run(_cli_cmd("dracalon_upload", ["taxonomy"]), "拉取翼爪龙联分类法")

    def _on_done(self, code: int) -> None:
        pending = self._check_after_crawl
        self._check_after_crawl = False
        self._refresh_all()
        if pending and code == 0:
            self._check_duplicates()

    def _preview(self) -> None:
        if du is None:
            messagebox.showerror("缺少模块", "dracalon_upload.py 导入失败。", parent=self)
            return
        rows = self._checked_rows() or self.books
        if not rows:
            messagebox.showinfo("没有数据", "还没有书单，先抓取。", parent=self)
            return
        try:
            cfg = du.load_config(SimpleNamespace(config=None))
            covers = du.load_covers(cfg, None)
            taxonomy = du.load_taxonomy_cache(cfg)
            payloads = []
            for row in rows:
                detail = row.get("detail") or {}
                payload, _reason = du.build_payload(row, detail, covers, cfg, taxonomy, False)
                if payload:
                    payloads.append({"bid": str(row.get("书号") or ""), "payload": payload})
        except Exception as exc:
            messagebox.showerror("预览失败", f"{exc}\n{traceback.format_exc(limit=2)}", parent=self)
            return
        if not payloads:
            messagebox.showinfo("没有可提交的内容", "这些书缺少书名/书号。", parent=self)
            return
        self._show_payload_window([p["payload"] for p in payloads], f"提交预览（{len(payloads)} 条）")

    def _show_payload_window(self, payloads: list[dict], title: str) -> None:
        top = tk.Toplevel(self)
        top.title(title)
        top.geometry("820x640")
        top.transient(self.winfo_toplevel())
        text = tk.Text(top, wrap="none", font=MONO)
        text.pack(fill="both", expand=True, padx=10, pady=(10, 6))
        text.insert("1.0", json.dumps(payloads, ensure_ascii=False, indent=2))
        text.configure(state="disabled")
        bar = ttk.Frame(top, padding=(10, 0, 10, 10))
        bar.pack(fill="x")

        def copy_all():
            self.clipboard_clear()
            self.clipboard_append(text.get("1.0", "end"))
            messagebox.showinfo("已复制", "JSON 已复制到剪贴板。", parent=top)

        ttk.Button(bar, text="复制全部", command=copy_all).pack(side="right")
        ttk.Button(bar, text="关闭", command=top.destroy).pack(side="right", padx=(0, 8))

    def _send(self) -> None:
        rows = self._checked_rows()
        if not rows:
            messagebox.showinfo("先勾选", "勾选要提交的书，或用「全选」。", parent=self)
            return
        bids = [str(r.get("书号") or "") for r in rows if str(r.get("书号") or "")]
        if not bids:
            messagebox.showerror("缺少书号", "勾选的书没有书号，先重新抓取。", parent=self)
            return
        titles = [r.get("书名") or "?" for r in rows]
        preview = "\n".join(f"· {t}" for t in titles[:8]) + (f"\n… 共 {len(titles)} 本" if len(titles) > 8 else "")
        if not messagebox.askyesno("确认提交", f"提交 {len(bids)} 条小说推荐：\n\n{preview}\n\n提交后进入审核，不能撤回。继续吗？",
                                   parent=self):
            return
        self._run(_cli_cmd("dracalon_upload", ["send", "--only", ",".join(bids)]),
                  f"提交 {len(bids)} 条推荐")

    def _open_dir(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(path))
        except Exception:
            webbrowser.open(path.as_uri())


# ==========================================================================
# 游戏页
# ==========================================================================
class ScrollFrame(ttk.Frame):
    """可竖向滚动的容器：把内容放进 .inner。"""

    def __init__(self, master):
        super().__init__(master)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(self, borderwidth=0, highlightthickness=0, background="#f4f5f7")
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.vsb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.vsb.grid(row=0, column=1, sticky="ns")
        self.canvas.configure(yscrollcommand=self.vsb.set)
        self.inner = ttk.Frame(self.canvas)
        self._window = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.inner.bind("<Configure>", self._on_inner)
        self.canvas.bind("<Configure>", self._on_canvas)
        try:
            self.bind_all("<MouseWheel>", self._wheel, add="+")
        except tk.TclError:
            pass

    def _on_inner(self, _event=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas(self, event):
        self.canvas.itemconfigure(self._window, width=event.width)

    def _wheel(self, event):
        if not self.winfo_ismapped():
            return
        try:
            self.canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")
        except tk.TclError:
            pass


class GamePage(BasePage):
    """游戏上传页（新版接口）：支持数字游戏 / 桌游 / 游戏 MOD，含站内查重。"""

    PLATFORM_LABELS = [
        ("windows", "Windows"), ("macos", "macOS"), ("linux", "Linux"),
        ("ios", "iOS"), ("android", "Android"), ("switch", "Switch"),
        ("ps5", "PS5"), ("ps4", "PS4"), ("xbox", "Xbox"), ("web", "Web"),
        ("tabletop", "桌游"),
    ]
    KIND_CHOICES = (("digital", "数字游戏"), ("tabletop", "桌游"), ("mod", "游戏 MOD"))

    def _build(self) -> None:
        self.game: dict | None = None
        self.all_shots: list[dict[str, str]] = []
        self.shots: list[dict[str, str]] = []
        self.links: list[dict[str, str]] = []
        self.store_url = ""
        self.taxonomy: dict | None = None
        self.genre_ids: list[str] = []
        self.tag_ids: list[str] = []
        self.dup_result: dict | None = None
        self._dup_url = ""
        self._pending_selector: str | None = None
        self._photo = None
        self._shot_photo = None
        self._img_cache: dict[str, object] = {}
        self.progress = None

        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)

        top = ttk.Frame(self, padding=(12, 10, 12, 4))
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(1, weight=1)

        ttk.Label(top, text="Steam/工坊/HTML").grid(row=0, column=0, padx=(0, 6))
        self.url_var = tk.StringVar()
        ttk.Entry(top, textvariable=self.url_var).grid(row=0, column=1, sticky="ew", padx=(0, 10))
        ttk.Label(top, text="截图上限").grid(row=0, column=2, padx=(0, 4))
        self.limit_var = tk.StringVar(value="6")
        ttk.Spinbox(top, from_=0, to=8, width=3, textvariable=self.limit_var).grid(row=0, column=3, padx=(0, 10))
        self.btn_fetch = ttk.Button(top, text="抓取这款游戏", command=self._fetch)
        self.btn_fetch.grid(row=0, column=4, padx=3)
        self.btn_dup = ttk.Button(top, text="站内查重", command=self._check_duplicate)
        self.btn_dup.grid(row=0, column=5, padx=3)
        self.btn_new = ttk.Button(top, text="清空表单", command=self._reset_form)
        self.btn_new.grid(row=0, column=6, padx=3)
        self.btn_stop = ttk.Button(top, text="停止", command=self._stop, state="disabled")
        self.btn_stop.grid(row=0, column=7, padx=(6, 0))
        self.progress = ttk.Progressbar(top, mode="indeterminate", length=120)
        self.progress.grid(row=0, column=8, padx=(10, 0))

        banner = ttk.Frame(self, padding=(12, 0, 12, 4))
        banner.grid(row=1, column=0, sticky="ew")
        banner.columnconfigure(0, weight=1)
        self.dup_var = tk.StringVar(value="查重：尚未检查")
        self.dup_label = tk.Label(banner, textvariable=self.dup_var, anchor="w", justify="left",
                                  foreground="#666", wraplength=1050)
        self.dup_label.grid(row=0, column=0, sticky="ew")
        self.btn_open_site = ttk.Button(banner, text="打开站内页", width=10, command=self._open_site)
        self.btn_open_site.grid(row=0, column=1, padx=(8, 0))
        self.btn_open_site.grid_remove()

        body = ttk.Panedwindow(self, orient="horizontal")
        body.grid(row=2, column=0, sticky="nsew", padx=12)
        self.rowconfigure(2, weight=1)
        left_host = ScrollFrame(body)
        right = ttk.Frame(body)
        body.add(left_host, weight=2)
        body.add(right, weight=3)

        self._build_form(left_host.inner)
        self._build_content(right)

        actions = ttk.Frame(self, padding=(12, 8))
        actions.grid(row=3, column=0, sticky="ew")
        self.btn_save = ttk.Button(actions, text="保存草稿", command=self._save)
        self.btn_save.pack(side="left", padx=(0, 6))
        self.btn_load = ttk.Button(actions, text="载入草稿", command=self._load)
        self.btn_load.pack(side="left", padx=(0, 14))
        self.btn_preview = ttk.Button(actions, text="预览提交内容", command=self._preview)
        self.btn_preview.pack(side="left", padx=(0, 6))
        self.btn_submit = ttk.Button(actions, text="提交游戏推荐", style="Accent.TButton", command=self._submit)
        self.btn_submit.pack(side="left")
        ttk.Button(actions, text="打开 out 目录", command=lambda: self._open_dir(ROOT / "out")).pack(side="right")
        ttk.Button(actions, text="获取游戏分类法", command=self._fetch_taxonomy).pack(side="right", padx=(0, 8))

        self._make_log(self, height=6)

        self.buttons = [self.btn_fetch, self.btn_dup, self.btn_new, self.btn_save,
                        self.btn_load, self.btn_preview, self.btn_submit]
        self._load_taxonomy_from_cache()
        self._reset_form(initial=True)
        self._log("粘贴 Steam 链接点「抓取这款游戏」；MOD 可清空表单后手工填写。\n")

    def _make_log(self, parent, height: int = 6) -> tk.Text:
        box = ttk.Frame(self)
        box.grid(row=4, column=0, sticky="ew", padx=12, pady=(0, 8))
        box.columnconfigure(0, weight=1)
        text = tk.Text(box, height=height, font=MONO, wrap="word", relief="flat",
                       background="#1f2430", foreground="#d7dae0", insertbackground="#fff")
        text.grid(row=0, column=0, sticky="ew")
        sb = ttk.Scrollbar(box, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=sb.set)
        sb.grid(row=0, column=1, sticky="ns")
        text.configure(state="disabled")
        self.log = text
        return text

    # ------------------------------------------------------------------
    # 左侧表单
    # ------------------------------------------------------------------
    def _build_form(self, parent) -> None:
        parent.columnconfigure(0, weight=1)
        box = ttk.LabelFrame(parent, text=" 基础信息 ", padding=10)
        box.pack(fill="both", expand=True, padx=(0, 8), pady=(0, 8))
        box.columnconfigure(1, weight=1)

        def label(r, text):
            ttk.Label(box, text=text).grid(row=r, column=0, sticky="w", pady=3, padx=(0, 8))

        self.name_var = tk.StringVar()
        self.dev_var = tk.StringVar()
        self.pub_var = tk.StringVar()
        self.release_var = tk.StringVar()
        self.cover_var = tk.StringVar()
        self.host_var = tk.StringVar()

        label(0, "名称")
        ttk.Entry(box, textvariable=self.name_var).grid(row=0, column=1, sticky="ew", pady=3)

        label(1, "推荐类型")
        kind_box = ttk.Frame(box)
        kind_box.grid(row=1, column=1, sticky="w", pady=3)
        self.kind_var = tk.StringVar(value="digital")
        for val, text in self.KIND_CHOICES:
            ttk.Radiobutton(kind_box, text=text, value=val, variable=self.kind_var,
                            command=self._on_kind_change).pack(side="left", padx=(0, 10))

        label(2, "所属游戏")
        self.host_entry = ttk.Entry(box, textvariable=self.host_var)
        self.host_entry.grid(row=2, column=1, sticky="ew", pady=3)
        self.host_hint = ttk.Label(box, text="仅「游戏 MOD」需要填写（MOD 所属的游戏名）",
                                   foreground="#888")
        self.host_hint.grid(row=3, column=1, sticky="w", pady=(0, 2))

        label(4, "开发商")
        ttk.Entry(box, textvariable=self.dev_var).grid(row=4, column=1, sticky="ew", pady=3)
        label(5, "发行商")
        ttk.Entry(box, textvariable=self.pub_var).grid(row=5, column=1, sticky="ew", pady=3)
        label(6, "发售日")
        ttk.Entry(box, textvariable=self.release_var).grid(row=6, column=1, sticky="ew", pady=3)

        label(7, "授权类型")
        auth_box = ttk.Frame(box)
        auth_box.grid(row=7, column=1, sticky="w", pady=3)
        self.auth_var = tk.IntVar(value=3)
        for val, text in ((1, "1 官方代表"), (2, "2 已获授权"), (3, "3 未获授权（默认）")):
            ttk.Radiobutton(auth_box, text=text, value=val, variable=self.auth_var).pack(side="left", padx=(0, 10))

        label(8, "平台")
        plat_box = ttk.Frame(box)
        plat_box.grid(row=8, column=1, sticky="w", pady=3)
        self.plat_vars: dict[str, tk.BooleanVar] = {}
        for i, (key, text) in enumerate(self.PLATFORM_LABELS):
            var = tk.BooleanVar(value=(key == "windows"))
            self.plat_vars[key] = var
            ttk.Checkbutton(plat_box, text=text, variable=var).grid(
                row=i // 4, column=i % 4, sticky="w", padx=(0, 10), pady=1)

        label(9, "封面")
        cover_box = ttk.Frame(box)
        cover_box.grid(row=9, column=1, sticky="ew", pady=3)
        cover_box.columnconfigure(0, weight=1)
        ttk.Entry(cover_box, textvariable=self.cover_var).grid(row=0, column=0, sticky="ew")
        ttk.Button(cover_box, text="预览", width=6, command=self._preview_cover).grid(row=0, column=1, padx=(6, 0))

        self.cover_thumb = tk.Label(box, text="", background="#eceef1", foreground="#777",
                                    width=34, height=8)
        self.cover_thumb.grid(row=10, column=0, columnspan=2, sticky="w", pady=(8, 0))

        label(11, "类型 / 标签")
        tax_box = ttk.Frame(box)
        tax_box.grid(row=11, column=1, sticky="ew", pady=3)
        tax_box.columnconfigure(0, weight=1)
        self.genre_var = tk.StringVar(value="未选择")
        self.tag_var = tk.StringVar(value="未选择")
        line1 = ttk.Frame(tax_box)
        line1.grid(row=0, column=0, sticky="ew")
        line1.columnconfigure(1, weight=1)
        ttk.Button(line1, text="选择类型…", width=10, command=lambda: self._open_selector("genre")).grid(row=0, column=0)
        ttk.Label(line1, textvariable=self.genre_var, foreground="#555").grid(row=0, column=1, sticky="w", padx=(8, 0))
        line2 = ttk.Frame(tax_box)
        line2.grid(row=1, column=0, sticky="ew", pady=(3, 0))
        line2.columnconfigure(1, weight=1)
        ttk.Button(line2, text="选择标签…", width=10, command=lambda: self._open_selector("tag")).grid(row=0, column=0)
        ttk.Label(line2, textvariable=self.tag_var, foreground="#555").grid(row=0, column=1, sticky="w", padx=(8, 0))
        self.tax_status = ttk.Label(tax_box, text="", foreground="#888")
        self.tax_status.grid(row=2, column=0, sticky="w", pady=(2, 0))

        label(12, "外部链接")
        link_box = ttk.Frame(box)
        link_box.grid(row=12, column=1, sticky="nsew", pady=3)
        link_box.columnconfigure(0, weight=1)
        self.link_tree = ttk.Treeview(link_box, columns=("type", "url"), show="headings", height=3)
        self.link_tree.heading("type", text="类型")
        self.link_tree.heading("url", text="地址")
        self.link_tree.column("type", width=90, anchor="center")
        self.link_tree.column("url", width=300)
        self.link_tree.grid(row=0, column=0, sticky="ew")
        btns = ttk.Frame(link_box)
        btns.grid(row=1, column=0, sticky="w", pady=(4, 0))
        ttk.Button(btns, text="添加", width=6, command=self._add_link).pack(side="left", padx=(0, 4))
        ttk.Button(btns, text="删除", width=6, command=self._del_link).pack(side="left")

    def _build_content(self, parent) -> None:
        intro_box = ttk.LabelFrame(parent, text=" 简介（来自「关于此游戏」，可编辑，10–5000 字） ", padding=8)
        intro_box.pack(fill="both", expand=True)
        intro_box.columnconfigure(0, weight=1)
        intro_box.rowconfigure(0, weight=1)

        self.intro = tk.Text(intro_box, wrap="word", font=FONT, height=14, relief="flat",
                             background="#fbfbfc", foreground="#333")
        self.intro.grid(row=0, column=0, sticky="nsew")
        self.intro.bind("<KeyRelease>", lambda _e: self._update_intro_count())

        bar = ttk.Frame(intro_box)
        bar.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        self.intro_count = tk.StringVar(value="0 字")
        ttk.Label(bar, textvariable=self.intro_count, foreground="#777").pack(side="left")
        ttk.Button(bar, text="恢复 Steam 原文", command=self._restore_intro).pack(side="right")

        shot_box = ttk.LabelFrame(parent, text=" 截图（最多 8 张，可编辑说明） ", padding=8)
        shot_box.pack(fill="both", expand=False, pady=(8, 0))
        shot_box.columnconfigure(0, weight=1)
        self.shot_tree = ttk.Treeview(shot_box, columns=("i", "url", "caption"), show="headings", height=5)
        self.shot_tree.heading("i", text="#")
        self.shot_tree.heading("url", text="地址")
        self.shot_tree.heading("caption", text="说明")
        self.shot_tree.column("i", width=36, anchor="center")
        self.shot_tree.column("url", width=430)
        self.shot_tree.column("caption", width=180)
        self.shot_tree.grid(row=0, column=0, sticky="ew")
        sb = ttk.Scrollbar(shot_box, orient="vertical", command=self.shot_tree.yview)
        self.shot_tree.configure(yscrollcommand=sb.set)
        sb.grid(row=0, column=1, sticky="ns")
        self.shot_tree.bind("<Double-1>", self._open_shot)

        btns = ttk.Frame(shot_box)
        btns.grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))
        ttk.Button(btns, text="删除选中", width=9, command=self._del_shot).pack(side="left", padx=(0, 4))
        ttk.Button(btns, text="添加地址", width=9, command=self._add_shot).pack(side="left", padx=(0, 4))
        ttk.Button(btns, text="编辑说明", width=9, command=self._edit_caption).pack(side="left", padx=(0, 4))
        ttk.Button(btns, text="按上限重截", width=10, command=self._apply_limit).pack(side="left", padx=(0, 4))
        ttk.Button(btns, text="打开选中", width=9, command=lambda: self._open_shot(None)).pack(side="left")

    # ------------------------------------------------------------------
    # 分类法 / 类型标签
    # ------------------------------------------------------------------
    def _cfg(self) -> dict:
        if dg is None:
            return {}
        try:
            return dg._cfg()
        except SystemExit:
            return {}
        except Exception:
            return {}

    def _load_taxonomy_from_cache(self) -> None:
        if dg is None:
            return
        try:
            self.taxonomy = dg.load_game_taxonomy_cache(self._cfg())
        except Exception:
            self.taxonomy = None
        self._refresh_taxonomy_labels()

    def _fetch_taxonomy(self) -> None:
        if dg is None:
            messagebox.showerror("缺少模块", "dracalon_game.py 导入失败。", parent=self)
            return
        if self.busy:
            messagebox.showinfo("忙", "还有任务在跑，等它结束。", parent=self)
            return
        self._set_busy(True)
        self._log("\n=== 拉取游戏分类法 ===\n")

        def worker():
            try:
                data = dg.fetch_game_taxonomy(dg._cfg())
                self.queue.put(("taxonomy", data))
            except BaseException as exc:
                self.queue.put(("log", f"[分类法失败] {exc}\n"))
                self.queue.put(("taxonomy", None))

        threading.Thread(target=worker, daemon=True).start()

    def _id_name_map(self, kind: str) -> dict:
        if not self.taxonomy:
            return {}
        key = "genres" if kind == "genre" else "tags"
        return {str(it.get("id")): str(it.get("name") or it.get("code") or it.get("id"))
                for it in (self.taxonomy.get(key) or [])}

    def _refresh_taxonomy_labels(self) -> None:
        gmap = self._id_name_map("genre")
        tmap = self._id_name_map("tag")
        genres = [gmap.get(i, i) for i in self.genre_ids]
        tags = [tmap.get(i, i) for i in self.tag_ids]
        try:
            self.genre_var.set("、".join(genres) if genres else "未选择")
            self.tag_var.set("、".join(tags) if tags else "未选择")
        except Exception:
            pass
        if self.taxonomy:
            n_g = len((self.taxonomy.get("genres") or []))
            n_t = len((self.taxonomy.get("tags") or []))
            try:
                self.tax_status.configure(text=f"分类法已加载：类型 {n_g} 个 / 标签 {n_t} 个")
            except Exception:
                pass
        else:
            try:
                self.tax_status.configure(text="分类法未加载，点底部「获取游戏分类法」")
            except Exception:
                pass

    def _open_selector(self, kind: str) -> None:
        if not self.taxonomy:
            self._load_taxonomy_from_cache()
        if not self.taxonomy:
            if messagebox.askyesno("还没有分类法",
                                   "需要先拉取游戏分类法（GET /v1/game/taxonomy）。现在拉取吗？",
                                   parent=self):
                self._pending_selector = kind
                self._fetch_taxonomy()
            return
        items = list(self.taxonomy.get("genres" if kind == "genre" else "tags") or [])
        if not items:
            messagebox.showinfo("没有数据", "分类法里没有可选项。", parent=self)
            return
        limit = 5 if kind == "genre" else 20
        existing = set(self.genre_ids if kind == "genre" else self.tag_ids)
        title = "选择游戏类型（最多 5 个）" if kind == "genre" else "选择标签（最多 20 个）"

        top = tk.Toplevel(self)
        top.title(title)
        top.geometry("520x560")
        top.transient(self.winfo_toplevel())
        top.grab_set()
        top.columnconfigure(0, weight=1)
        top.rowconfigure(2, weight=1)

        q_var = tk.StringVar()
        search = ttk.Entry(top, textvariable=q_var)
        search.grid(row=0, column=0, sticky="ew", padx=10, pady=(10, 4))
        ttk.Label(top, text="可输入关键词过滤；按住 Ctrl / Shift 多选。", foreground="#888").grid(
            row=1, column=0, sticky="w", padx=10)

        list_frame = ttk.Frame(top)
        list_frame.grid(row=2, column=0, sticky="nsew", padx=10, pady=6)
        list_frame.columnconfigure(0, weight=1)
        list_frame.rowconfigure(0, weight=1)
        listbox = tk.Listbox(list_frame, selectmode="extended", exportselection=False, height=18)
        listbox.grid(row=0, column=0, sticky="nsew")
        lsb = ttk.Scrollbar(list_frame, orient="vertical", command=listbox.yview)
        listbox.configure(yscrollcommand=lsb.set)
        lsb.grid(row=0, column=1, sticky="ns")

        shown: list[dict] = []

        def refresh(*_a):
            q = q_var.get().strip().lower()
            listbox.delete(0, "end")
            shown.clear()
            for it in items:
                name = str(it.get("name") or "")
                code = str(it.get("code") or "")
                if q and q not in name.lower() and q not in code.lower():
                    continue
                shown.append(it)
                listbox.insert("end", f"{name}（{code or it.get('id')}）")
            for i, it in enumerate(shown):
                if str(it.get("id")) in existing:
                    listbox.selection_set(i)

        def ok():
            sel = [shown[i] for i in listbox.curselection()]
            if len(sel) > limit:
                messagebox.showwarning("选多了", f"最多选择 {limit} 个。", parent=top)
                return
            ids = [str(it.get("id")) for it in sel if it.get("id") is not None]
            if kind == "genre":
                self.genre_ids = ids
            else:
                self.tag_ids = ids
            self._refresh_taxonomy_labels()
            top.destroy()

        bar = ttk.Frame(top)
        bar.grid(row=3, column=0, sticky="e", padx=10, pady=(0, 10))
        ttk.Button(bar, text="确定", command=ok).pack(side="right", padx=(6, 0))
        ttk.Button(bar, text="取消", command=top.destroy).pack(side="right")
        search.bind("<KeyRelease>", refresh)
        refresh()
        search.focus_set()

    # ------------------------------------------------------------------
    # 抓取 / 查重
    # ------------------------------------------------------------------
    def _fetch(self) -> None:
        if sg is None:
            messagebox.showerror("缺少模块", "steam_game.py 导入失败。", parent=self)
            return
        raw = self.url_var.get().strip()
        if not raw:
            messagebox.showinfo("填链接",
                                "粘贴 Steam 商店链接、创意工坊链接，或本地 HTML 文件路径。",
                                parent=self)
            return
        limit = self._limit()
        local_file = (not raw.lower().startswith(("http://", "https://"))) and Path(raw).is_file()
        workshop = (not local_file) and sg.is_workshop_url(raw)
        appid = ""
        if not local_file and not workshop:
            try:
                appid = sg.parse_app_id(raw)
            except Exception as exc:
                messagebox.showerror("链接不对", str(exc), parent=self)
                return
        if local_file:
            label = f"本地页面 {raw}"
        elif workshop:
            label = f"创意工坊 {raw}"
        else:
            label = f"Steam appid {appid}"
        self._set_busy(True)
        self._log(f"\n=== 抓取 {label} ===\n")

        def worker():
            try:
                if local_file:
                    game = sg.load_game(raw, max_shots=8)
                elif workshop:
                    game = sg.fetch_workshop(raw)
                    game["screenshots_total"] = 0
                else:
                    # 先按 8 张抓全，界面上再按「截图上限」截取，方便事后调数量
                    game = sg.fetch_game(appid, max_shots=8)
                self.queue.put(("game", (game, limit)))
            except Exception as exc:
                self.queue.put(("game_fail", str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _limit(self) -> int:
        try:
            return max(0, min(8, int(self.limit_var.get())))
        except Exception:
            return 6

    def _check_duplicate(self, auto: bool = False) -> None:
        if lk is None:
            messagebox.showerror("缺少模块", "dracalon_lookup.py 导入失败。", parent=self)
            return
        name = self.name_var.get().strip()
        if not name:
            if not auto:
                messagebox.showinfo("先填名称", "先抓取游戏或填写游戏名称，再查重。", parent=self)
            return
        if self.busy:
            if not auto:
                messagebox.showinfo("忙", "等当前任务结束。", parent=self)
            return
        kind = self.kind_var.get()
        host = self.host_var.get().strip() if kind == "mod" else ""
        dev = "、".join(self._split_names(self.dev_var.get()))
        cfg = self._cfg()
        info = self.game or {}
        aliases = list(info.get("name_aliases") or [])
        if not aliases and sg is not None:
            try:
                aliases = sg.name_variants(name)
            except Exception:
                aliases = []
        app_id = str(info.get("app_id") or "")
        workshop_id = str(info.get("workshop_id") or "")
        self._set_busy(True)
        self.dup_var.set("查重：正在读取站内游戏库…")
        self.dup_label.configure(foreground="#666")
        self.btn_open_site.grid_remove()

        def worker():
            try:
                res = lk.find_game_matches(
                    name, kind=kind, host=host, developer=dev, cfg=cfg,
                    aliases=aliases, app_id=app_id, workshop_id=workshop_id,
                    progress=lambda p, tp, n: self.queue.put(("dup_progress", (p, tp, n))),
                )
                self.queue.put(("game_dup", res))
            except BaseException as exc:
                self.queue.put(("game_dup", {"level": "error", "matches": [], "checked": 0,
                                             "channel": "", "error": str(exc)}))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_game_dup(self, res: dict) -> None:
        self._set_busy(False)
        self.dup_result = res or {}
        level = self.dup_result.get("level")
        matches = self.dup_result.get("matches") or []
        checked = self.dup_result.get("checked") or 0
        channel = self.dup_result.get("channel") or ""
        self._dup_url = ""
        if level == "error":
            self.dup_var.set(f"查重失败：{self.dup_result.get('error')}")
            self.dup_label.configure(foreground="#b00020")
            return
        if level == "none":
            aliases = self.dup_result.get("alias_checked") or []
            extra = f"，另试别名 {len(aliases)} 个" if aliases else ""
            if channel == "no-index":
                self.dup_var.set("查重：快速搜索未发现匹配（为避免频繁抓取，未拉全量索引；可配置凭证或做全量查重）")
            else:
                self.dup_var.set(f"查重：站内未发现匹配（已核对 {checked} 条{extra}，来源 {channel or '-'}）")
            self.dup_label.configure(foreground="#1a6b3c")
            return
        KIND_CN = {"digital": "游戏", "tabletop": "桌游", "mod": "MOD"}
        parts = []
        for m in matches[:6]:
            label = KIND_CN.get(str(m.get("kind")), str(m.get("kind") or ""))
            host = str(m.get("host") or "")
            extra = f" / {host}" if host else ""
            reason = str(m.get("reason") or "")
            reason_text = f"；{reason}" if reason else ""
            parts.append(f"{m.get('title')}（{label}{extra}{reason_text}）")
        prefix = "站内已收录或同名" if level == "duplicate" else "站内发现相似条目"
        text = prefix + "：" + "；".join(parts)
        if len(matches) > 6:
            text += f" … 共 {len(matches)} 个"
        self.dup_var.set(text)
        self.dup_label.configure(foreground="#b00020" if level == "duplicate" else "#a15c00")
        first = next((m.get("url") for m in matches if m.get("url")), "")
        self._dup_url = first
        if first:
            self.btn_open_site.grid()
        self._log(f"[查重] {text}\n")

    def _open_site(self) -> None:
        url = self._dup_url or "https://www.dracalon.com/games"
        webbrowser.open(url)

    # ------------------------------------------------------------------
    # 简介 / 截图 / 链接 / 封面
    # ------------------------------------------------------------------
    def _set_intro(self, text: str) -> None:
        self.intro.delete("1.0", "end")
        self.intro.insert("1.0", text or "")
        self._update_intro_count()

    def _restore_intro(self) -> None:
        if self.game:
            self._set_intro(self.game.get("intro") or "")

    def _update_intro_count(self) -> None:
        n = len(self.intro.get("1.0", "end-1c").strip())
        self.intro_count.set(f"{n} 字" + ("" if 10 <= n <= 5000 else "（超出 10–5000）"))

    @staticmethod
    def _is_image_url(url: str) -> bool:
        url = str(url or "").strip()
        if url.startswith(("http://", "https://")):
            return True
        return url.startswith("/") and not url.startswith("//")

    def _fill_shots(self) -> None:
        for iid in self.shot_tree.get_children():
            self.shot_tree.delete(iid)
        for i, shot in enumerate(self.shots, 1):
            self.shot_tree.insert("", "end", values=(i, shot.get("url") or "", shot.get("caption") or ""))

    def _apply_limit(self) -> None:
        if not self.all_shots:
            return
        self.shots = [dict(s) for s in self.all_shots[: self._limit()]]
        self._fill_shots()

    def _shot_index(self) -> int:
        sel = self.shot_tree.selection()
        if not sel:
            return -1
        return self.shot_tree.index(sel[0])

    def _del_shot(self) -> None:
        idx = self._shot_index()
        if 0 <= idx < len(self.shots):
            self.shots.pop(idx)
            self._fill_shots()

    def _add_shot(self) -> None:
        url = simpledialog.askstring("添加截图", "截图地址（http/https 或 / 开头的站内路径）", parent=self)
        if not url:
            return
        url = url.strip()
        if not self._is_image_url(url):
            messagebox.showerror("地址不对", "需要 http(s) 开头，或以 / 开头的站内路径。", parent=self)
            return
        if len(self.shots) >= 8:
            messagebox.showinfo("满了", "接口最多 8 张截图。", parent=self)
            return
        self.shots.append({"url": url, "caption": ""})
        self._fill_shots()

    def _edit_caption(self) -> None:
        idx = self._shot_index()
        if not (0 <= idx < len(self.shots)):
            messagebox.showinfo("先选中", "先选中一条截图，再编辑说明。", parent=self)
            return
        current = self.shots[idx].get("caption") or ""
        caption = simpledialog.askstring("截图说明", "说明文字（可留空）", initialvalue=current, parent=self)
        if caption is None:
            return
        self.shots[idx]["caption"] = caption.strip()
        self._fill_shots()

    def _open_shot(self, _event=None) -> None:
        idx = self._shot_index()
        if not (0 <= idx < len(self.shots)):
            return
        url = self.shots[idx].get("url") or ""
        if url.startswith("/"):
            url = "https://www.dracalon.com" + url
        if url:
            webbrowser.open(url)

    def _fill_links(self) -> None:
        for iid in self.link_tree.get_children():
            self.link_tree.delete(iid)
        for link in self.links:
            self.link_tree.insert("", "end", values=(link.get("type"), link.get("url")))

    def _add_link(self) -> None:
        types = (list(dg.GET_TYPES) + list(dg.RELATED_TYPES)) if dg else ["steam", "official", "other"]
        top = tk.Toplevel(self)
        top.title("添加链接")
        top.transient(self.winfo_toplevel())
        top.grab_set()
        ttk.Label(top, text="类型").grid(row=0, column=0, padx=8, pady=8, sticky="w")
        type_var = tk.StringVar(value="nexusmods" if self.kind_var.get() == "mod" else "steam")
        ttk.Combobox(top, textvariable=type_var, values=types, width=22, state="readonly").grid(
            row=0, column=1, padx=8, pady=8, sticky="w")
        ttk.Label(top, text="地址").grid(row=1, column=0, padx=8, pady=8, sticky="w")
        url_var = tk.StringVar()
        ttk.Entry(top, textvariable=url_var, width=50).grid(row=1, column=1, padx=8, pady=8)

        def ok():
            url = url_var.get().strip()
            if not url.startswith(("http://", "https://")):
                messagebox.showerror("地址不对", "需要 http(s) 开头。", parent=top)
                return
            if len(self.links) >= 6:
                messagebox.showinfo("满了", "外部链接最多 6 条。", parent=top)
                return
            self.links.append({"type": type_var.get(), "url": url})
            self._fill_links()
            top.destroy()

        ttk.Button(top, text="添加", command=ok).grid(row=2, column=1, padx=8, pady=(0, 10), sticky="e")

    def _del_link(self) -> None:
        sel = self.link_tree.selection()
        if not sel:
            return
        idx = self.link_tree.index(sel[0])
        if 0 <= idx < len(self.links):
            self.links.pop(idx)
            self._fill_links()

    def _preview_cover(self) -> None:
        url = self.cover_var.get().strip()
        if url:
            self._show_cover(url)
        else:
            messagebox.showinfo("没有封面", "先抓取或填一个封面地址。", parent=self)

    def _show_cover(self, url: str) -> None:
        if not url:
            self.cover_thumb.configure(image="", text="没有封面", width=34, height=8)
            return
        if not HAS_PIL:
            self.cover_thumb.configure(image="", text="未安装 Pillow，无法预览", width=34, height=8)
            return
        if url in self._img_cache:
            self.cover_thumb.configure(image=self._img_cache[url], text="", width=300, height=140)
            self._photo = self._img_cache[url]
            return
        self.cover_thumb.configure(image="", text="加载中…", width=34, height=8)
        threading.Thread(target=self._fetch_image, args=(url, "cover"), daemon=True).start()

    def _fetch_image(self, url: str, tag: str) -> None:
        if requests is None:
            return
        COVER_DIR.mkdir(parents=True, exist_ok=True)
        path = COVER_DIR / (str(abs(hash(url))) + ".img")
        try:
            if not path.exists():
                target = url if url.startswith("http") else "https://www.dracalon.com" + url
                r = requests.get(target, timeout=10, headers={"User-Agent": IMG_UA})
                r.raise_for_status()
                path.write_bytes(r.content)
            self.queue.put(("img_ok", tag, url, str(path)))
        except Exception:
            self.queue.put(("img_fail", tag, url))

    # ------------------------------------------------------------------
    # 事件
    # ------------------------------------------------------------------
    def _handle(self, kind: str, msg: tuple) -> None:
        if kind == "game":
            self._set_busy(False)
            game, limit = msg[1] if isinstance(msg[1], tuple) else (msg[1], self._limit())
            self._apply_game(game, limit=limit)
        elif kind == "game_fail":
            self._set_busy(False)
            self._log(f"[抓取失败] {msg[1]}\n")
            messagebox.showerror("抓取失败", msg[1], parent=self)
        elif kind == "img_ok" and msg[1] == "cover":
            try:
                img = Image.open(msg[3])
                img.thumbnail((300, 140))
                photo = ImageTk.PhotoImage(img)
                self._img_cache[msg[2]] = photo
                self.cover_thumb.configure(image=photo, text="", width=300, height=140)
                self._photo = photo
            except Exception:
                pass
        elif kind == "img_fail" and msg[1] == "cover":
            self.cover_thumb.configure(image="", text="封面加载失败", width=34, height=8)
        elif kind == "submit":
            self._set_busy(False)
            res = msg[1]
            self._log(json.dumps(res, ensure_ascii=False, indent=2) + "\n")
            if res.get("ok"):
                messagebox.showinfo("已提交", f"进入审核（id={res.get('request_id') or '-'}）。", parent=self)
            else:
                messagebox.showwarning("未提交", res.get("msg") or "未知原因", parent=self)
        elif kind == "taxonomy":
            self._set_busy(False)
            if msg[1]:
                self.taxonomy = msg[1]
                self._refresh_taxonomy_labels()
                self._log("游戏分类法已加载。\n")
                pending = self._pending_selector
                self._pending_selector = None
                if pending:
                    self._open_selector(pending)
            else:
                self._pending_selector = None
                messagebox.showwarning("分类法", "拉取失败，详见日志。", parent=self)
        elif kind == "dup_progress":
            p, tp, n = msg[1]
            if p == 0:
                self.dup_var.set(f"查重：使用缓存（{n} 条）")
            elif tp:
                self.dup_var.set(f"查重：读取游戏库 {p}/{tp} 页（{n} 条）")
            else:
                self.dup_var.set(f"查重：读取游戏库第 {p} 页（{n} 条）")
        elif kind == "game_dup":
            self._apply_game_dup(msg[1])

    # ------------------------------------------------------------------
    # 组装 / 校验 / 提交
    # ------------------------------------------------------------------
    @staticmethod
    def _split_names(text: str) -> list[str]:
        return [x.strip() for x in re.split(r"[、,，;；]", text or "") if x.strip()]

    def _current_payload(self) -> dict | None:
        if dg is None:
            messagebox.showerror("缺少模块", "dracalon_game.py 导入失败。", parent=self)
            return None
        game = {
            "app_id": (self.game or {}).get("app_id", ""),
            "name": self.name_var.get().strip(),
            "cover": self.cover_var.get().strip(),
            "intro": self.intro.get("1.0", "end-1c"),
            "screenshots": [dict(s) for s in self.shots],
            "developers": self._split_names(self.dev_var.get()),
            "publishers": self._split_names(self.pub_var.get()),
            "release_date_text": self.release_var.get().strip(),
            "platforms": [k for k, v in self.plat_vars.items() if v.get()],
            "store_url": self.store_url,
        }
        try:
            return dg.build_payload(
                game, dg._cfg(),
                kind=self.kind_var.get(),
                host_game_name=self.host_var.get().strip(),
                authorization_type=int(self.auth_var.get()),
                links=list(self.links),
                max_screenshots=8,
                genre_ids=list(self.genre_ids),
                tag_ids=list(self.tag_ids),
            )
        except Exception as exc:
            messagebox.showerror("组装失败", f"{exc}\n{traceback.format_exc(limit=2)}", parent=self)
            return None

    def _preview(self) -> None:
        payload = self._current_payload()
        if payload is None:
            return
        errors = dg.validate(payload)
        if errors:
            messagebox.showerror("校验未通过", "\n".join("· " + e for e in errors), parent=self)
            return
        self._show_payload(payload)

    def _show_payload(self, payload: dict) -> None:
        top = tk.Toplevel(self)
        top.title("提交预览")
        top.geometry("860x700")
        top.transient(self.winfo_toplevel())
        text = tk.Text(top, wrap="none", font=MONO)
        text.pack(fill="both", expand=True, padx=10, pady=(10, 6))
        text.insert("1.0", json.dumps(payload, ensure_ascii=False, indent=2))
        text.configure(state="disabled")

        bar = ttk.Frame(top, padding=(10, 0, 10, 10))
        bar.pack(fill="x")

        def copy_all():
            self.clipboard_clear()
            self.clipboard_append(text.get("1.0", "end"))
            messagebox.showinfo("已复制", "JSON 已复制到剪贴板。", parent=top)

        ttk.Button(bar, text="复制", command=copy_all).pack(side="right")
        ttk.Button(bar, text="关闭", command=top.destroy).pack(side="right", padx=(0, 8))

    def _submit(self) -> None:
        payload = self._current_payload()
        if payload is None:
            return
        errors = dg.validate(payload)
        if errors:
            messagebox.showerror("校验未通过", "\n".join("· " + e for e in errors), parent=self)
            return
        shot_n = len(payload.get("screenshots") or [])
        kind_cn = dg.KIND_LABELS.get(payload.get("kind"), payload.get("kind"))
        host_line = f"所属游戏：{payload.get('host_game_name')}\n" if payload.get("host_game_name") else ""
        dup_warn = ""
        if (self.dup_result or {}).get("level") == "duplicate":
            dup_warn = "\n⚠ 站内查重提示：站内可能已收录/同名，提交后大概率会被拒。\n"
        today = 0
        try:
            today = dg.today_submitted_games(dg._cfg())
        except Exception:
            pass
        quota_line = f"本地记录：今日已提交 {today} 条（服务端上限 30 条/日）\n" if today else ""
        if not messagebox.askyesno(
            "确认提交",
            f"提交[{kind_cn}]「{payload.get('game_name')}」\n"
            f"{host_line}"
            f"平台：{', '.join(payload.get('platforms') or []) or '（无）'}；截图 {shot_n} 张\n"
            f"授权类型：{payload.get('authorization_type')}\n"
            f"{quota_line}"
            f"{dup_warn}\n"
            "提交后进入审核，不能撤回。继续吗？",
            parent=self,
        ):
            return
        self._log(f"\n=== 提交 {payload.get('game_name')} ===\n")
        self._set_busy(True)

        def worker():
            try:
                res = dg.submit_payload(payload)
                self.queue.put(("submit", res))
            except Exception as exc:
                self.queue.put(("submit", {"ok": False, "msg": str(exc)}))
                self.queue.put(("log", f"[提交异常] {exc}\n"))

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------
    # 表单状态 / 草稿
    # ------------------------------------------------------------------
    def _on_kind_change(self) -> None:
        is_mod = self.kind_var.get() == "mod"
        try:
            self.host_entry.configure(state="normal" if is_mod else "disabled")
            self.host_hint.configure(text="必填：MOD 所属的游戏名（1–120 字）" if is_mod
                                     else "仅「游戏 MOD」需要填写（MOD 所属的游戏名）")
        except Exception:
            pass

    def _reset_form(self, initial: bool = False) -> None:
        self.game = None
        self.store_url = ""
        self.all_shots = []
        self.shots = []
        self.links = []
        self.genre_ids = []
        self.tag_ids = []
        self.dup_result = None
        self._dup_url = ""
        for var in (self.name_var, self.dev_var, self.pub_var, self.release_var,
                    self.cover_var, self.host_var, self.url_var):
            try:
                var.set("")
            except Exception:
                pass
        self.kind_var.set("digital")
        self.auth_var.set(3)
        for key, var in self.plat_vars.items():
            var.set(key == "windows")
        self._on_kind_change()
        self._set_intro("")
        self.cover_thumb.configure(image="", text="", width=34, height=8)
        self._fill_shots()
        self._fill_links()
        self._refresh_taxonomy_labels()
        self.dup_var.set("查重：尚未检查")
        self.dup_label.configure(foreground="#666")
        self.btn_open_site.grid_remove()
        if not initial:
            self._log("表单已清空。\n")

    def _apply_game(self, game: dict, limit: int | None = None) -> None:
        self.game = game
        self.store_url = game.get("store_url") or ""
        source_url = game.get("workshop_url") or self.store_url
        self.url_var.set(source_url)
        self.name_var.set(game.get("name") or "")
        self.dev_var.set("、".join(game.get("developers") or []))
        self.pub_var.set("、".join(game.get("publishers") or []))
        self.release_var.set(game.get("release_date_text") or "")
        self.cover_var.set(game.get("cover") or "")
        kind = str(game.get("kind") or ("mod" if game.get("source_type") == "workshop" else "digital"))
        if kind not in ("digital", "tabletop", "mod"):
            kind = "digital"
        self.kind_var.set(kind)
        self.host_var.set(game.get("host_game_name") or "")
        self._on_kind_change()
        for key, var in self.plat_vars.items():
            var.set(key in (game.get("platforms") or []))
        shots = game.get("screenshots") or []
        self.all_shots = []
        for s in shots:
            if isinstance(s, dict):
                url, caption = str(s.get("url") or ""), str(s.get("caption") or "")
            else:
                url, caption = str(s or ""), ""
            if url:
                self.all_shots.append({"url": url, "caption": caption})
        n = self._limit() if limit is None else max(0, min(8, int(limit)))
        self.shots = [dict(s) for s in self.all_shots[:n]]
        self.genre_ids = []
        self.tag_ids = []
        if dg is not None:
            self.links = dg.links_from_game(game)
        else:
            self.links = [{"type": "steam", "url": self.store_url}] if self.store_url else []
        self._fill_shots()
        self._fill_links()
        self._set_intro(game.get("intro") or "")
        self._refresh_taxonomy_labels()
        self._show_cover(self.cover_var.get())
        self.dup_var.set("查重：尚未检查")
        self.btn_open_site.grid_remove()
        self._log(f"抓取成功：{game.get('name')}，简介 {len(game.get('intro') or '')} 字，"
                  f"截图 {len(self.shots)}/{len(self.all_shots)} 张，"
                  f"外部链接 {max(0, len(self.links) - 1)} 条\n")
        self.after(200, self._check_duplicate, True)

    def _save(self) -> None:
        payload = self._current_payload()
        if payload is None:
            return
        appid = ((self.game or {}).get("app_id") or (self.game or {}).get("workshop_id")
                 or re.sub(r"\W+", "-", payload.get("game_name") or "game")[:40] or "game")
        out = ROOT / "out" / f"game_payload_{appid}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        self._log(f"草稿已保存：{out}\n")
        messagebox.showinfo("已保存", str(out), parent=self)

    def _load(self) -> None:
        path = filedialog.askopenfilename(
            title="选择游戏 payload / steam 数据 JSON",
            initialdir=str(ROOT / "out"),
            filetypes=[("JSON", "*.json"), ("所有文件", "*.*")],
        )
        if not path:
            return
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
        except Exception as exc:
            messagebox.showerror("读取失败", str(exc), parent=self)
            return
        if "game_name" in data:
            self._apply_payload(data)
        elif "app_id" in data or "name" in data:
            self._apply_game(data)
        else:
            messagebox.showerror("认不出", "既不是 payload 也不是 steam_game.py 的输出。", parent=self)

    def _apply_payload(self, payload: dict) -> None:
        self.name_var.set(payload.get("game_name") or "")
        self.cover_var.set(payload.get("cover") or "")
        self.release_var.set(payload.get("release_date_text") or "")
        self.dev_var.set(payload.get("developer") or "")
        self.pub_var.set(payload.get("publisher") or "")
        self._set_intro(payload.get("intro") or "")
        kind = str(payload.get("kind") or "digital")
        self.kind_var.set(kind if kind in ("digital", "tabletop", "mod") else "digital")
        self.host_var.set(payload.get("host_game_name") or "")
        self._on_kind_change()
        self.shots = []
        for s in payload.get("screenshots") or []:
            if isinstance(s, dict) and s.get("url"):
                self.shots.append({"url": s.get("url"), "caption": s.get("caption") or ""})
            elif isinstance(s, str) and s:
                self.shots.append({"url": s, "caption": ""})
        self.all_shots = [dict(s) for s in self.shots]
        self._fill_shots()
        self.links = [dict(l) for l in (payload.get("external_links") or []) if isinstance(l, dict)]
        self._fill_links()
        workshop_url = ""
        host_store = ""
        for link in self.links:
            ltype = link.get("type")
            if ltype == "steam_workshop" and not workshop_url:
                workshop_url = link.get("url") or ""
            elif ltype == "steam" and not host_store:
                host_store = link.get("url") or ""
        self.store_url = host_store
        if workshop_url:
            m = re.search(r"[?&]id=(\d+)", workshop_url)
            self.game = {
                "workshop_id": m.group(1) if m else "",
                "workshop_url": workshop_url,
                "app_id": "",
                "host_store_url": host_store,
                "name_aliases": sg.name_variants(self.name_var.get()) if sg else [],
            }
        else:
            m = re.search(r"/app/(\d+)", self.store_url)
            self.game = {"app_id": m.group(1)} if m else None
        self.url_var.set(workshop_url or host_store)
        try:
            self.auth_var.set(int(payload.get("authorization_type") or 3))
        except Exception:
            self.auth_var.set(3)
        plats = set(payload.get("platforms") or [])
        for key, var in self.plat_vars.items():
            var.set(key in plats)
        self.genre_ids = [str(x) for x in (payload.get("genre_ids") or [])]
        self.tag_ids = [str(x) for x in (payload.get("tag_ids") or [])]
        self._refresh_taxonomy_labels()
        self._show_cover(self.cover_var.get())
        self._log(f"已载入草稿：{payload.get('game_name')}\n")
        self.after(200, self._check_duplicate, True)

    def _open_dir(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(path))
        except Exception:
            webbrowser.open(path.as_uri())


# ==========================================================================
# 主窗口
# ==========================================================================
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("翼爪龙联工具箱")
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{min(1520, sw - 60)}x{min(950, sh - 90)}")
        self.minsize(min(1220, sw - 100), min(780, sh - 130))
        self._init_style()
        self._apply_icon()

        nav = ttk.Frame(self, padding=(10, 8))
        nav.pack(fill="x")
        ttk.Label(nav, text="翼爪龙联", font=FONT_BOLD).pack(side="left", padx=(2, 14))
        for key, text in (("home", "首页"), ("novel", "小说"), ("game", "游戏"), ("settings", "设置")):
            ttk.Button(nav, text=text, command=lambda k=key: self.show(k)).pack(side="left", padx=(0, 4))
        self.nav_status = tk.StringVar(value="")
        ttk.Label(nav, textvariable=self.nav_status, foreground="#888").pack(side="right")

        self.container = ttk.Frame(self)
        self.container.pack(fill="both", expand=True)
        self.container.rowconfigure(0, weight=1)
        self.container.columnconfigure(0, weight=1)

        self.pages: dict[str, ttk.Frame] = {}
        for key, cls in (("home", HomePage), ("novel", NovelPage),
                         ("game", GamePage), ("settings", SettingsPage)):
            page = cls(self.container, self)
            page.grid(row=0, column=0, sticky="nsew")
            self.pages[key] = page

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.show("home")

    def _apply_icon(self) -> None:
        try:
            ico = _asset_path("app.ico")
            if ico.exists():
                self.iconbitmap(str(ico))
        except Exception:
            pass

    def _init_style(self) -> None:
        try:
            from ctypes import windll
            windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(".", font=FONT)
        style.configure("Treeview", font=FONT, rowheight=26)
        style.configure("Treeview.Heading", font=FONT_BOLD)
        style.configure("TButton", padding=(10, 5))
        style.configure("Accent.TButton", padding=(12, 6))
        self.configure(background="#f4f5f7")

    def show(self, key: str) -> None:
        page = self.pages.get(key)
        if page is None:
            return
        page.tkraise()
        hook = getattr(page, "on_show", None)
        if callable(hook):
            try:
                hook()
            except Exception:
                pass
        self.nav_status.set({"home": "主页", "novel": "小说库", "game": "游戏库",
                             "settings": "设置"}.get(key, ""))

    def _on_close(self) -> None:
        for page in self.pages.values():
            proc = getattr(page, "proc", None)
            if proc is not None:
                try:
                    proc.terminate()
                except Exception:
                    pass
        self.destroy()


def main() -> int:
    argv = sys.argv[1:]
    if MISSING_DEPS:
        msg = (
            "当前 Python 缺少依赖：" + "、".join(MISSING_DEPS) + "\n\n"
            "程序目录及上级目录里没有可用的 .venv。\n"
            "请先运行程序目录里的「安装依赖.bat」；\n"
            "或在命令行执行：\n"
            "  python -m venv .venv\n"
            "  .venv\\Scripts\\python.exe -m pip install -r requirements.txt"
        )
        if any(a.startswith("--") for a in argv):
            print(msg)
            return 2
        try:
            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("缺少依赖", msg)
            root.destroy()
        except Exception:
            pass
        return 2
    if argv and argv[0] == "--check-playwright":
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel="chrome", headless=True)
                page = browser.new_page()
                page.goto("about:blank", wait_until="domcontentloaded")
                print("playwright OK")
                browser.close()
            return 0
        except Exception as exc:
            print(f"playwright FAILED: {exc}")
            return 1

    if argv and argv[0] == "--run":
        if len(argv) < 2:
            raise SystemExit("用法：--run <module> [args...]")
        import importlib

        module = importlib.import_module(argv[1])
        raise SystemExit(module.main(argv[2:]))

    app = App()
    if "--selftest" in argv:
        app.after(800, app.destroy)
    app.mainloop()
    return 0


def _write_crash(text: str) -> None:
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write("\n[fatal]\n" + text + "\n")
    except Exception:
        pass


if __name__ == "__main__":
    try:
        code = main()
    except SystemExit:
        raise
    except BaseException:
        import traceback

        crash = traceback.format_exc()
        _write_crash(crash)
        # 子命令（--run / --check）不要弹窗，避免挡住批处理
        if not any(a.startswith("--") for a in sys.argv[1:]):
            try:
                root = tk.Tk()
                root.withdraw()
                messagebox.showerror("启动失败", "详见 state/gui.log\n\n" + crash[-1200:])
                root.destroy()
            except Exception:
                pass
        code = 1
    raise SystemExit(code)