"""stealth 集成桥: 优先使用 curl_cffi / tls_client.exe, 失败自动回退 requests。

设计目标是不改变现有调用方的行为:
- 所有函数在 stealth 不可用、模式为 off、或请求异常时返回 None/False,
  调用方继续走原来的 requests 逻辑。
- 环境变量 ``CRAWLER_STEALTH=off`` 可强制关闭 (单元测试用)。
"""

from __future__ import annotations

import os
import sys
import threading
from pathlib import Path
from typing import Mapping

from . import core

__all__ = [
    "MODES",
    "backend_name",
    "available",
    "browser_class",
    "download",
    "format_cookies",
    "get",
    "normalize_mode",
    "session",
]

MODES = ("auto", "curl_cffi", "exe", "off")

_lock = threading.Lock()
_module = None
_loaded = False


def normalize_mode(mode: str | None) -> str:
    """把用户输入规范成受支持的模式; 环境变量可强制覆盖 auto。"""
    env = (os.environ.get("CRAWLER_STEALTH") or "").strip().lower()
    if env in ("off", "0", "false", "no"):
        return "off"
    value = (mode or "auto").strip().lower()
    if value not in MODES:
        value = "auto"
    if value == "auto" and env in ("curl_cffi", "exe"):
        return env
    return value


def _stealth_dir() -> Path | None:
    """按项目根目录 / 打包目录 / 本文件上级查找 stealth 目录。"""
    bases = [core.APP_DIR, core.BUNDLE_DIR, Path(__file__).resolve().parent.parent]
    for base in bases:
        folder = Path(base) / "stealth"
        if (folder / "tls_fetch.py").is_file():
            return folder
    return None


def _load_module():
    """懒加载 stealth.tls_fetch; 找不到或导入失败返回 None。"""
    global _module, _loaded
    if _loaded:
        return _module
    with _lock:
        if _loaded:
            return _module
        folder = _stealth_dir()
        if folder is not None:
            root = str(folder.parent)
            if root not in sys.path:
                sys.path.insert(0, root)
            try:
                from stealth import tls_fetch  # type: ignore[import-not-found]

                _module = tls_fetch
            except Exception:  # noqa: BLE001
                _module = None
        _loaded = True
    return _module


def available(mode: str | None = "auto") -> bool:
    """指定模式下是否可用。"""
    mode = normalize_mode(mode)
    if mode == "off":
        return False
    module = _load_module()
    if module is None:
        return False
    try:
        return bool(module.available(mode))
    except Exception:  # noqa: BLE001
        return False


def backend_name(mode: str | None = "auto") -> str:
    """返回实际会使用的后端名, 仅用于日志。"""
    mode = normalize_mode(mode)
    if mode == "off":
        return "off"
    if mode == "exe":
        return "exe"
    module = _load_module()
    if module is not None:
        try:
            if module.curl_cffi_available():
                return "curl_cffi"
        except Exception:  # noqa: BLE001
            pass
    return "exe"


def format_cookies(cookies: Mapping[str, str] | None) -> str | None:
    """把 {name: value} 拼成 Cookie 请求头。"""
    if not cookies:
        return None
    try:
        return "; ".join(f"{name}={value}" for name, value in cookies.items() if name)
    except AttributeError:
        return None


def browser_class():
    """加载 stealth.browser.Browser; 不可用时返回 None。"""
    folder = _stealth_dir()
    if folder is None:
        return None
    root = str(folder.parent)
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        from stealth.browser import Browser  # type: ignore[import-not-found]

        return Browser
    except Exception:  # noqa: BLE001
        return None


def get(
    url: str,
    *,
    headers: Mapping[str, str] | None = None,
    cookies: Mapping[str, str] | None = None,
    cookie: str | None = None,
    timeout: float = 30.0,
    backend: str | None = "auto",
    proxy: str | None = None,
):
    """用 stealth 后端 GET; 失败返回 None, 由调用方回退 requests。"""
    mode = normalize_mode(backend)
    if mode == "off":
        return None
    module = _load_module()
    if module is None:
        return None
    cookie_header = cookie or format_cookies(cookies)
    try:
        return module.fetch(
            url,
            headers=dict(headers or {}),
            cookie=cookie_header,
            timeout=timeout,
            backend=mode,
            proxy=proxy,
        )
    except Exception as exc:  # noqa: BLE001
        core.log(f"[stealth] 请求失败, 回退 requests: {exc}")
        return None


def session(
    *,
    backend: str | None = "auto",
    headers: Mapping[str, str] | None = None,
    timeout: float = 30.0,
    impersonate: str | None = None,
    proxy: str | None = None,
):
    """返回一个会保持 Cookie 的 stealth 会话; 不可用时返回 None。

    抖音分享页的 ``ttwid`` 是短链跳转时通过 Set-Cookie 下发的, 必须在
    同一会话里带上去请求分享页, SSR 才会渲染 ``videoInfoRes.item_list``。
    ``tls_fetch.Session`` 在 curl_cffi 后端复用连接与 Cookie 池。
    """
    mode = normalize_mode(backend)
    if mode == "off":
        return None
    module = _load_module()
    if module is None:
        return None
    factory = getattr(module, "Session", None)
    if factory is None:
        return None
    try:
        return factory(
            backend=mode,
            headers=dict(headers or {}),
            timeout=timeout,
            impersonate=impersonate,
            proxy=proxy,
        )
    except Exception as exc:  # noqa: BLE001
        core.log(f"[stealth] 会话初始化失败: {exc}")
        return None


def download(
    url: str,
    path: str | Path,
    *,
    headers: Mapping[str, str] | None = None,
    cookies: Mapping[str, str] | None = None,
    cookie: str | None = None,
    referer: str | None = None,
    ua: str | None = None,
    timeout: float = 60.0,
    backend: str | None = "auto",
    proxy: str | None = None,
):
    """用 stealth 后端把正文流式写入 path; 失败返回 None。"""
    mode = normalize_mode(backend)
    if mode == "off":
        return None
    module = _load_module()
    if module is None:
        return None
    cookie_header = cookie or format_cookies(cookies)
    try:
        return module.download(
            url,
            path,
            headers=dict(headers or {}),
            cookie=cookie_header,
            referer=referer,
            ua=ua,
            timeout=timeout,
            backend=mode,
            proxy=proxy,
        )
    except Exception as exc:  # noqa: BLE001
        core.log(f"[stealth] 下载失败, 回退 requests: {exc}")
        return None
