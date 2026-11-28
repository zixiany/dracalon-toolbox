#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
本机凭据存储：用 Windows DPAPI 加密 AccessKey / Secret。

为什么不自己造一个 AES + 密钥文件？
  DPAPI 的密钥由 Windows 按「当前用户」托管，程序不落地任何主密钥；
  换个用户或换台机器，密文都解不开。对个人工具来说这比自管密钥更稳。

存储位置：state/credentials.dat（可用环境变量 DRACALON_CRED_FILE 覆盖，测试用）
文件内容：{"v":1,"method":"dpapi","blob":"<base64>"}
"""

from __future__ import annotations

import base64
import ctypes
import json
import os
import sys
from ctypes import wintypes
from pathlib import Path
from typing import Any, Optional

ENTROPY = b"dracalon-tool-credentials-v1"

_FILE_ENV = "DRACALON_CRED_FILE"
_DEFAULT_FILE = Path(__file__).resolve().parent / "state" / "credentials.dat"


class SecureStoreError(RuntimeError):
    pass


def available() -> bool:
    return os.name == "nt"


def store_path() -> Path:
    override = os.environ.get(_FILE_ENV)
    return Path(override) if override else _DEFAULT_FILE


# --------------------------------------------------------------------------
# DPAPI
# --------------------------------------------------------------------------
class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes):
    buf = ctypes.create_string_buffer(data, len(data))
    blob = _DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    return blob, buf


def _bind() -> Any:
    if not available():
        raise SecureStoreError("当前系统不支持 DPAPI（仅 Windows 可用）")
    crypt32 = ctypes.windll.crypt32
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), wintypes.LPCWSTR, ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DATA_BLOB),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DATA_BLOB), ctypes.c_void_p, ctypes.POINTER(_DATA_BLOB),
        ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_DATA_BLOB),
    ]
    return crypt32


def _dpapi(data: bytes, protect: bool) -> bytes:
    crypt32 = _bind()
    kernel32 = ctypes.windll.kernel32
    in_blob, in_buf = _blob(data)
    entropy_blob, entropy_buf = _blob(ENTROPY)
    out_blob = _DATA_BLOB()
    flags = 0x1  # CRYPTPROTECT_UI_FORBIDDEN
    if protect:
        ok = crypt32.CryptProtectData(
            ctypes.byref(in_blob), None, ctypes.byref(entropy_blob),
            None, None, flags, ctypes.byref(out_blob),
        )
    else:
        ok = crypt32.CryptUnprotectData(
            ctypes.byref(in_blob), None, ctypes.byref(entropy_blob),
            None, None, flags, ctypes.byref(out_blob),
        )
    if not ok:
        raise SecureStoreError("DPAPI 调用失败（可能不是当前用户加密的数据）")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        try:
            kernel32.LocalFree(ctypes.cast(out_blob.pbData, ctypes.c_void_p))
        except Exception:
            pass


# --------------------------------------------------------------------------
# 读写
# --------------------------------------------------------------------------
def save_credentials(access_key: str, access_key_secret: str, base_url: str = "") -> Path:
    """加密并写入。文件里不会出现明文。"""
    payload = {
        "access_key": (access_key or "").strip(),
        "access_key_secret": (access_key_secret or "").strip(),
        "base_url": (base_url or "").strip(),
    }
    if not payload["access_key"] or not payload["access_key_secret"]:
        raise SecureStoreError("AccessKey 和 Secret 都不能为空")

    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    sealed = _dpapi(raw, protect=True)
    doc = {"v": 1, "method": "dpapi", "blob": base64.b64encode(sealed).decode("ascii")}

    path = store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
    return path


def load_credentials() -> dict[str, str]:
    """解出凭据；文件不存在、损坏或不是当前用户加密的，返回空 dict。"""
    path = store_path()
    if not path.exists():
        return {}
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if doc.get("method") != "dpapi":
            return {}
        sealed = base64.b64decode(doc.get("blob") or "")
        if not sealed:
            return {}
        raw = _dpapi(sealed, protect=False)
        data = json.loads(raw.decode("utf-8"))
        return {
            "access_key": str(data.get("access_key") or ""),
            "access_key_secret": str(data.get("access_key_secret") or ""),
            "base_url": str(data.get("base_url") or ""),
        }
    except Exception:
        return {}


def has_credentials() -> bool:
    creds = load_credentials()
    return bool(creds.get("access_key") and creds.get("access_key_secret"))


def clear_credentials() -> bool:
    path = store_path()
    if path.exists():
        try:
            path.unlink()
            return True
        except Exception as exc:
            raise SecureStoreError(f"删除失败：{exc}") from exc
    return False


def describe_status() -> str:
    if not available():
        return "当前系统不支持 DPAPI"
    if has_credentials():
        return "已加密保存"
    return "未设置"


def main(argv: Optional[list[str]] = None) -> int:
    """命令行自检：只显示状态，不打印任何凭据。"""
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    print(f"存储位置：{store_path()}")
    print(f"状态：{describe_status()}")
    if not available():
        print("提示：DPAPI 仅 Windows 可用。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())