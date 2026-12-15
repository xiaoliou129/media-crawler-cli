"""统一的浏览器身份与请求头构造。

抓取、探测、下载都从这里取 User-Agent / Accept / Referer / sec-ch-ua,
避免同一个程序在不同请求上使用互相矛盾的浏览器版本或平台。
站点差异只用 ``referer`` / ``origin`` / ``extra`` 表达, 本模块不写站点逻辑。

版本号与 client hints 必须和 ``stealth/fingerprint.py``、``stealth/profiles.py``
保持一致 (``test_crawler.py`` 的 ``TestHeaders`` 会校验)。
"""
from __future__ import annotations

from typing import Mapping

__all__ = [
    "CHROME_VERSION",
    "DEFAULT_UA",
    "BROWSER_UA",
    "MOBILE_UA",
    "CLIENT_HINTS",
    "ACCEPT_LANGUAGE",
    "ACCEPT_DOCUMENT",
    "ACCEPT_IMAGE",
    "ACCEPT_STYLE",
    "ACCEPT_SCRIPT",
    "ACCEPT_FETCH",
    "ACCEPT_MEDIA",
    "SEC_FETCH_NAVIGATE",
    "SEC_FETCH_CORS",
    "SEC_FETCH_IMAGE",
    "SEC_FETCH_SCRIPT",
    "SEC_FETCH_STYLE",
    "SEC_FETCH_VIDEO",
    "SEC_FETCH_AUDIO",
    "merge_headers",
    "request_headers",
    "session_headers",
    "desktop_headers",
    "navigation_headers",
    "fetch_headers",
    "image_headers",
    "media_headers",
    "mobile_headers",
]

CHROME_VERSION = "140.0.0.0"
CHROME_MAJOR = CHROME_VERSION.split(".")[0]

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    f"(KHTML, like Gecko) Chrome/{CHROME_VERSION} Safari/537.36"
)
# 兼容旧调用方 (bilibili 曾单独定义过同名常量)
BROWSER_UA = DEFAULT_UA

# 移动端 Safari: 抖音分享页/接口需要移动 UA, 且不能附带桌面 client hints
MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)

CLIENT_HINTS = {
    "sec-ch-ua": (
        f'"Chromium";v="{CHROME_MAJOR}", "Not=A?Brand";v="24", '
        f'"Google Chrome";v="{CHROME_MAJOR}"'
    ),
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
}

# 以下取值来自 Blink 实测 (本机 Edge 158, 指纹伪装为 Chrome 140):
# 同一份浏览器在不同资源类型上会发不同的 Accept / Sec-Fetch-*, 这些组合比
# 单纯复制 UA 更难伪造, 也更接近真实导航与子资源请求。
ACCEPT_LANGUAGE = "zh-CN,zh;q=0.9,en;q=0.8"

ACCEPT_DOCUMENT = (
    "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,"
    "image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7"
)
ACCEPT_IMAGE = "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8"
ACCEPT_STYLE = "text/css,*/*;q=0.1"
ACCEPT_SCRIPT = "*/*"
ACCEPT_FETCH = "*/*"
ACCEPT_MEDIA = "*/*"

SEC_FETCH_NAVIGATE = {
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-User": "?1",
    "Sec-Fetch-Dest": "document",
}
SEC_FETCH_CORS = {
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Dest": "empty",
}
SEC_FETCH_IMAGE = {
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-Mode": "no-cors",
    "Sec-Fetch-Dest": "image",
}
SEC_FETCH_SCRIPT = {
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-Mode": "no-cors",
    "Sec-Fetch-Dest": "script",
}
SEC_FETCH_STYLE = {
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-Mode": "no-cors",
    "Sec-Fetch-Dest": "style",
}
SEC_FETCH_VIDEO = {
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-Mode": "no-cors",
    "Sec-Fetch-Dest": "video",
}
SEC_FETCH_AUDIO = {
    "Sec-Fetch-Site": "same-origin",
    "Sec-Fetch-Mode": "no-cors",
    "Sec-Fetch-Dest": "audio",
}


def merge_headers(*mappings: Mapping[str, str] | None) -> dict[str, str]:
    """按顺序合并非空 headers, 后者覆盖前者 (值保持原样)。"""
    merged: dict[str, str] = {}
    for mapping in mappings:
        if mapping:
            merged.update(mapping)
    return merged


