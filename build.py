#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
打包脚本（源码分发版）：把程序复制到 dist/翼爪龙联工具箱/。

不带 Python 运行时——目标机器需要自己装 Python 3.9+；
依赖用随包的「安装依赖.bat」装进本地 .venv，装完双击「启动.bat」即可。

    python build.py
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
NAME = "翼爪龙联工具箱"
DIST = ROOT / "dist" / NAME

SOURCES = [
    "dracalon_gui.pyw",
    "dracalon_upload.py",
    "dracalon_game.py",
    "dracalon_lookup.py",
    "dracalon_net.py",
    "qidian_shelf.py",
    "steam_game.py",
    "secure_store.py",
    "requirements.txt",
    "README.md",
]

SETUP_BAT = r"""@echo off
chcp 65001 >nul
cd /d "%~dp0"

set "PYEXE=python"
where python >nul 2>&1
if errorlevel 1 (
    where py >nul 2>&1
    if errorlevel 1 (
        echo.
        echo 未找到 Python。请先安装 Python 3.9 或更高版本：
        echo https://www.python.org/downloads/
        echo 安装时记得勾选 "Add Python to PATH"。
        echo.
        pause
        exit /b 1
    )
    set "PYEXE=py -3"
)

%PYEXE% -c "import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)"
if errorlevel 1 (
    echo 需要 Python 3.9 或更高版本。
    pause
    exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
    echo 正在创建本地环境 .venv ...
    %PYEXE% -m venv .venv
    if errorlevel 1 (
        echo 创建虚拟环境失败。
        pause
        exit /b 1
    )
)

echo 正在安装依赖（首次需要联网）...
".venv\Scripts\python.exe" -m pip install --upgrade pip
if exist "wheels" (
    echo 检测到本地 wheels 目录，优先离线安装。
    ".venv\Scripts\python.exe" -m pip install --no-index --find-links wheels -r requirements.txt
) else (
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
)
if errorlevel 1 (
    echo.
    echo 依赖安装失败，请检查网络后重试。
    pause
    exit /b 1
)

".venv\Scripts\python.exe" -c "import requests, bs4, playwright; print('依赖就绪')"
echo.
echo 安装完成。以后双击「启动.bat」即可。
pause
"""

START_BAT = r"""@echo off
cd /d "%~dp0"

if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" "dracalon_gui.pyw"
    exit /b
)

where pythonw >nul 2>&1
if errorlevel 1 (
    where pyw >nul 2>&1
    if errorlevel 1 (
        echo 未找到 Python。请先运行「安装依赖.bat」，或安装 Python 3.9+。
        pause
        exit /b 1
    )
    start "" pyw "dracalon_gui.pyw"
    exit /b
)

start "" pythonw "dracalon_gui.pyw"
"""

SHORTCUT_BAT = r"""@echo off
chcp 65001 >nul
cd /d "%~dp0"
powershell -NoProfile -Command ^
  "$ws = New-Object -ComObject WScript.Shell;" ^
  "$lnk = $ws.CreateShortcut([Environment]::GetFolderPath('Desktop') + '\翼爪龙联工具箱.lnk');" ^
  "$lnk.TargetPath = '%~dp0启动.bat';" ^
  "$lnk.WorkingDirectory = '%~dp0';" ^
  "$lnk.IconLocation = '%~dp0assets\app.ico';" ^
  "$lnk.Save();" ^
  "Write-Host '桌面快捷方式已创建。'"
pause
"""


def write(path: Path, text: str) -> None:
    path.write_text(text.replace("\n", "\r\n"), encoding="utf-8")


def main() -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

    if DIST.exists():
        shutil.rmtree(DIST)
    DIST.mkdir(parents=True)

    for name in SOURCES:
        src = ROOT / name
        if src.exists():
            shutil.copy2(src, DIST / name)

    assets = DIST / "assets"
    assets.mkdir(exist_ok=True)
    for name in ("app.ico",):
        src = ROOT / "assets" / name
        if src.exists():
            shutil.copy2(src, assets / name)

    write(DIST / "安装依赖.bat", SETUP_BAT)
    write(DIST / "启动.bat", START_BAT)
    write(DIST / "创建快捷方式.bat", SHORTCUT_BAT)

    size = sum(p.stat().st_size for p in DIST.rglob("*") if p.is_file())
    print(f"完成：{DIST}")
    print(f"文件数：{sum(1 for p in DIST.rglob('*') if p.is_file())}，大小：{size / 1024:.0f} KB")
    print("对方机器：先装 Python 3.9+ → 双击「安装依赖.bat」→ 双击「启动.bat」。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())