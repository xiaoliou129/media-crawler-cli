"""浏览器指纹常量 (Python 侧的唯一定义处)。

`tls_client.cpp` 里的同名常量需要与这里保持一致: 改完 Python 侧后请同步
`kChrome` / `kFirefox` / `kSafari`, 再运行 ``build.bat`` 重新编译。
"""

from __future__ import annotations

# 浏览器身份常量统一以 crawler.headers 为准; 直接运行 stealth/ 目录时保留等价回退。
try:
    from crawler.headers import (
        ACCEPT_DOCUMENT,
        ACCEPT_LANGUAGE,
        CLIENT_HINTS,
        SEC_FETCH_NAVIGATE,
    )
except ImportError:  # pragma: no cover - standalone fallback
    ACCEPT_DOCUMENT = (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,image/apng,*/*;q=0.8,"
        "application/signed-exchange;v=b3;q=0.7"
    )
    ACCEPT_LANGUAGE = "zh-CN,zh;q=0.9,en;q=0.8"
    SEC_FETCH_NAVIGATE = {
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
    }
    CLIENT_HINTS = {
        "sec-ch-ua": (
            '"Chromium";v="140", "Not=A?Brand";v="24", "Google Chrome";v="140"'
        ),
        "sec-ch-ua-mobile": "?0",
        "sec-ch-ua-platform": '"Windows"',
    }

DEFAULT_PROFILE = "chrome"
KNOWN_PROFILES = ("chrome", "firefox", "safari", "none")

# curl_cffi 的 "chrome" 会解析成最新版 (146), 部分站点 (如 B 站) 会因此返回
# 风控灰页; 固定具体版本更稳, 实测 B 站返回完整首页。
IMPERSONATE = {
    "chrome": "chrome136",
    "firefox": "firefox135",
    "safari": "safari184",
}

# 只在调用方没有显式提供同名头时补默认值。
HEADERS = {
    "chrome": {
        "Accept": ACCEPT_DOCUMENT,
        "Accept-Language": ACCEPT_LANGUAGE,
        "Upgrade-Insecure-Requests": "1",
        **SEC_FETCH_NAVIGATE,
        **CLIENT_HINTS,
    },
    "firefox": {
        "Accept": (
            "text/html,application/xhtml+xml,application/xml;q=0.9,"
            "image/avif,image/webp,image/png,image/svg+xml,*/*;q=0.8"
        ),
        "Accept-Language": (
            "zh-CN,zh;q=0.8,zh-TW;q=0.7,zh-HK;q=0.5,en-US;q=0.3,en;q=0.2"
        ),
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
    },
    "safari": {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
    },
    "none": {},
}

# 默认连接超时上限: 站点握手慢时不要把整个 timeout 都耗在 connect 上。
MAX_CONNECT_TIMEOUT = 10.0



def profile_headers(profile: str) -> dict[str, str]:
    """返回该指纹的默认请求头 (副本)。"""
    return dict(HEADERS.get(profile) or {})


def resolve_impersonate(profile: str, impersonate: str | None = None) -> str:
    """显式 impersonate 优先, 否则按 profile 映射, 未知 profile 退回 chrome。"""
    if impersonate:
        return impersonate
    return IMPERSONATE.get(profile) or IMPERSONATE[DEFAULT_PROFILE]


def connect_timeout(timeout: float, value: float | None = None) -> float:
    """连接超时: 用户指定则用之, 否则取 timeout 与 MAX_CONNECT_TIMEOUT 的较小值。"""
    if value is not None and value > 0:
        return float(value)
    return max(1.0, min(float(timeout), MAX_CONNECT_TIMEOUT))