def request_headers(
    ua: str | None = None,
    *,
    referer: str | None = None,
    origin: str | None = None,
    accept: str | None = None,
    extra: Mapping[str, str] | None = None,
    client_hints: bool = False,
) -> dict[str, str]:
    """构造一组请求头。

    ``client_hints`` 只在使用内置桌面 UA 时生效: 换了自定义 UA 还发 Chrome 的
    ``sec-ch-ua`` 反而会暴露身份不一致。
    """
    agent = ua or DEFAULT_UA
    headers: dict[str, str] = {"User-Agent": agent}
    # 浏览器每次请求都会带 Accept-Language; 自定义 UA 可能不是浏览器, 不自动添加
    if agent in (DEFAULT_UA, MOBILE_UA):
        headers["Accept-Language"] = ACCEPT_LANGUAGE
    if accept is not None:
        headers["Accept"] = accept
    if referer:
        headers["Referer"] = referer
    if origin:
        headers["Origin"] = origin
    if client_hints and agent == DEFAULT_UA:
        headers.update(CLIENT_HINTS)
    return merge_headers(headers, extra)


def session_headers(ua: str | None = None) -> dict[str, str]:
    """会话默认头: UA + ``Accept: */*``, 桌面 UA 时附带 client hints。"""
    return request_headers(ua, accept="*/*", client_hints=True)


def navigation_headers(
    *,
    referer: str | None = None,
    site: str | None = None,
    extra: Mapping[str, str] | None = None,
    ua: str | None = None,
    client_hints: bool = True,
) -> dict[str, str]:
    """顶层页面导航头 (Blink 的 document 请求)。

    ``site`` 默认在无 Referer 时是 ``none`` (地址栏直达), 有 Referer 时是
    ``same-origin``; 跨站跳转可显式传入 ``cross-site``。
    """
    headers = request_headers(
        ua, referer=referer, accept=ACCEPT_DOCUMENT, client_hints=client_hints
    )
    headers["Upgrade-Insecure-Requests"] = "1"
    headers.update(SEC_FETCH_NAVIGATE)
    headers["Sec-Fetch-Site"] = site or ("same-origin" if referer else "none")
    return merge_headers(headers, extra)


def fetch_headers(
    *,
    referer: str | None = None,
    origin: str | None = None,
    site: str = "same-origin",
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """页面内 fetch/XHR 头 (CORS 模式, 无 Sec-Fetch-User)。"""
    headers = request_headers(None, referer=referer, origin=origin, accept=ACCEPT_FETCH)
    headers.update(SEC_FETCH_CORS)
    headers["Sec-Fetch-Site"] = site
    return merge_headers(headers, extra)


def image_headers(
    *,
    referer: str | None = None,
    site: str = "same-origin",
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """图片/图标子资源头 (no-cors)。"""
    headers = request_headers(None, referer=referer, accept=ACCEPT_IMAGE)
    headers.update(SEC_FETCH_IMAGE)
    headers["Sec-Fetch-Site"] = site
    return merge_headers(headers, extra)


def media_headers(
    *,
    referer: str | None = None,
    site: str = "same-origin",
    dest: str = "video",
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """video/audio 子资源头; 编码仍由底层 HTTP 栈决定。"""
    headers = request_headers(None, referer=referer, accept=ACCEPT_MEDIA)
    headers.update(SEC_FETCH_VIDEO if dest == "video" else SEC_FETCH_AUDIO)
    headers["Sec-Fetch-Site"] = site
    return merge_headers(headers, extra)


def desktop_headers(
    *,
    referer: str | None = None,
    origin: str | None = None,
    accept: str | None = None,
    extra: Mapping[str, str] | None = None,
    client_hints: bool = True,
) -> dict[str, str]:
    """桌面 Chrome 头; 默认带 client hints, 与 stealth 指纹一致。"""
    return request_headers(
        DEFAULT_UA,
        referer=referer,
        origin=origin,
        accept=accept,
        extra=extra,
        client_hints=client_hints,
    )


def mobile_headers(
    *,
    referer: str | None = None,
    accept: str | None = None,
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """移动 Safari 头 (抖音); Safari 不发 client hints。"""
    return request_headers(
        MOBILE_UA, referer=referer, accept=accept, extra=extra, client_hints=False
    )
