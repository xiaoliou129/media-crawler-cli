"""网页分析: 类型探测、页面媒体提取与浏览器探测。"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from . import core
from . import native
from . import stealth as stealth_bridge
from .headers import navigation_headers
from .core import (
    DownloadOptions,
    DownloadResult,
    _HTML_EXT,
    _KIND_LABELS,
    _MUSIC_SITES,
    _DRM_MUSIC_SITES,
    _STREAM_EXT,
    _VIDEO_EXT,
    _VIDEO_RE,
    _VIDEO_SITES,
    _url_ext,
    download,
    name_from_url,
    safe_name,
)
from .images import _IMG_EXT, extract_image_urls


def log(msg: str) -> None:
    """转发到 core.log, 便于统一打补丁。"""
    core.log(msg)

__all__ = [
    "_is_video_site",
    "_is_music_site",
    "_is_drm_music_site",
    "_is_douyin",
    "_browser_available",
    "_browser_running",
    "analyze_url",
    "extract_video_urls",
    "scrape_page_media",
    "first_url",
]


def _is_video_site(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == site or host.endswith("." + site) for site in _VIDEO_SITES)


def _is_music_site(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == site or host.endswith("." + site) for site in _MUSIC_SITES)


def _is_drm_music_site(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == site or host.endswith("." + site) for site in _DRM_MUSIC_SITES)


def _is_douyin(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == site or host.endswith("." + site) for site in ("douyin.com", "iesdouyin.com"))

def _browser_available(browser: str) -> bool:
    """检查本机是否安装了对应浏览器 (有配置目录)。"""
    if os.name != "nt":
        return True
    local = os.environ.get("LOCALAPPDATA", "")
    roaming = os.environ.get("APPDATA", "")
    roots = {
        "edge": os.path.join(local, r"Microsoft\Edge\User Data"),
        "chrome": os.path.join(local, r"Google\Chrome\User Data"),
        "brave": os.path.join(local, r"BraveSoftware\Brave-Browser\User Data"),
        "firefox": os.path.join(roaming, r"Mozilla\Firefox\Profiles"),
    }
    return os.path.isdir(roots.get(browser, ""))


def _browser_running(browser: str) -> bool:
    """粗略判断浏览器是否在运行 (运行中时 Cookie 数据库会被锁住)。"""
    exe = {"edge": "msedge", "chrome": "chrome", "firefox": "firefox", "brave": "brave"}.get(
        browser, browser
    )
    try:
        if os.name == "nt":
            out = subprocess.run(
                ["tasklist", "/FI", f"IMAGENAME eq {exe}.exe", "/NH"],
                capture_output=True, text=True, errors="ignore",
            ).stdout
        else:
            out = subprocess.run(["pgrep", "-f", exe], capture_output=True, text=True).stdout
        return exe.lower() in (out or "").lower()
    except Exception:  # noqa: BLE001
        return False


def analyze_url(url: str, session: requests.Session, timeout: float) -> dict:
    """探测网址类型, 返回 {kind, content_type, filename, size, final_url}。

    kind: image / video / stream / page / file
    判定顺序: Content-Type 优先, 其次看 URL 或 Content-Disposition 的扩展名。
    与 probe_download 的分工: 这里先 HEAD 再退 GET, 只判断类型, 不关心分块能力。
    """
    info = {
        "url": url,
        "final_url": url,
        "content_type": "",
        "filename": name_from_url(url),
        "size": 0,
        "kind": "unknown",
    }

    resp = None
    is_attachment = False
    try:
        resp = session.head(url, allow_redirects=True, timeout=timeout)
        # HEAD 被拒或没给类型时, 退回流式 GET 只读响应头
        if resp.status_code >= 400 or not resp.headers.get("Content-Type"):
            resp.close()
            resp = None
    except Exception:  # noqa: BLE001
        resp = None
    if resp is None:
        resp = session.get(url, stream=True, allow_redirects=True, timeout=timeout)

    try:
        ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        info["content_type"] = ctype
        info["final_url"] = resp.url
        try:
            info["size"] = int(resp.headers.get("Content-Length", 0) or 0)
        except (TypeError, ValueError):
            info["size"] = 0
        cd = resp.headers.get("Content-Disposition", "")
        is_attachment = cd.strip().lower().startswith("attachment")
        match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', cd, re.I)
        if match:
            info["filename"] = safe_name(match.group(1), info["filename"])
    finally:
        resp.close()

    exts = {_url_ext(info["final_url"]), os.path.splitext(info["filename"])[1].lstrip(".").lower()}
    exts.discard("")

    if ctype.startswith("image/") or exts & set(_IMG_EXT):
        kind = "image"
    elif "mpegurl" in ctype or "dash+xml" in ctype or exts & set(_STREAM_EXT):
        kind = "stream"
    elif ctype.startswith(("video/", "audio/")) or exts & set(_VIDEO_EXT):
        kind = "video"
    elif (ctype in ("text/html", "application/xhtml+xml") or exts & set(_HTML_EXT)) and not is_attachment:
        kind = "page"
    else:
        # 有 Content-Type 或扩展名但都不是媒体/网页 -> 普通文件; 都没有则按文件处理
        kind = "file"
    info["kind"] = kind
    return info


def extract_video_urls(html: str, base_url: str) -> list[str]:
    """从网页中提取视频/音频直链 (video/source/audio 标签 + 文本中的媒体链接)。"""
    if len(html) >= native.MIN_HTML_CHARS:
        got = native.extract_videos(html, base_url)
        if got is not None:
            return got
    return _extract_video_urls_py(html, base_url)


def _extract_video_urls_py(html: str, base_url: str) -> list[str]:
    """纯 Python 实现 (BeautifulSoup + 全页正则); 原生模块不可用时使用。"""
    found: list[str] = []

    def add(u: str) -> None:
        if not u:
            return
        u = u.strip()
        if u.startswith(("data:", "blob:", "javascript:")):
            return
        u = urljoin(base_url, u)
        if urlparse(u).scheme in ("http", "https"):
            found.append(u)

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(["video", "audio", "source"]):
        for attr in ("src", "data-src", "data-url"):
            add(tag.get(attr, ""))

    # 很多站点的 m3u8 藏在 JS 字符串里, 转义斜杠需要还原
    text = html.replace("\\/", "/")
    for match in _VIDEO_RE.findall(text):
        add(match)

    result, seen = [], set()
    for u in found:
        if u not in seen:
            seen.add(u)
            result.append(u)
    return result


def scrape_page_media(
    url: str,
    session: requests.Session,
    opts: DownloadOptions,
    args: argparse.Namespace,
) -> DownloadResult:
    """抓取网页, 下载其中的图片和视频/音频。"""
    log("[解析] 正在抓取网页内容 ...")
    nav_headers = navigation_headers(url=url, extra=opts.headers)
    resp = stealth_bridge.get(
        url,
        headers=nav_headers,
        cookie=opts.cookie,
        timeout=opts.timeout,
        backend=opts.stealth,
    )
    if resp is not None and resp.status < 400 and resp.body:
        page_html = resp.text
        page_url = resp.url or url
    else:
        r = session.get(url, headers=nav_headers, timeout=opts.timeout)
        r.raise_for_status()
        r.encoding = r.apparent_encoding or r.encoding
        page_html = r.text
        page_url = r.url

    exts = {e.strip().lower().lstrip(".") for e in args.ext.split(",") if e.strip()} or set(_IMG_EXT)
    images = [] if args.videos_only else extract_image_urls(page_html, page_url, exts)
    videos = [] if args.images_only else extract_video_urls(page_html, page_url)
    if args.limit > 0:
        images = images[: args.limit]
        videos = videos[: args.limit]

    log(f"       发现 {len(images)} 张图片, {len(videos)} 个视频/音频链接")
    results = []
    if images:
        results.append(
            download(
                "images",
                images,
                replace(opts, out_dir=opts.out_dir / "images"),
            )
        )
    if videos:
        results.append(
            download(
                "media",
                videos,
                replace(opts, out_dir=opts.out_dir / "videos"),
                method=args.method,
                audio_only=args.audio_only,
                audio_format=args.audio_format,
                aac_adtstoasc=any(u.lower().split("?")[0].endswith((".m3u8", ".mpd")) for u in videos),
            )
        )
    if not results:
        return DownloadResult(False, 0, 0)
    succeeded = sum(getattr(result, "succeeded", 0) or 0 for result in results)
    failed = sum(getattr(result, "failed", 0) or 0 for result in results)
    ok = any(bool(result) for result in results) and failed == 0
    return DownloadResult(ok, succeeded, failed)
    if not images and not videos:
        log("[提示] 页面中没有找到可下载的图片或视频。")
        prog = Path(sys.executable).name if getattr(sys, "frozen", False) else "python CrawlerTool.py"
        log(f"       若是需要登录/JS 渲染的站点, 可试试: {prog} video download {url} --method yt-dlp")


def first_url(text: str) -> str:
    """从分享口令/整段文字中取出第一个网址, 并去掉末尾中文标点。"""
    match = re.search(r"https?://[^\s\"'<>]+", text or "")
    if not match:
        return ""
    return match.group(0).rstrip("，。！？；：、）】》」』》.,;:!?)")


