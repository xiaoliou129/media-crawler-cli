"""抖音: 分享页解析、图文/视频下载、主页枚举与无头浏览器滚动加载。"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from . import core
from . import stealth as stealth_bridge
from .core import DownloadOptions, safe_name
from .cookies import _parse_cookie_string, load_cookie_dict
from .headers import mobile_headers
from .images import download_image_list, normalize_image_format
from .media import video_download_urls


def log(msg: str) -> None:
    """转发到 core.log, 便于统一打补丁。"""
    core.log(msg)


def _stealth_script() -> str:
    """读取 stealth/stealth.js (可选), 找不到时返回空字符串。"""
    candidates = [
        core.APP_DIR / "stealth" / "stealth.js",
        core.BUNDLE_DIR / "stealth" / "stealth.js",
    ]
    for path in candidates:
        try:
            if path.is_file():
                return path.read_text(encoding="utf-8")
        except OSError:
            continue
    return ""


_SHARE_LOCK = threading.Lock()
_SHARE_LAST = 0.0
_SHARE_MIN_INTERVAL = 1.0


def _share_page_html(
    url: str,
    session: requests.Session,
    headers: dict[str, str],
    cookies: dict[str, str] | None,
    timeout: float,
    stealth: str,
) -> str:
    """串行拉取分享页 (至少间隔 1 秒), 返回 HTML; 失败返回空串。"""
    global _SHARE_LAST
    html = ""
    with _SHARE_LOCK:
        wait = _SHARE_LAST + _SHARE_MIN_INTERVAL - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        try:
            resp = stealth_bridge.get(
                url,
                headers=headers,
                cookies=cookies or None,
                timeout=timeout,
                backend=stealth,
            )
            if resp is not None and resp.status < 400 and resp.body:
                html = resp.body.decode("utf-8", errors="ignore")
            if not html:
                r = session.get(
                    url, headers=headers, cookies=cookies or None, timeout=timeout
                )
                r.raise_for_status()
                html = r.content.decode("utf-8", errors="ignore")
        except Exception as exc:  # noqa: BLE001
            log(f"[抖音] 分享页访问失败: {exc}")
            html = ""
        finally:
            _SHARE_LAST = time.monotonic()
    return html


_DETAIL_HOSTS = (
    "https://aweme.snssdk.com",
    "https://api-hl.amemv.com",
    "https://api.amemv.com",
)


def _douyin_detail_api(
    aweme_id: str,
    session: requests.Session,
    *,
    cookies: dict[str, str] | None = None,
    timeout: float = 30.0,
    stealth: str = "auto",
) -> dict | None:
    """走 App 端 aweme/detail 接口取作品详情, 不需要 a_bogus 签名。"""
    path = (
        f"/aweme/v1/aweme/detail/?aweme_id={aweme_id}"
        "&aid=1128&version_code=300301&device_platform=android"
    )
    headers = mobile_headers(referer="https://www.douyin.com/")
    for host in _DETAIL_HOSTS:
        url = host + path
        data: dict | None = None
        resp = stealth_bridge.get(
            url,
            headers=headers,
            cookies=cookies or None,
            timeout=timeout,
            backend=stealth,
        )
        if resp is not None and resp.status < 400 and resp.body:
            try:
                data = json.loads(resp.body.decode("utf-8", errors="ignore"))
            except ValueError:
                data = None
        if data is None:
            try:
                r = session.get(
                    url, headers=headers, cookies=cookies or None, timeout=timeout
                )
                if r.status_code < 400:
                    data = r.json()
            except Exception:  # noqa: BLE001
                data = None
        detail = (data or {}).get("aweme_detail")
        if isinstance(detail, dict):
            return detail
    return None


def _douyin_info_from_detail(aweme_id: str, detail: dict) -> dict | None:
    """把 App 接口的 aweme_detail 转成 douyin_extract 的统一结构。"""
    video = detail.get("video") or {}
    play_addr = video.get("play_addr") or {}
    video_id = str(play_addr.get("uri") or "")
    urls = [str(item) for item in (play_addr.get("url_list") or []) if item]
    images: list[str] = []
    for image in detail.get("images") or []:
        if not isinstance(image, dict):
            continue
        candidates = [*(image.get("url_list") or []), *(image.get("download_url_list") or [])]
        for candidate in candidates:
            text = str(candidate)
            if "-water" in text or "watermark" in text:
                continue
            images.append(text)
            break
    if not urls and not images:
        return None
    play_url = urls[0] if urls else ""
    return {
        "aweme_id": aweme_id,
        "title": str(detail.get("desc") or f"douyin_{aweme_id}"),
        "author": str((detail.get("author") or {}).get("nickname") or ""),
        "video_id": video_id,
        "play_url": play_url,
        "play_720_url": urls[1] if len(urls) > 1 else play_url,
        "playwm_url": play_url,
        "images": images,
    }


def _follow_share_url(
    url: str,
    session: requests.Session,
    timeout: float,
    stealth: str = "auto",
) -> str:
    """跟随短链跳转, 保留 iesdouyin 分享页 URL 上的 mid/did/iid/share_sign 等参数。

    抖音的 SSR 只有在这些分享参数存在时才会下发 videoInfoRes.item_list；
    把它们丢掉、只保留作品 ID 去拼干净地址, 匿名访问时就会拿到空数据。
    """
    if re.search(r"iesdouyin\.com/share/(?:video|note)/\d{6,}", url):
        return url
    headers = mobile_headers()
    resp = stealth_bridge.get(url, headers=headers, timeout=timeout, backend=stealth)
    if resp is not None and resp.status < 400 and resp.url:
        final = str(resp.url)
        if final:
            return final
    try:
        r = session.get(
            url, headers=headers, allow_redirects=True, timeout=timeout, stream=True
        )
        final = r.url
        r.close()
        return final or url
    except Exception:  # noqa: BLE001
        return url


def _items_from_share_html(html: str) -> list[dict]:
    """从分享页 HTML 的 _ROUTER_DATA 里取出作品列表, 失败返回空表。"""
    marker = html.find("_ROUTER_DATA")
    if marker < 0:
        return []
    start = html.find("{", marker)
    if start < 0:
        return []
    try:
        data, _ = json.JSONDecoder().raw_decode(html[start:])
    except Exception:  # noqa: BLE001
        return []
    page = (data.get("loaderData") or {}).get("video_(id)/page") or {}
    items = (page.get("videoInfoRes") or {}).get("item_list") or []
    return [item for item in items if isinstance(item, dict)]


def _share_items(
    urls: list[str],
    session: requests.Session,
    headers: dict[str, str],
    cookies: dict[str, str] | None,
    timeout: float,
    stealth: str,
) -> list[dict]:
    """按顺序尝试多个分享页地址, 返回第一个带作品数据的 item_list。"""
    for page_url in urls:
        html = ""
        for attempt in range(2):
            html = _share_page_html(page_url, session, headers, cookies, timeout, stealth)
            if html:
                break
            if attempt == 0:
                time.sleep(2.0)
        items = _items_from_share_html(html) if html else []
        if items:
            return items
    return []


def _anonymous_share_items(
    url: str,
    aweme_id: str,
    timeout: float,
    stealth: str,
) -> list[dict]:
    """无 Cookie 时用保持 Cookie 的 stealth 会话解析分享页。

    抖音会在短链跳转的 Set-Cookie 里下发 ``ttwid``; 在同一个会话里带着它
    再请求分享页, SSR 才会渲染 ``videoInfoRes.item_list``。而 ``stealth_bridge.get``
    每次都是全新连接、丢掉 Cookie, 所以匿名请求干净地址时拿到的是空列表。
    """
    global _SHARE_LAST
    client = stealth_bridge.session(
        backend=stealth,
        headers=mobile_headers(),
        timeout=timeout,
    )
    if client is None:
        return []

    def _fetch(page_url: str):
        global _SHARE_LAST
        with _SHARE_LOCK:
            wait = _SHARE_LAST + _SHARE_MIN_INTERVAL - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            try:
                return client.fetch(
                    page_url, headers={"Referer": "https://www.douyin.com/"}
                )
            finally:
                _SHARE_LAST = time.monotonic()

    try:
        # 先试干净地址: 新会话第一次请求落下 ttwid, 第二次 SSR 才带数据,
        # 常见情况两次请求即可, 比先跳短链更省一次往返。
        clean_url = f"https://www.iesdouyin.com/share/video/{aweme_id}/"
        candidates: list[str] = [clean_url]
        if url and url not in candidates:
            candidates.append(url)

        # 每个地址最多试两次; 短链跳转后若拿到带 share_sign 的地址,
        # 追加到候选末尾再试 (部分受限作品需要这些参数)。
        last_status = 0
        last_size = 0
        for page_url in candidates:
            for _attempt in range(2):
                page = _fetch(page_url)
                last_status = int(getattr(page, "status", 0) or 0)
                last_size = len(page.text or "")
                items = _items_from_share_html(page.text or "")
                if items:
                    return items
                if (
                    page.url
                    and page.url != page_url
                    and "iesdouyin.com/share/" in page.url
                    and page.url not in candidates
                ):
                    # 短链已跳到真实分享页, 不必重复请求短链, 直接处理新地址
                    candidates.append(page.url)
                    break
        log(f"[抖音] 匿名分享页未返回数据 (最后响应 {last_status} / {last_size}B)。")
        return []
    except Exception as exc:  # noqa: BLE001
        log(f"[抖音] 匿名解析分享页失败: {exc}")
        return []
    finally:
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass


def _douyin_detail_headless(
    aweme_id: str,
    *,
    headless: bool = True,
    timeout: float = 15.0,
    profile_dir: str | Path | None = None,
    fingerprint: str = "auto",
) -> dict | None:
    """用无头浏览器打开作品页, 捕获页面自己发出的 web detail 接口。

    这条路径最通用: 页面会执行抖音自己的 ``webmssdk`` 生成 ``a_bogus``/``msToken``,
    我们只读取它已经签好名的响应, 不需要复制或逆向混淆代码, 也不需要 Cookie。
    """
    browser_cls = stealth_bridge.browser_class()
    if browser_cls is None:
        log("[抖音] 无头浏览器不可用, 跳过接口捕获。")
        return None
    try:
        with browser_cls(
            headless=headless,
            logger=log,
            profile_dir=profile_dir,
            fingerprint=fingerprint,
        ) as page:
            page.goto(f"https://www.douyin.com/video/{aweme_id}")
            hits = page.wait_capture(
                "aweme/v1/web/aweme/detail",
                json_only=True,
                timeout=max(5.0, timeout),
            )
            for hit in hits:
                detail = (hit.get("json") or {}).get("aweme_detail")
                if isinstance(detail, dict):
                    if not detail.get("aweme_id") or str(detail["aweme_id"]) == aweme_id:
                        return detail
            log("[抖音] 无头浏览器未捕获到作品接口 (可能触发了安全验证)。")
            return None
    except Exception as exc:  # noqa: BLE001
        log(f"[抖音] 无头详情解析失败: {exc}")
        return None


__all__ = [
    "_douyin_aweme_id",
    "douyin_extract",
    "_follow_share_url",
    "_items_from_share_html",
    "_anonymous_share_items",
    "_douyin_detail_headless",
    "_share_items",
    "_IMAGE_SUFFIXES",
    "_image_suffix",
    "douyin_save_images",
    "douyin_download_item",
    "douyin_download_batch",
    "douyin_sec_uid",
    "douyin_user_videos",
    "edge_binary",
    "_douyin_links_from_html",
    "_free_port",
    "_CdpSocket",
    "_Cdp",
    "_wait_debug_target",
    "_DOUYIN_SCROLL_JS",
    "_stealth_script",
    "_aweme_items_from_json",
    "_douyin_user_videos_capture",
    "_douyin_user_videos_dom",
    "douyin_user_videos_headless",
]


def _douyin_aweme_id(url: str, session: requests.Session, timeout: float) -> str:
    """从抖音网址中取出作品 ID, 支持 v.douyin.com 短链。"""
    match = re.search(r"/(?:video|note)/(\d{6,})", url)
    if match:
        return match.group(1)
    match = re.search(r"[?&](?:modal_id|aweme_id)=(\d{6,})", url)
    if match:
        return match.group(1)
    try:
        r = session.get(
            url, headers=mobile_headers(), allow_redirects=True, timeout=timeout, stream=True
        )
        final_url = r.url
        r.close()
    except Exception:  # noqa: BLE001
        return ""
    match = re.search(r"/(?:video|note)/(\d{6,})", final_url)
    return match.group(1) if match else ""


def douyin_extract(
    url: str,
    session: requests.Session,
    *,
    cookie_file: str | None = None,
    cookie: str | None = None,
    timeout: float = 30.0,
    stealth: str = "auto",
    headless: bool = True,
    profile_dir: str | Path | None = None,
    fingerprint: str = "auto",
) -> dict | None:
    """通过移动端分享页解析抖音视频, 优先匿名解析。

    抖音网页版 detail 接口需要 a_bogus / x-secsdk 签名, 但移动端分享页
    `iesdouyin.com/share/video/<id>/` 的 _ROUTER_DATA 里仍带有 play_addr,
    再用 aweme.snssdk.com 的 play 接口换取无水印 CDN 地址。

    没有 Cookie 时先走匿名会话: 短链跳转会让服务端下发 ``ttwid``, 同一会话
    再请求分享页就能拿到 SSR 数据, 不需要逆向签名。
    """
    aweme_id = _douyin_aweme_id(url, session, timeout)
    if not aweme_id:
        log("[抖音] 无法从网址中识别作品 ID。")
        return None

    cookies = load_cookie_dict(cookie_file, domains=("douyin", "snssdk", "bytedance"))
    cookies.update(_parse_cookie_string(cookie))

    # App 接口在没有 Cookie 时只返回空 body, 跳过可少发 6 次请求
    detail = None
    if cookies:
        detail = _douyin_detail_api(
            aweme_id, session, cookies=cookies, timeout=timeout, stealth=stealth
        )
    if detail:
        info = _douyin_info_from_detail(aweme_id, detail)
        if info:
            return info
        log("[抖音] App 接口返回的数据不完整, 改用分享页解析 ...")

    share_headers = mobile_headers(referer="https://www.douyin.com/")
    items: list[dict] = []
    if not cookies:
        items = _anonymous_share_items(url, aweme_id, timeout, stealth)

    if not items:
        candidates: list[str] = []
        resolved = _follow_share_url(url, session, timeout, stealth)
        if re.search(r"iesdouyin\.com/share/(?:video|note)/\d{6,}", resolved or ""):
            candidates.append(resolved)
        clean_url = f"https://www.iesdouyin.com/share/video/{aweme_id}/"
        if clean_url not in candidates:
            candidates.append(clean_url)

        items = _share_items(
            candidates, session, share_headers, cookies or None, timeout, stealth
        )
    if not items and not cookies and headless and stealth_bridge.normalize_mode(stealth) != "off":
        log("[抖音] 分享页未返回数据, 改用无头浏览器读取接口 ...")
        detail = _douyin_detail_headless(
            aweme_id,
            headless=headless,
            timeout=min(20.0, max(8.0, timeout / 2)),
            profile_dir=profile_dir,
            fingerprint=fingerprint,
        )
        if detail:
            info = _douyin_info_from_detail(aweme_id, detail)
            if info:
                return info
    if not items:
        log("[抖音] 分享页没有返回视频信息 (可能被风控, 或该作品需要 Cookie), 已跳过。")
        return None

    item = items[0]
    video = item.get("video") or {}
    play_addr = video.get("play_addr") or {}
    video_id = str(play_addr.get("uri") or "")
    url_list = play_addr.get("url_list") or []
    playwm_url = str(url_list[0]) if url_list else ""
    if not playwm_url and video_id:
        playwm_url = (
            "https://aweme.snssdk.com/aweme/v1/playwm/"
            f"?line=0&ratio=720p&video_id={video_id}"
        )
    # playwm 带水印; 换成 play 得到无水印版本 (两者都会 302 到 CDN)
    # 先请求 1080p, 失败再退回 720p / 带水印地址
    play_url = playwm_url.replace("/playwm/", "/play/").replace("ratio=720p", "ratio=1080p")
    play_720_url = playwm_url.replace("/playwm/", "/play/")

    # 图文作品: url_list 通常无水印; download_url_list 的模板里带 -water (抖音号水印)
    images: list[str] = []
    for image in item.get("images") or []:
        if not isinstance(image, dict):
            continue
        candidates = [*(image.get("url_list") or []), *(image.get("download_url_list") or [])]
        for candidate in candidates:
            text = str(candidate)
            if "-water" in text or "watermark" in text:
                continue
            images.append(text)
            break

    # 图文作品没有 play_addr/url_list，只有 images; 两者都没有才算解析失败。
    if not playwm_url and not images:
        log("[抖音] 未找到播放地址或图片。")
        return None

    return {
        "aweme_id": aweme_id,
        "title": str(item.get("desc") or f"douyin_{aweme_id}"),
        "author": str((item.get("author") or {}).get("nickname") or ""),
        "video_id": video_id,
        "play_url": play_url,
        "play_720_url": play_720_url,
        "playwm_url": playwm_url,
        "images": images,
    }


_IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".bmp", ".avif")


def _image_suffix(url: str) -> str:
    """从图片地址推断扩展名, 识别不了就用 .jpg。"""
    suffix = Path(urlparse(url).path).suffix.lower()
    return suffix if suffix in _IMAGE_SUFFIXES else ".jpg"


def douyin_save_images(
    images: list[str],
    out_dir: Path,
    opts: DownloadOptions,
    *,
    image_format: str = "jpg",
) -> int:
    """把图文作品的图片按 001.jpg / 002.jpg 顺序并发下载并转格式, 返回成功张数。"""
    if not images:
        return 0
    fmt = normalize_image_format(image_format, default="jpg") or "jpg"
    names = [f"{index:03d}.{fmt}" for index in range(1, len(images) + 1)]
    result = download_image_list(
        images,
        replace(opts, out_dir=out_dir),
        names=names,
        convert_format=fmt,
    )
    return result.succeeded


def douyin_download_item(
    index: int,
    total: int,
    item: dict[str, str],
    session: requests.Session,
    opts: DownloadOptions,
    *,
    cookie_file: str | None = None,
    cookie: str | None = None,
    timeout: float = 30.0,
    videos_only: bool = False,
    audio_only: bool = False,
    audio_format: str = "mp3",
    image_format: str = "jpg",
    video_format: str = "mp4",
) -> tuple[str, str]:
    """下载主页里的单个作品 (图文或视频)。

    返回 (状态, 日志文本), 状态为 ok / skip / fail; 线程池里并发调用,
    除解析与下载外不做共享状态修改。
    """
    label = f"{index:03d}/{total}"
    aweme_id = item["aweme_id"]
    detail = douyin_extract(
        f"https://www.douyin.com/video/{aweme_id}",
        session,
        cookie_file=cookie_file,
        cookie=cookie,
        timeout=timeout,
        # 批量下载可能多线程并发, 这里不再为每个作品启动无头浏览器
        headless=False,
    )
    if not detail:
        return "fail", f"[跳过] {label} 解析失败: {item['title']}"

    progress = getattr(opts, "progress", None)
    if progress is not None:
        try:
            progress(3.0)
        except Exception:
            pass
    log(f"[下载 {label}] {detail['title']}")
    referer_opts = replace(
        opts, headers={**opts.headers, "Referer": "https://www.douyin.com/"}
    )

    images = detail.get("images") or []
    if images and not videos_only and not audio_only:
        post_dir = opts.out_dir / safe_name(
            f"{index:03d} - {detail['title']}", f"douyin_{aweme_id}"
        )
        saved = douyin_save_images(
            images, post_dir, referer_opts, image_format=image_format
        )
        if saved:
            if progress is not None:
                try:
                    progress(100.0)
                except Exception:
                    pass
            return "ok", f"[抖音] {index:03d} 图文: {saved}/{len(images)} 张 -> {post_dir}"
        return "fail", f"[失败] {index:03d} 图文图片全部下载失败: {detail['title']}"
    if images:
        return "skip", f"[跳过] {index:03d} 图文作品 (已指定 --videos-only/--audio-only)"

    name = safe_name(f"{index:03d} - {detail['title']}", f"douyin_{aweme_id}")
    for play_url in (
        detail["play_url"],
        detail["play_720_url"],
        detail["playwm_url"],
    ):
        if not play_url:
            continue
        if video_download_urls(
            [play_url],
            referer_opts,
            method="ffmpeg",
            name=name,
            audio_only=audio_only,
            audio_format=audio_format,
            container=video_format,
        ).succeeded:
            return "ok", ""
        log(f"[提示] {index:03d} 该播放地址失败, 尝试备用地址 ...")
    return "fail", f"[失败] {index:03d} 所有播放地址都失败: {detail['title']}"


def douyin_download_batch(
    videos: list[dict[str, str]],
    session: requests.Session,
    opts: DownloadOptions,
    *,
    workers: int = 4,
    threshold: int = 8,
    **item_kwargs,
) -> tuple[int, int]:
    """批量下载主页作品; 作品数超过 threshold 时用多线程并行下载不同作品。

    返回 (成功数, 跳过数)。单个作品失败不影响其他作品。
    """
    total = len(videos)
    done = skipped = 0
    outer_progress = getattr(opts, "progress", None)
    progress_lock = threading.Lock()
    processed = 0
    active: dict[int, float] = {}
    last_percent = -1.0

    def report_item(index: int, percent: float) -> None:
        nonlocal last_percent
        if outer_progress is None:
            return
        try:
            value = max(0.0, min(100.0, float(percent))) / 100.0
        except (TypeError, ValueError):
            return
        with progress_lock:
            previous = active.get(index, 0.0)
            fraction = max(previous, min(value, 0.999))
            active[index] = fraction
            if not total:
                progress = 100.0
            else:
                progress = (processed + sum(active.values())) / total * 100.0
            progress = max(0.0, min(100.0, progress))
            if progress <= last_percent:
                return
            last_percent = progress
        try:
            outer_progress(progress)
        except Exception:
            pass

    def finish_item(index: int) -> None:
        nonlocal processed, last_percent
        with progress_lock:
            active.pop(index, None)
            processed += 1
            if outer_progress is None:
                return
            if not total or processed >= total:
                progress = 100.0
            else:
                progress = (processed + sum(active.values())) / total * 100.0
            progress = max(0.0, min(100.0, progress))
            if progress <= last_percent:
                return
            last_percent = progress
        try:
            outer_progress(progress)
        except Exception:
            pass

    def run(index: int, item: dict[str, str], item_opts: DownloadOptions) -> tuple[str, str]:
        if outer_progress is not None:
            item_opts = replace(
                item_opts,
                progress=lambda percent: report_item(index, percent),
            )
        return douyin_download_item(
            index, total, item, session, item_opts, **item_kwargs
        )

    def account(status: str) -> None:
        nonlocal done, skipped
        if status == "ok":
            done += 1
        elif status == "skip":
            skipped += 1

    if total > threshold and workers > 1:
        workers = min(workers, total)
        log(f"[抖音] 作品数 {total} > {threshold}, 启用 {workers} 线程并行下载 ...")
        batch_opts = replace(opts, ffmpeg_quiet=True)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {
                pool.submit(run, index, item, batch_opts): index
                for index, item in enumerate(videos, 1)
            }
            for future in as_completed(futures):
                index = futures[future]
                try:
                    status, message = future.result()
                except Exception as exc:  # noqa: BLE001
                    status, message = "fail", f"[失败] {index:03d} 下载异常: {exc}"
                if message:
                    log(message)
                account(status)
                finish_item(index)
    else:
        for index, item in enumerate(videos, 1):
            status, message = run(index, item, opts)
            if message:
                log(message)
            account(status)
            finish_item(index)
    return done, skipped


def douyin_sec_uid(url: str) -> str:
    """从抖音主页网址提取 sec_uid。"""
    match = re.search(r"/user/([A-Za-z0-9_\-]+)", url)
    return match.group(1) if match else ""


def douyin_user_videos(
    sec_uid: str,
    session,
    *,
    cookie_file: str | None = None,
    cookie: str | None = None,
    timeout: float = 30.0,
    limit: int = 0,
    _meta: dict | None = None,
) -> list[dict[str, str]]:
    """尝试列出抖音主页作品, 返回 [{"aweme_id", "title"}]。

    limit > 0 时最多返回 limit 条; 0 表示全部。
    抖音主页列表接口需要 _signature / a_bogus 签名, 未带签名时通常返回
    status_code=11110 (shark_fail_1), 此时返回已拿到的部分并给出提示。
    ``_meta`` 可供调用方读取 ``complete`` / ``reason`` 判断结果是否完整。
    """
    cookies = load_cookie_dict(cookie_file, domains=("douyin", "snssdk", "bytedance"))
    cookies.update(_parse_cookie_string(cookie))
    headers = mobile_headers(referer=f"https://www.iesdouyin.com/share/user/{sec_uid}")
    videos: list[dict[str, str]] = []
    seen: set[str] = set()
    cursor = 0

    def finish(complete: bool, reason: str = "") -> list[dict[str, str]]:
        if _meta is not None:
            _meta["complete"] = complete
            _meta["reason"] = reason
        return videos

    while True:
        params = {
            "sec_uid": sec_uid,
            "count": 21,
            "max_cursor": cursor,
            "aid": 1128,
        }
        try:
            response = session.get(
                "https://www.iesdouyin.com/web/api/v2/aweme/post/",
                params=params,
                headers=headers,
                cookies=cookies or None,
                timeout=timeout,
            )
            data = response.json()
        except Exception as exc:  # noqa: BLE001
            log(f"[抖音] 主页列表请求失败: {exc}")
            return finish(False, "request_error")

        code = data.get("status_code")
        if code not in (0, None):
            log(f"[抖音] 主页列表接口被限制 (status_code={code}, {data.get('status_msg') or ''})。")
            return finish(False, f"status_{code}")

        items = data.get("aweme_list") or []
        for item in items:
            aweme_id = str(item.get("aweme_id") or "")
            if not aweme_id or aweme_id in seen:
                continue
            seen.add(aweme_id)
            videos.append({
                "aweme_id": aweme_id,
                "title": (item.get("desc") or f"douyin_{aweme_id}").strip(),
            })
            if limit and len(videos) >= limit:
                return finish(True, "limit")

        if not items:
            return finish(True, "empty")
        if not data.get("has_more"):
            return finish(True, "end")
        next_cursor = data.get("max_cursor") or 0
        if not next_cursor or next_cursor == cursor:
            return finish(False, "cursor")
        cursor = next_cursor


def edge_binary() -> str | None:
    """查找本机 Edge/Chrome 可执行文件 (无头渲染抖音主页用)。"""
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/Edge/Application/msedge.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return shutil.which("msedge") or shutil.which("chrome")


def _douyin_links_from_html(html: str, limit: int = 0) -> list[dict[str, str]]:
    """从抖音主页 DOM 里提取作品链接 (去重, 可按 limit 截断)。"""
    soup = BeautifulSoup(html, "html.parser")
    videos: list[dict[str, str]] = []
    seen: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        match = re.search(r"/(?:video|note)/(\d{6,})", anchor["href"])
        if not match:
            continue
        aweme_id = match.group(1)
        if aweme_id in seen:
            continue
        seen.add(aweme_id)
        title = anchor.get_text(" ", strip=True) or f"douyin_{aweme_id}"
        videos.append({"aweme_id": aweme_id, "title": title})
        if limit and len(videos) >= limit:
            break
    return videos


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _CdpSocket:
    """极简 WebSocket 客户端, 只用于驱动本地 Edge 的 CDP。"""

    def __init__(self, url: str, timeout: float = 20.0):
        parsed = urlparse(url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        request = (
            f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(request.encode("utf-8"))
        response = b""
        while b"\r\n\r\n" not in response:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("WebSocket 握手失败")
            response += chunk
        if b" 101 " not in response.split(b"\r\n", 1)[0]:
            raise RuntimeError("WebSocket 握手被拒绝")
        self._buffer = b""

    def _read_exact(self, size: int) -> bytes:
        while len(self._buffer) < size:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise RuntimeError("WebSocket 连接已断开")
            self._buffer += chunk
        data, self._buffer = self._buffer[:size], self._buffer[size:]
        return data

    def _send_frame(self, payload: bytes, opcode: int = 0x1) -> None:
        header = bytearray([0x80 | opcode])
        mask = os.urandom(4)
        size = len(payload)
        if size < 126:
            header.append(0x80 | size)
        elif size < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", size)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", size)
        header += mask
        masked = bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def send(self, text: str) -> None:
        self._send_frame(text.encode("utf-8"))

    def recv(self) -> str:
        while True:
            first, second = self._read_exact(2)
            opcode = first & 0x0F
            masked = bool(second & 0x80)
            size = second & 0x7F
            if size == 126:
                size = struct.unpack(">H", self._read_exact(2))[0]
            elif size == 127:
                size = struct.unpack(">Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else b""
            payload = self._read_exact(size)
            if masked:
                payload = bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))
            if opcode == 0x8:
                raise RuntimeError("WebSocket 已关闭")
            if opcode == 0x9:
                self._send_frame(payload, opcode=0xA)
                continue
            if opcode in (0x1, 0x2):
                return payload.decode("utf-8", "replace")

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


class _Cdp:
    def __init__(self, ws_url: str, timeout: float = 20.0):
        self.ws = _CdpSocket(ws_url, timeout=timeout)
        self.next_id = 0

    def call(self, method: str, **params):
        self.next_id += 1
        call_id = self.next_id
        self.ws.send(json.dumps({"id": call_id, "method": method, "params": params}))
        while True:
            message = json.loads(self.ws.recv())
            if message.get("id") != call_id:
                continue
            if message.get("error"):
                raise RuntimeError(str(message["error"]))
            return message.get("result") or {}

    def evaluate(self, expression: str):
        result = self.call("Runtime.evaluate", expression=expression, returnByValue=True)
        return (result.get("result") or {}).get("value")

    def close(self) -> None:
        self.ws.close()


def _wait_debug_target(port: int, timeout: float) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            response = requests.get(f"http://127.0.0.1:{port}/json/list", timeout=1)
            tabs = response.json()
        except Exception:  # noqa: BLE001
            tabs = []
        for tab in tabs:
            if tab.get("type") == "page" and tab.get("webSocketDebuggerUrl"):
                return str(tab["webSocketDebuggerUrl"])
        time.sleep(0.3)
    return ""


_DOUYIN_SCROLL_JS = """(() => {
  const scrollable = (el) => {
    if (!el || el === document.body) return false;
    const oy = getComputedStyle(el).overflowY;
    return (oy === 'auto' || oy === 'scroll' || oy === 'overlay')
      && el.scrollHeight > el.clientHeight + 20;
  };
  let target = null;
  const list = document.querySelector("[data-e2e='scroll-list']");
  for (let el = list; el && el !== document.body; el = el.parentElement) {
    if (scrollable(el)) { target = el; break; }
  }
  if (!target) {
    const doc = document.scrollingElement || document.documentElement;
    if (doc && doc.scrollHeight > doc.clientHeight + 20) target = doc;
  }
  if (!target) {
    for (const el of document.querySelectorAll('*')) {
      if (!scrollable(el)) continue;
      if (!target || el.scrollHeight > target.scrollHeight) target = el;
    }
  }
  if (!target) target = document.scrollingElement || document.documentElement;
  if (!target) return 0;
  target.scrollTop = target.scrollHeight;
  if (target === document.scrollingElement || target === document.documentElement) {
    window.scrollTo(0, target.scrollHeight);
  }
  try { target.dispatchEvent(new Event('scroll', {bubbles: true})); } catch (e) {}
  return Math.round(target.scrollTop);
})()"""


def _douyin_user_videos_dom(
    sec_uid: str,
    *,
    limit: int = 0,
    wait: float = 30.0,
    cookie_file: str | None = None,
    cookie: str | None = None,
    stealth_js: bool = False,
    headless: bool = True,
    profile_dir: str | Path | None = None,
) -> list[dict[str, str]]:
    """用无头 Edge + CDP 渲染并滚动抖音主页, 从 DOM 里取作品链接 (兜底方案)。

    不弹窗口、不占用鼠标; 通过滚动触发懒加载, 直到数量稳定或达到 limit。
    需要 Cookie 才会加载完整列表 (未登录时抖音只返回首屏约 26 个)。
    """
    browser = edge_binary()
    if not browser:
        log("[抖音] 未找到 Edge/Chrome, 无法用无头浏览器枚举主页。")
        return []

    profile = Path(profile_dir) if profile_dir else Path(tempfile.mkdtemp(prefix="crawler_edge_"))
    owned_profile = profile_dir is None
    port = _free_port()
    cmd = [
        browser,
        "--no-first-run",
        "--no-default-browser-check",
        "--remote-allow-origins=*",
        "--window-size=1400,1000",
        f"--user-data-dir={profile}",
        f"--remote-debugging-port={port}",
        "about:blank",
    ]
    if headless:
        cmd.insert(1, "--headless=new")
        cmd.insert(2, "--disable-gpu")
    log("[抖音] 正在用无头 Edge 渲染主页并滚动加载 (不占用鼠标) ...")
    proc = subprocess.Popen(
        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    cdp: _Cdp | None = None
    try:
        ws_url = _wait_debug_target(port, timeout=min(20.0, wait))
        if not ws_url:
            log("[抖音] 无头浏览器调试端口未就绪。")
            return []
        cdp = _Cdp(ws_url)
        cdp.call("Page.enable")
        cdp.call("Runtime.enable")
        if stealth_js:
            script = _stealth_script()
            if script:
                cdp.call("Page.addScriptToEvaluateOnNewDocument", source=script)
                log("[抖音] 已注入反检测 JS (stealth.js)")
        cookies = load_cookie_dict(
            cookie_file, domains=("douyin", "snssdk", "bytedance")
        )
        cookies.update(_parse_cookie_string(cookie))
        cookies = _browser_cookies(cookies)
        if cookies:
            try:
                cdp.call("Network.enable")
                for name, value in cookies.items():
                    cdp.call(
                        "Network.setCookie",
                        name=name,
                        value=str(value),
                        domain=".douyin.com",
                        path="/",
                    )
                log(f"[抖音] 已向无头浏览器注入 {len(cookies)} 个 Cookie。")
            except Exception as exc:  # noqa: BLE001
                log(f"[抖音] Cookie 注入失败: {exc}")
        else:
            log("[提示] 未提供 Cookie, 无头浏览器可能只加载首屏部分作品。")
        # 无头窗口默认可能 0x0, 不设置视口时作品网格不会渲染
        try:
            cdp.call(
                "Emulation.setDeviceMetricsOverride",
                width=1400,
                height=1000,
                deviceScaleFactor=1,
                mobile=False,
            )
        except Exception:  # noqa: BLE001
            pass
        cdp.call("Page.navigate", url=f"https://www.douyin.com/user/{sec_uid}")
        time.sleep(3)

        html = ""
        previous = -1
        started = time.time()
        idle = max(8.0, min(float(wait), 12.0))
        deadline = started + max(float(wait), 0.2)
        hard_deadline = started + max(float(wait) * 20.0, 600.0)
        while time.time() < deadline:
            html = str(cdp.evaluate("document.documentElement.outerHTML") or "")
            count = len(_douyin_links_from_html(html, 0))
            if limit and count >= limit:
                break
            if count != previous:
                previous = count
                if count:
                    log(f"[抖音] 已识别 {count} 个作品, 继续滚动 ...")
                    deadline = min(hard_deadline, time.time() + idle)
            cdp.evaluate(_DOUYIN_SCROLL_JS)
            time.sleep(1.2)
    except Exception as exc:  # noqa: BLE001
        log(f"[抖音] 无头浏览器操作失败: {exc}")
        return []
    finally:
        if cdp is not None:
            cdp.close()
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
        if owned_profile:
            shutil.rmtree(profile, ignore_errors=True)

    if len(html) < 5000:
        log("[抖音] 无头浏览器没有返回页面内容 (可能被风控)。")
        return []

    videos = _douyin_links_from_html(html, limit)
    log(f"[抖音] 滚动加载后共识别 {len(videos)} 个作品。")
    return videos


def _aweme_items_from_data(data: object) -> list[dict[str, str]]:
    """从已解析的 aweme/post JSON 对象里提取作品 ID 与标题 (容错)。"""
    queue: list[object] = [data]
    index = 0
    items: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    while index < len(queue):
        node = queue[index]
        index += 1
        if isinstance(node, list):
            queue.extend(node)
            continue
        if not isinstance(node, dict):
            continue
        queue.extend(
            value for value in node.values() if isinstance(value, (dict, list))
        )
        aweme_id = str(node.get("aweme_id") or "")
        if aweme_id.isdigit() and len(aweme_id) >= 6 and aweme_id not in seen_ids:
            seen_ids.add(aweme_id)
            items.append(
                {
                    "aweme_id": aweme_id,
                    "title": str(node.get("desc") or f"douyin_{aweme_id}"),
                }
            )
    return items


def _aweme_items_from_json(text: str) -> list[dict[str, str]]:
    """从 aweme/post 接口 JSON 里提取作品 ID 与标题 (容错)。"""
    if not text:
        return []
    try:
        data = json.loads(text)
    except (TypeError, ValueError):
        return []
    return _aweme_items_from_data(data)


def _aweme_has_more(data: object) -> bool | None:
    """读取接口 JSON 中的 has_more 标记; 未出现时返回 None。"""
    queue: list[object] = [data]
    index = 0
    while index < len(queue):
        node = queue[index]
        index += 1
        if isinstance(node, list):
            queue.extend(node)
            continue
        if not isinstance(node, dict):
            continue
        if "has_more" in node:
            return bool(node.get("has_more"))
        queue.extend(
            value for value in node.values() if isinstance(value, (dict, list))
        )
    return None


_BROWSER_DROP_PREFIXES = (
    "bd_ticket",
    "bd-ticket",
    "_bd_ticket",
    "__security",
    "UIFID",
    "__ac_",
)
_BROWSER_DROP_NAMES = {
    "s_v_web_id",
    "web_sign_token",
    "d_ticket",
    "fpk1",
    "fpk2",
    "n_mh",
}


def _browser_cookies(cookies: dict[str, str] | None) -> dict[str, str]:
    """过滤会触发抖音验证码的过期“安全/设备”Cookie。

    导出的 cookie 里 bd_ticket_guard_client_web_domain / _bd_ticket_crypt_cookie
    等需要和浏览器 localStorage 里的 client key 配对; 无头环境没有这些 key,
    带上它们会被判定为环境异常并跳安全验证。实测去掉后主页可正常渲染。
    """
    if not cookies:
        return {}
    return {
        name: value
        for name, value in cookies.items()
        if name not in _BROWSER_DROP_NAMES
        and not name.startswith(_BROWSER_DROP_PREFIXES)
    }


def _default_profile_dir() -> Path:
    """浏览器持久化配置目录: 复用登录态, 验证一次后后续无头也能用。"""
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    return Path(base) / "CrawlerTool" / "browser-profile"


def _douyin_user_videos_capture(
    sec_uid: str,
    browser_cls,
    *,
    limit: int = 0,
    wait: float = 30.0,
    cookies: dict[str, str] | None = None,
    stealth_js: bool = False,
    headless: bool = True,
    profile_dir: str | Path | None = None,
    fingerprint: str = "auto",
) -> list[dict[str, str]]:
    """用无头浏览器拦截 /aweme/post 接口, 直接从 JSON 收集作品。"""
    found: dict[str, dict[str, str]] = {}
    seen_requests: set[str] = set()
    started = time.time()
    idle = max(8.0, min(float(wait), 12.0))
    deadline = started + max(10.0, float(wait))
    hard_deadline = started + max(float(wait) * 20.0, 600.0)
    with browser_cls(
        headless=headless,
        stealth_js=True if stealth_js else None,
        logger=log,
        profile_dir=profile_dir,
        fingerprint=fingerprint,
    ) as page:
        safe_cookies = _browser_cookies(cookies)
        if safe_cookies:
            count = page.set_cookies(safe_cookies, domain=".douyin.com")
            log(f"[抖音] 已向无头浏览器注入 {count} 个 Cookie (已过滤安全类)。")
        page.goto(
            f"https://www.douyin.com/user/{sec_uid}",
            timeout=min(40.0, max(15.0, wait)),
        )
        log("[抖音] 正在拦截主页作品列表接口 (aweme/post) ...")
        blocked = ""
        blocked_rounds = 0
        while time.time() < deadline:
            blocked = page.challenge() if hasattr(page, "challenge") else ""
            if blocked and not found:
                blocked_rounds += 1
                if blocked_rounds >= 2:
                    break
            else:
                blocked_rounds = 0
            payloads = page.capture("/aweme/post", json_only=True, seen=seen_requests)
            before = len(found)
            page_has_more: bool | None = None
            for entry in payloads:
                data = entry.get("json")
                if data is None:
                    text = entry.get("text") or ""
                    try:
                        data = json.loads(text) if text else None
                    except (TypeError, ValueError):
                        data = None
                items = _aweme_items_from_data(data) if data is not None else []
                for item in items:
                    found.setdefault(item["aweme_id"], item)
                flag = _aweme_has_more(data)
                if flag is False:
                    page_has_more = False
                elif flag is True and page_has_more is None:
                    page_has_more = True
            if len(found) > before:
                deadline = min(hard_deadline, time.time() + idle)
                log(f"[抖音] 接口已返回 {len(found)} 个作品, 继续滚动 ...")
            if limit and len(found) >= limit:
                break
            if page_has_more is False:
                break
            page.scroll(1, delay=1.0)
            time.sleep(0.4)

        if blocked:
            log(f"[抖音] 主页可能要求安全验证 ({blocked})。")
            log("       建议加 --browser-visible 手动完成验证 (会自动保存在 --browser-profile 目录), 或稍后重试/更换 IP。")

        try:
            dom_html = page.html()
        except Exception:  # noqa: BLE001
            dom_html = ""
        dom_items = _douyin_links_from_html(dom_html, 0)
        if not found and not dom_items:
            log("[抖音] 接口没有返回作品, DOM 也没有解析到作品链接。")
        added_dom = 0
        for item in dom_items:
            if item["aweme_id"] not in found:
                found[item["aweme_id"]] = item
                added_dom += 1
        if added_dom:
            log(f"[抖音] DOM 补充识别 {added_dom} 个作品 (共 {len(found)} 个)。")

    videos = list(found.values())
    if limit:
        videos = videos[:limit]
    return videos


def douyin_user_videos_headless(
    sec_uid: str,
    *,
    limit: int = 0,
    wait: float = 30.0,
    cookie_file: str | None = None,
    cookie: str | None = None,
    stealth_js: bool = False,
    headless: bool = True,
    profile_dir: str | Path | None = None,
    fingerprint: str = "auto",
) -> list[dict[str, str]]:
    """用无头浏览器枚举抖音主页作品。

    优先拦截页面自己的 ``aweme/post`` 接口, 直接拿结构化 JSON (速度快、不受
    DOM 改版影响); 失败时回退到滚动 + DOM 解析。

    ``profile_dir`` 会持久保存登录态/验证结果, 方便验证一次后长期复用。
    """
    if profile_dir is None:
        profile_dir = _default_profile_dir()
    cookies = load_cookie_dict(
        cookie_file, domains=("douyin", "snssdk", "bytedance")
    )
    cookies.update(_parse_cookie_string(cookie))

    browser_cls = None
    if stealth_bridge.normalize_mode("auto") != "off":
        browser_cls = stealth_bridge.browser_class()
    if browser_cls is not None:
        try:
            videos = _douyin_user_videos_capture(
                sec_uid,
                browser_cls,
                limit=limit,
                wait=wait,
                cookies=cookies,
                stealth_js=stealth_js,
                headless=headless,
                profile_dir=profile_dir,
                fingerprint=fingerprint,
            )
        except Exception as exc:  # noqa: BLE001
            log(f"[抖音] 接口拦截模式失败: {exc}")
            videos = []
        if videos:
            log(f"[抖音] 无头浏览器共捕获 {len(videos)} 个作品。")
            return videos
        log("[抖音] 接口模式未取到作品, 回退 DOM 解析 ...")
    else:
        log("[抖音] stealth.browser 不可用, 使用内置 DOM 解析。")

    return _douyin_user_videos_dom(
        sec_uid,
        limit=limit,
        wait=wait,
        cookie_file=cookie_file,
        cookie=cookie,
        stealth_js=stealth_js,
        headless=headless,
        profile_dir=profile_dir,
    )


