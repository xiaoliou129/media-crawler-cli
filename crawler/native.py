"""可选的原生加速模块 (native/fastmedia.exe).

所有函数在 exe 不存在、调用失败、超时或遇到无法保证语义一致的输入时返回
``None``, 调用方必须回退到纯 Python 实现。这样打包漏带 exe 或 exe 崩溃都不会
影响功能, 只是变慢。

协议: ``fastmedia.exe <command>``, stdin 两行 base64 (meta, payload),
stdout 每行一个 base64 结果。meta / payload 内部用 ``\\n`` 分隔。
"""
from __future__ import annotations

import base64
import os
import subprocess
from pathlib import Path

from . import core

__all__ = [
    "exe_path",
    "available",
    "MIN_HTML_CHARS",
    "extract_images",
    "extract_videos",
    "safe_names",
    "names_from_urls",
]

_EXE_NAME = "fastmedia.exe"
_TIMEOUT = 30.0

# 进程启动约 30 ms, 小于这个规模的输入直接用 Python 更快。
# 实测 16 KB HTML 时两者接近, 再大原生稳定胜出。
MIN_HTML_CHARS = 16 * 1024
_MIN_NAME_BATCH = 5000

# crawler/images.py 的 _IMG_RE 固定按这个顺序构建, 与 exts 过滤条件无关
_IMAGE_SCAN_EXTS = ("jpg", "jpeg", "png", "gif", "webp", "bmp", "svg")

_MISSING = object()
_exe_cache: object = _MISSING


def _candidates() -> list[Path]:
    roots = (
        core.BUNDLE_DIR,
        core.APP_DIR,
        Path(__file__).resolve().parent.parent,
        Path(__file__).resolve().parent,
    )
    return [root / "native" / _EXE_NAME for root in roots]


def exe_path() -> Path | None:
    """定位 fastmedia.exe; 结果会缓存 (包括找不到的情况)。"""
    global _exe_cache
    if _exe_cache is not _MISSING:
        return _exe_cache  # type: ignore[return-value]
    found: Path | None = None
    seen: set[Path] = set()
    for path in _candidates():
        try:
            key = path.resolve()
        except OSError:
            key = path
        if key in seen:
            continue
        seen.add(key)
        if path.is_file():
            found = path
            break
    _exe_cache = found
    return found


def available() -> bool:
    return exe_path() is not None


def _request(command: str, meta: str, payload: str) -> list[str] | None:
    exe = exe_path()
    if exe is None:
        return None
    try:
        encoded = (
            base64.b64encode(meta.encode("utf-8"))
            + b"\n"
            + base64.b64encode(payload.encode("utf-8"))
            + b"\n"
        )
    except UnicodeEncodeError:
        return None
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            [str(exe), command],
            input=encoded,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=_TIMEOUT,
            creationflags=creationflags,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    results: list[str] = []
    try:
        for line in proc.stdout.split(b"\n"):
            if not line:
                continue
            results.append(base64.b64decode(line, validate=True).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return results


def extract_images(
    html: str, base_url: str, exts, allow_file: bool = False
) -> list[str] | None:
    """等价于 crawler.images.extract_image_urls; 无法保证一致时返回 None。"""
    if not isinstance(html, str) or not isinstance(base_url, str):
        return None
    if "\n" in base_url or "\r" in base_url:
        return None
    keep = [str(ext) for ext in exts]
    if not keep:
        return None
    # 扩展名过滤在 Python 侧用 str.lower(); 非 ASCII 的大小写规则不同, 直接回退
    if any(
        not ext.isascii() or "\n" in ext or "\r" in ext or "," in ext for ext in keep
    ):
        return None
    meta = "\n".join(
        [base_url, "1" if allow_file else "0", ",".join(_IMAGE_SCAN_EXTS), ",".join(keep)]
    )
    return _request("img", meta, html)


def extract_videos(html: str, base_url: str) -> list[str] | None:
    """等价于 crawler.web.extract_video_urls; 无法保证一致时返回 None。"""
    if not isinstance(html, str) or not isinstance(base_url, str):
        return None
    if "\n" in base_url or "\r" in base_url:
        return None
    meta = "\n".join([base_url, ",".join(core._VIDEO_EXT)])
    return _request("vid", meta, html)


def safe_names(names, fallback: str = "download") -> list[str] | None:
    """等价于 [core.safe_name(n, fallback) for n in names]; 含非 UTF-8 输入时回退。"""
    values = list(names)
    if len(values) < _MIN_NAME_BATCH:
        return None
    if "\n" in fallback or "\r" in fallback:
        return None
    for item in values:
        if not isinstance(item, str) or "\n" in item or "\r" in item:
            return None
    return _request("names", fallback, "\n".join(values))


def names_from_urls(urls, default: str = "download") -> list[str] | None:
    """等价于 [core.name_from_url(u, default) for u in urls]; 含非法 UTF-8 时回退。"""
    values = list(urls)
    if len(values) < _MIN_NAME_BATCH:
        return None
    if "\n" in default or "\r" in default:
        return None
    for item in values:
        if not isinstance(item, str) or not item or "\n" in item or "\r" in item:
            return None
    return _request("nurls", default, "\n".join(values))
