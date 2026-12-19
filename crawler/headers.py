"""统一的浏览器身份与请求头构造。

抓取、探测、下载都从这里取 User-Agent / Accept / Referer / sec-ch-ua,
避免同一个程序在不同请求上使用互相矛盾的浏览器版本或平台。
站点差异只用 ``referer`` / ``origin`` / ``extra`` 表达, 本模块不写站点逻辑。

版本号与 client hints 必须和 ``stealth/fingerprint.py``、``stealth/profiles.py``
保持一致 (``test_crawler.py`` 的 ``TestHeaders`` 会校验)。

请求头行为以 Chromium 150.0.7871.181 源码为准:
- ``net/http/http_util.cc`` GenerateAcceptLanguageHeader / ExpandLanguageList:
  首项不带 q, 后续按 q=0.9, 0.8 ... 递减, 不会出现重复 q。
- ``services/network/sec_header_helpers.cc`` SetFetchMetadataHeaders:
  仅 potentially trustworthy 目标发送 Sec-Fetch-*; User 仅在 has_user_activation
  时发送 ``?1``; Site 由 target 与 initiator/referer/origin 的 URL chain 关系计算;
  MaybeRemoveSecHeaders 在重定向到不可信目标时移除 sec-ch-/sec-fetch-*.
- ``platform/loader/fetch/fetch_parameters.cc`` SetCrossOriginAccessControl 与
  ``resource_request.cc`` NeedsHTTPOrigin: CORS 请求 (含 GET/HEAD) 显式设置
  Origin; 非 GET/HEAD 按 NeedsHTTPOrigin 补 Origin; 非 CORS GET/HEAD 不发 Origin.
- ``net/base/schemeful_site.cc`` + ``net/base/url_util.cc`` GetOriginRelation:
  same_site 按 SchemefulSite 比较 (scheme 敏感、忽略端口、PSL 含 private 段),
  数据直接采用 Chromium 150 的 effective_tld_names.dat.
- ``net/url_request/url_request_job.cc`` ComputeReferrerForPolicy /
  ``referrer_policy.cc`` ReferrerPolicyFromHeader: Referer 按策略裁剪 (去凭据/
  fragment、>4096 截断为 origin、8 种策略、默认 strict-origin-when-cross-origin).
- ``net/url_request/redirect_info.cc`` / ``redirect_util.cc`` /
  ``services/network/url_loader.cc``: 重定向后按新目标重算方法、Origin、Referer、
  Sec-Fetch-* 与跨源时移除 sec-ch-*.
- ``third_party/blink/renderer/core/loader/frame_loader.cc``
  ModifyRequestForCSP: Upgrade-Insecure-Requests 仅导航请求添加 (已有则不覆盖).
- ``net/http/http_request_headers.cc`` SetAcceptEncodingIfMissing:
  Range 请求用 ``identity``; br/zstd 仅对 https / localhost 且底层有能力时声明.

裁剪后的 Chromium 150 源码树缺少 Blink 资源默认 Accept 字符串的实现
(``third_party/blink/common/loader/network_utils.cc`` 等), 所以
``ACCEPT_DOCUMENT`` / ``ACCEPT_IMAGE`` / ``ACCEPT_STYLE`` 等精确串目前标记为
“待验证”, 沿用现有客户端的值, 不声称来自 150 源码取证。
"""
from __future__ import annotations

import ipaddress
import sys
from functools import lru_cache
from pathlib import Path
from typing import Mapping, Sequence
from urllib.parse import urlsplit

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
    "expand_language_list",
    "accept_language_header",
    "is_potentially_trustworthy",
    "same_site",
    "origin_of",
    "sec_fetch_site",
    "DEFAULT_REFERRER_POLICY",
    "referrer_policy_from_header",
    "compute_referrer",
    "compute_method_for_redirect",
    "recompute_redirect_headers",
    "accept_encoding_header",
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

DEFAULT_LANGUAGE_PREFS = "zh-CN,zh,en"
ACCEPT_LANGUAGE = ""


def _split_languages(raw: str) -> list[str]:
    return [part.strip() for part in str(raw or "").split(",") if part.strip()]


def _base_language(language: str) -> str:
    """主语言子标签: 第一个 '-' 之前的部分 (net::HttpUtil::GetBaseLanguageCode)。"""
    return language.split("-", 1)[0].strip()


def expand_language_list(language_prefs: str) -> str:
    """对应 ``net::HttpUtil::ExpandLanguageList`` (http_util.cc L764-796)。"""
    languages = _split_languages(language_prefs)
    if not languages:
        return ""
    result: list[str] = []
    seen: set[str] = set()

    def add(language: str) -> None:
        # AcceptLanguageBuilder 去重, 不支持已有 q 值。
        cleaned = language.split(";", 1)[0].strip()
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)

    count = len(languages)
    for index, language in enumerate(languages):
        add(language)
        base = _base_language(language)
        if base in ("x", "i"):
            continue
        next_base = (
            _base_language(languages[index + 1]) if index + 1 < count else None
        )
        if next_base != base:
            add(base)
    return ",".join(result)


def accept_language_header(language_prefs: str = DEFAULT_LANGUAGE_PREFS) -> str:
    """对应 ``net::HttpUtil::GenerateAcceptLanguageHeader`` (http_util.cc L802-826)。

    首项不带 q, 后续依次 ``;q=0.9``、``;q=0.8`` ...; q 最低 0.1, 不出现 0。
    """
    languages = [item for item in _split_languages(language_prefs) if item]
    if not languages:
        return ""
    result = [languages[0]]
    qvalue10 = 10
    for language in languages[1:]:
        if qvalue10 > 1:
            qvalue10 -= 1
        result.append(f"{language};q=0.{qvalue10}")
    return ",".join(result)


ACCEPT_LANGUAGE = accept_language_header(expand_language_list(DEFAULT_LANGUAGE_PREFS))

# 精确资源 Accept 串 “待验证”: 裁剪源码树缺少
# third_party/blink/common/loader/network_utils.cc 与
# content/public/browser/frame_accept_header.cc 的实现。
ACCEPT_DOCUMENT = (
    "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,"
    "image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7"
)
ACCEPT_IMAGE = "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8"
ACCEPT_STYLE = "text/css,*/*;q=0.1"
# services/network/public/cpp/constants.cc: kDefaultAcceptHeaderValue = "*/*"
ACCEPT_SCRIPT = "*/*"
ACCEPT_FETCH = "*/*"
ACCEPT_MEDIA = "*/*"

# 兼容旧代码直接引用的静态预设; 实际请求请用下方构造函数以正确计算 Site。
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


# ------------------------------------------------------------------ URL / origin


def _canonical_host(host: str | None) -> str:
    """URL 主机规范化: 小写 + 非 ASCII 标签按 IDNA 转 punycode。"""
    h = str(host or "").strip().lower()
    if not h:
        return ""
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    if h.isascii():
        return h
    trailing_dot = h.endswith(".")
    body = h[:-1] if trailing_dot else h
    try:
        body = body.encode("idna").decode("ascii").lower()
    except (UnicodeError, UnicodeDecodeError):
        pass
    return body + ("." if trailing_dot else "")


def _urlsplit(url: object):
    try:
        return urlsplit(str(url))
    except (TypeError, ValueError):
        return None


def _host_of(url: str) -> str:
    parts = _urlsplit(url)
    if parts is None:
        return ""
    return _canonical_host(parts.hostname)


def _scheme_of(url: str) -> str:
    parts = _urlsplit(url)
    if parts is None:
        return ""
    return (parts.scheme or "").lower()


def _scheme_host(url: str) -> tuple[str, str, object] | None:
    """返回 (scheme, canonical_host, SplitResult); 非法 URL/端口返回 None。"""
    parts = _urlsplit(url)
    if parts is None:
        return None
    scheme = (parts.scheme or "").lower()
    try:
        parts.port  # 触发非法端口的 ValueError
    except ValueError:
        return None
    return scheme, _canonical_host(parts.hostname), parts


def _is_loopback_host(host: str) -> bool:
    if not host:
        return False
    h = str(host).strip().lower()
    if h.endswith("."):
        h = h[:-1]
    if not h:
        return False
    if h == "localhost" or h.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def is_potentially_trustworthy(url: str | None) -> bool:
    """对应 ``services/network/public/cpp/is_potentially_trustworthy.cc``.

    https/wss、file、data、about:*、blob/filesystem (继承内部 URL)、以及
    localhost/127.0.0.0/8/::1 (标准网络 scheme 下) 视为可信; 普通 http 域名
    不可信, Chromium 150 不会为它添加 Sec-Fetch-*。
    ``None`` 表示调用方无法提供目标 URL (兼容旧工具抓取), 按可信处理。
    """
    if url is None:
        return True
    value = str(url).strip()
    if not value:
        return False
    parts = _urlsplit(value)
    if parts is None:
        return False
    scheme = (parts.scheme or "").lower()
    if not scheme:
        return False
    if scheme in ("about", "data", "file"):
        # about/data 属于 secure_schemes; Origin 对它们是 opaque, 但
        # IsSchemeConsideredAuthenticated(scheme) 在源码中判为可信。
        return True
    if scheme in ("blob", "filesystem"):
        # blob:/filesystem: 的可信度继承内部 URL 的 origin/scheme。
        inner = value.split(":", 1)[1] if ":" in value else ""
        return bool(inner) and is_potentially_trustworthy(inner)
    host = _canonical_host(parts.hostname)
    if not host:
        return False
    if scheme in ("https", "wss"):
        return True
    if scheme in ("http", "ws", "ftp"):
        return _is_loopback_host(host)
    return False


def _advanced_encodings_allowed(url: str | None) -> bool:
    """SetAcceptEncodingIfMissing: url.SchemeIsCryptographic() || IsLocalhost(url)."""
    if url is None:
        return True
    if _scheme_of(url) in ("https", "wss"):
        return True
    return _is_loopback_host(_host_of(url))


def origin_of(url: str | None) -> str:
    """规范化 origin (scheme://host[:port]); 无效时返回 ``null``。"""
    if not url:
        return "null"
    parsed = _scheme_host(str(url))
    if parsed is None:
        return "null"
    scheme, host, parts = parsed
    if not scheme or not host:
        return "null"
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    default_port = {
        "http": 80, "https": 443, "ws": 80, "wss": 443, "ftp": 21,
    }.get(scheme)
    port = parts.port
    if port is None or port == default_port:
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


_PSL_FILENAME = "effective_tld_names.dat"
_STANDARD_NETWORK_SCHEMES = {"http", "https", "ftp", "ws", "wss", "file"}


def _find_psl_data() -> Path | None:
    """定位随仓库/打包发布的 Chromium 150 Public Suffix List 数据。"""
    candidates: list[Path] = []
    try:
        candidates.append(Path(__file__).resolve().parent / _PSL_FILENAME)
    except (NameError, OSError):
        pass
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        root = Path(meipass)
        candidates.append(root / "crawler" / _PSL_FILENAME)
        candidates.append(root / _PSL_FILENAME)
    for path in candidates:
        try:
            if path.is_file():
                return path
        except OSError:
            continue
    return None


@lru_cache(maxsize=1)
def _load_psl() -> tuple[frozenset[str], frozenset[str], frozenset[str]]:
    """解析 effective_tld_names.dat (ICANN + PRIVATE 全部规则)。

    返回 (exact, wildcard_suffix, exception)。规则按 IDNA 小写规范化。
    """
    path = _find_psl_data()
    if path is None:
        # 资源缺失时退化为内置默认 "*" 规则, 不让整个抓取流程因缺少数据文件崩溃
        return frozenset(), frozenset(), frozenset()
    exact: set[str] = set()
    wildcard: set[str] = set()
    exception: set[str] = set()
    try:
        handle = path.open("r", encoding="utf-8", errors="replace")
    except OSError:
        return frozenset(), frozenset(), frozenset()
    with handle:
        for raw in handle:
            line = raw.strip()
            if not line or line.startswith("//"):
                continue
            token = line.split()[0]
            if token.startswith("!"):
                rule = _canonical_host(token[1:])
                if rule:
                    exception.add(rule)
            elif token.startswith("*."):
                rule = _canonical_host(token[2:])
                if rule:
                    wildcard.add(rule)
            else:
                rule = _canonical_host(token)
                if rule:
                    exact.add(rule)
    return frozenset(exact), frozenset(wildcard), frozenset(exception)


def _is_ip_literal(host: str) -> bool:
    if not host:
        return False
    candidate = host[:-1] if host.endswith(".") else host
    try:
        ipaddress.ip_address(candidate)
        return True
    except ValueError:
        return False


def _registrable_domain(host: str) -> str:
    """对应 ``GetDomainAndRegistry(..., INCLUDE_PRIVATE_REGISTRIES)``。

    IP/空 host/自身即公共后缀 (含 wildcard/exception 生效后) 返回空串。
    Chromium 对末尾根点 ``.`` 保留在结果中, 这里同样保留以保持 SchemefulSite
    的 host 比较语义。
    """
    if not host:
        return ""
    lookup = str(host).strip().lower()
    trailing_dot = lookup.endswith(".")
    if trailing_dot:
        lookup = lookup[:-1]
    lookup = lookup.lstrip(".")
    if not lookup or _is_ip_literal(lookup):
        return ""
    lookup = _canonical_host(lookup)
    labels = [label for label in lookup.split(".") if label]
    if not labels:
        return ""
    exact, wildcard, exception = _load_psl()

    exception_len = 0
    for count in range(len(labels), 0, -1):
        if ".".join(labels[-count:]) in exception:
            exception_len = count
            break

    if exception_len:
        # 例外规则 !www.ck: 公共后缀为去掉最左标签的 ck, 注册域为 www.ck。
        public_len = exception_len - 1
    else:
        public_len = 1  # 未命中规则时的默认 "*"
        for count in range(len(labels), 0, -1):
            if ".".join(labels[-count:]) in exact:
                public_len = max(public_len, count)
                break
        for count in range(len(labels) - 1, 0, -1):
            if ".".join(labels[-count:]) in wildcard:
                public_len = max(public_len, count + 1)
                break

    if len(labels) <= public_len:
        return ""
    result = ".".join(labels[-(public_len + 1):])
    if trailing_dot:
        result += "."
    return result


def same_site(first: str | None, second: str | None) -> bool:
    """对应 ``net::SchemefulSite::IsSameSite`` (scheme 敏感、端口不参与)。

    host 相同 (忽略不同端口) -> 同站; 否则要求 scheme 相同且属于标准网络
    scheme, 并且 PSL (含 private registries) 的 registrable domain 非空且相同。
    """
    if not first or not second:
        return False
    left = _scheme_host(str(first))
    right = _scheme_host(str(second))
    if left is None or right is None:
        return False
    scheme_l, host_l, _ = left
    scheme_r, host_r, _ = right
    if not scheme_l or scheme_l != scheme_r:
        return False
    if scheme_l not in _STANDARD_NETWORK_SCHEMES:
        return False
    if scheme_l != "file" and (not host_l or not host_r):
        return False
    if host_l == host_r:
        return True
    domain_l = _registrable_domain(host_l)
    domain_r = _registrable_domain(host_r)
    return bool(domain_l) and domain_l == domain_r


def _initiator_url(
    *,
    referer: str | None = None,
    origin: str | None = None,
    initiator: str | None = None,
) -> str | None:
    if origin:
        # Origin 头本身已经是 scheme://host[:port]; "null" 视为不透明源。
        return origin.strip()
    if initiator:
        return initiator
    if referer:
        return referer
    return None


def sec_fetch_site(
    url: str | None = None,
    *,
    referer: str | None = None,
    origin: str | None = None,
    initiator: str | None = None,
    site: str | None = None,
) -> str:
    """计算 Sec-Fetch-Site: none / same-origin / same-site / cross-site。

    对应 sec_header_helpers.cc GetInitiatorRelation / GetOriginRelation:
    无发起者 (地址栏直达、无 Referer/Origin) -> ``none``; 同源 -> same-origin;
    同站 -> same-site; 否则 cross-site。显式传入 ``site`` 时直接使用。
    """
    if site:
        value = str(site).strip().lower()
        if value in ("none", "same-origin", "same-site", "cross-site"):
            return value
        raise ValueError(f"未知 Sec-Fetch-Site: {site!r}")
    source = _initiator_url(referer=referer, origin=origin, initiator=initiator)
    if not source:
        return "none"
    if source.strip().lower() == "null":
        return "cross-site"
    target = url
    if not target:
        # 老调用方只给了 referer、没有目标 URL: 视作同页子资源/同页跳转。
        if referer:
            return "same-origin"
        return "none"
    source_as_url = source if "://" in source else f"{source}"
    if origin_of(source_as_url) == "null":
        return "cross-site"
    if origin_of(source_as_url) == origin_of(target):
        return "same-origin"
    if same_site(source_as_url, target):
        return "same-site"
    return "cross-site"


def accept_encoding_header(
    url: str | None = None,
    *,
    gzip: bool = True,
    deflate: bool = True,
    brotli: bool = False,
    zstd: bool = False,
    range_request: bool = False,
    explicit: str | None = None,
) -> str:
    """对应 ``net::HttpRequestHeaders::SetAcceptEncodingIfMissing``。

    已有显式 Accept-Encoding 或 Range 请求 -> 保持显式值 / ``identity``;
    否则按底层实际解码能力声明 gzip/deflate, 仅在 https/localhost 且开启了
    brotli/zstd 时追加 ``br`` / ``zstd``。
    """
    if explicit:
        return explicit
    if range_request:
        return "identity"
    encodings: list[str] = []
    if gzip:
        encodings.append("gzip")
    if deflate:
        encodings.append("deflate")
    if _advanced_encodings_allowed(url):
        if brotli:
            encodings.append("br")
        if zstd:
            encodings.append("zstd")
    return ", ".join(encodings)


# ------------------------------------------------------------------ referrer policy

DEFAULT_REFERRER_POLICY = "strict-origin-when-cross-origin"
_REFERRER_POLICY_TOKENS = frozenset(
    {
        "no-referrer",
        "no-referrer-when-downgrade",
        "origin",
        "origin-when-cross-origin",
        "same-origin",
        "strict-origin",
        "strict-origin-when-cross-origin",
        "unsafe-url",
    }
)


def referrer_policy_from_header(value: str | None) -> str | None:
    """对应 ``net::ReferrerPolicyFromHeader`` (referrer_policy.cc L16-50)。

    逗号拆分并 trim, 从后往前取最后一个可识别 token (不区分大小写);
    未知 token 忽略; 一个可识别 token 都没有时返回 None (调用方保留原策略)。
    """
    if not value:
        return None
    tokens = [part.strip().lower() for part in str(value).split(",") if part.strip()]
    for token in reversed(tokens):
        if token in _REFERRER_POLICY_TOKENS:
            return token
    return None


def _resolve_referrer_policy(policy: str | None) -> str:
    if policy is None:
        return DEFAULT_REFERRER_POLICY
    raw = str(policy).strip().lower()
    if not raw:
        return DEFAULT_REFERRER_POLICY
    if "," in raw:
        return referrer_policy_from_header(raw) or DEFAULT_REFERRER_POLICY
    if raw in _REFERRER_POLICY_TOKENS:
        return raw
    return DEFAULT_REFERRER_POLICY


def _origin_url(url: str | None) -> str:
    """对应 ``GURL::DeprecatedGetOriginAsURL()``: origin 且以 ``/`` 结尾。"""
    if not url:
        return ""
    scheme = _scheme_of(str(url))
    if scheme not in ("http", "https", "ws", "wss", "ftp"):
        return ""
    origin = origin_of(str(url))
    if origin == "null":
        return ""
    return origin + "/"


def _strip_referrer(url: str | None) -> str:
    """对应 ``GURL::GetAsReferrer()`` (url/gurl.cc L281-295)。

    仅保留 http/https; 清除 username/password/fragment, 保留 path/query;
    GURL 规范化后空路径是 ``/``, 默认端口省略。
    """
    if not url:
        return ""
    parsed = _scheme_host(str(url))
    if parsed is None:
        return ""
    scheme, host, parts = parsed
    if scheme not in ("http", "https") or not host:
        return ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = parts.port
    default_port = 80 if scheme == "http" else 443
    netloc = host if port is None or port == default_port else f"{host}:{port}"
    path = parts.path or "/"
    raw = str(url)
    has_query = "?" in raw.split("#", 1)[0]
    query = f"?{parts.query}" if (parts.query or has_query) else ""
    return f"{scheme}://{netloc}{path}{query}"


def compute_referrer(
    original_referrer: str | None,
    destination: str | None = None,
    *,
    policy: str | None = None,
) -> str:
    """对应 ``URLRequestJob::ComputeReferrerForPolicy`` (url_request_job.cc L313-405)。

    - 先执行 GetAsReferrer: 去凭据/fragment, 仅允许 http/https; 无有效 referrer 返回空串。
    - UTF-8 序列化长度 > 4096 时裁剪为 origin-only (以 ``/`` 结尾)。
    - ``destination=None`` 时兼容旧调用: 无法判断跨源/降级, 按同源且不降级处理。
    - 8 种 Referrer-Policy 与源码 switch 一一对应; 默认
      ``strict-origin-when-cross-origin``。
    """
    effective = _resolve_referrer_policy(policy)
    stripped = _strip_referrer(original_referrer)
    if not stripped or effective == "no-referrer":
        return ""

    should_strip_to_origin = len(stripped.encode("utf-8")) > 4096
    source = str(original_referrer)
    source_origin = origin_of(source)
    source_scheme = _scheme_of(source)
    if destination is None:
        same_origin = True
        security_downgrade = False
    else:
        dest_origin = origin_of(str(destination))
        same_origin = (
            source_origin != "null"
            and dest_origin != "null"
            and source_origin == dest_origin
        )
        dest_scheme = _scheme_of(str(destination))
        security_downgrade = source_scheme in ("https", "wss") and (
            dest_scheme not in ("https", "wss")
        )

    if effective == "no-referrer-when-downgrade":
        if security_downgrade:
            return ""
    elif effective == "strict-origin-when-cross-origin":
        if security_downgrade:
            return ""
        if not same_origin:
            should_strip_to_origin = True
    elif effective == "origin-when-cross-origin":
        if not same_origin:
            should_strip_to_origin = True
    elif effective == "unsafe-url":
        pass
    elif effective == "origin":
        should_strip_to_origin = True
    elif effective == "same-origin":
        if not same_origin:
            return ""
    elif effective == "strict-origin":
        if security_downgrade:
            return ""
        should_strip_to_origin = True
    elif effective == "no-referrer":
        return ""

    if should_strip_to_origin:
        return _origin_url(source)
    return stripped


# ------------------------------------------------------------------ header builders


def merge_headers(*mappings: Mapping[str, str] | None) -> dict[str, str]:
    """按顺序合并非空 headers, 后者覆盖前者 (头名大小写不敏感, 值保持原样)。"""
    merged: dict[str, str] = {}
    for mapping in mappings:
        if not mapping:
            continue
        for key, value in mapping.items():
            lower = str(key).lower()
            for existing in [k for k in merged if str(k).lower() == lower]:
                merged.pop(existing, None)
            merged[key] = value
    return merged


def _merge_extra(
    headers: dict[str, str],
    extra: Mapping[str, str] | None,
    url: str | None,
) -> dict[str, str]:
    """合并调用方附加头；目标不可信时移除 Sec-Fetch-*/sec-ch-*，防止 extra 重新注回。"""
    merged = merge_headers(headers, extra)
    if not is_potentially_trustworthy(url):
        for key in list(merged):
            lower = str(key).lower()
            if lower.startswith("sec-fetch-") or lower.startswith("sec-ch-"):
                merged.pop(key, None)
    return merged


def request_headers(
    ua: str | None = None,
    *,
    referer: str | None = None,
    origin: str | None = None,
    accept: str | None = None,
    url: str | None = None,
    referrer_policy: str | None = None,
    extra: Mapping[str, str] | None = None,
    client_hints: bool = False,
) -> dict[str, str]:
    """构造一组请求头。

    ``client_hints`` 只在使用内置桌面 UA 时生效: 换了自定义 UA 还发 Chrome 的
    ``sec-ch-ua`` 反而会暴露身份不一致。``referer`` 会按 Chromium 150 的
    Referrer 策略针对目标 ``url`` 裁剪 (默认 strict-origin-when-cross-origin)。
    """
    agent = ua or DEFAULT_UA
    headers: dict[str, str] = {"User-Agent": agent}
    # 浏览器每次请求都会带 Accept-Language; 自定义 UA 可能不是浏览器, 不自动添加
    if agent in (DEFAULT_UA, MOBILE_UA):
        headers["Accept-Language"] = ACCEPT_LANGUAGE
    if accept is not None:
        headers["Accept"] = accept
    if referer:
        trimmed = compute_referrer(referer, url, policy=referrer_policy)
        if trimmed:
            headers["Referer"] = trimmed
    if origin:
        headers["Origin"] = origin
    if client_hints and agent == DEFAULT_UA and is_potentially_trustworthy(url):
        headers.update(CLIENT_HINTS)
    return _merge_extra(headers, extra, url)


def session_headers(ua: str | None = None) -> dict[str, str]:
    """会话默认头: UA + ``Accept: */*``, 桌面 UA 时附带 client hints。"""
    return request_headers(ua, accept="*/*", client_hints=True)


def _apply_sec_fetch(
    headers: dict[str, str],
    *,
    url: str | None,
    referer: str | None,
    origin: str | None,
    initiator: str | None,
    site: str | None,
    mode: str,
    dest: str,
    user_activation: bool | None = None,
) -> dict[str, str]:
    if not is_potentially_trustworthy(url):
        # Chromium 150: 非 potentially trustworthy 目标不添加 Sec-Fetch-*/
        # 以及 sec-ch-* (MaybeRemoveSecHeaders 同理)。
        for key in list(headers):
            lower = key.lower()
            if lower.startswith("sec-fetch-") or lower.startswith("sec-ch-"):
                headers.pop(key, None)
        return headers
    headers["Sec-Fetch-Site"] = sec_fetch_site(
        url, referer=referer, origin=origin, initiator=initiator, site=site
    )
    headers["Sec-Fetch-Mode"] = mode
    headers["Sec-Fetch-Dest"] = dest
    if user_activation is True:
        headers["Sec-Fetch-User"] = "?1"
    else:
        headers.pop("Sec-Fetch-User", None)
    return headers


def navigation_headers(
    *,
    url: str | None = None,
    referer: str | None = None,
    site: str | None = None,
    user_activation: bool = True,
    referrer_policy: str | None = None,
    extra: Mapping[str, str] | None = None,
    ua: str | None = None,
    client_hints: bool = True,
) -> dict[str, str]:
    """顶层页面导航头 (Blink 的 document 请求)。

    - GET 导航不带 Origin (NeedsHTTPOrigin: GET/HEAD 不发送)。
    - ``Sec-Fetch-User`` 只在 ``user_activation=True`` 时发送 ``?1``。
    - ``Sec-Fetch-Site`` 随目标 URL 与 Referer/Origin 的关系联动; 普通 http
      目标 (不可信) 不发送 Sec-Fetch-* / sec-ch-*。
    - ``Referer`` 按 Referrer 策略针对 ``url`` 裁剪。
    - ``url`` 为 None 时保持旧调用兼容, 视作可信且无发起者 (Site: none)。
    """
    headers = request_headers(
        ua,
        referer=referer,
        accept=ACCEPT_DOCUMENT,
        url=url,
        referrer_policy=referrer_policy,
        client_hints=client_hints,
    )
    # third_party/blink/renderer/core/loader/frame_loader.cc
    # FrameLoader::ModifyRequestForCSP (L1869-1891): 仅导航请求 (frame_type !=
    # kNone) 且尚无 Upgrade-Insecure-Requests 时添加 "1"。
    if url is None or _scheme_of(url) in ("http", "https"):
        headers["Upgrade-Insecure-Requests"] = "1"
    _apply_sec_fetch(
        headers,
        url=url,
        referer=referer,
        origin=None,
        initiator=None,
        site=site,
        mode="navigate",
        dest="document",
        user_activation=bool(user_activation),
    )
    return _merge_extra(headers, extra, url)


def _normalize_request_origin(raw: str | None, *, allow_raw: bool = False) -> str | None:
    if raw is None:
        return None
    value = str(raw).strip()
    if not value:
        return None
    if value.lower() == "null":
        return "null"
    normalized = origin_of(value)
    if normalized != "null":
        return normalized
    return value if allow_raw else "null"


def _derive_request_origin(
    origin: str | None, referer: str | None, url: str | None
) -> str | None:
    if origin is not None and str(origin).strip():
        return _normalize_request_origin(origin, allow_raw=True)
    if referer:
        return origin_of(referer)
    if url:
        return origin_of(url)
    return None


def fetch_headers(
    *,
    url: str | None = None,
    method: str = "GET",
    referer: str | None = None,
    origin: str | None = None,
    site: str | None = None,
    user_activation: bool = False,
    mode: str = "cors",
    referrer_policy: str | None = None,
    extra: Mapping[str, str] | None = None,
    client_hints: bool = True,
) -> dict[str, str]:
    """页面内 fetch/XHR 头, 支持 ``mode`` = cors / no-cors / same-origin。

    - CORS (含 GET/HEAD): ``FetchParameters::SetCrossOriginAccessControl`` 显式
      ``SetHTTPOrigin(origin)``, 所以只要可推导 initiator origin 就带 Origin;
      origin 缺省时由 referer 推导, 再退回目标 url。
    - no-cors / same-origin: 遵循 NeedsHTTPOrigin, 仅非 GET/HEAD 带 Origin。
    - ``Sec-Fetch-User`` 仅 user_activation=True 时发送。
    """
    verb = str(method or "GET").strip().upper() or "GET"
    mode_key = str(mode or "cors").strip().lower()
    if mode_key not in ("cors", "no-cors", "same-origin"):
        raise ValueError(f"未知 fetch mode: {mode!r}")
    if mode_key == "cors":
        resolved_origin = _derive_request_origin(origin, referer, url)
    elif verb not in ("GET", "HEAD"):
        resolved_origin = _derive_request_origin(origin, referer, url)
    else:
        resolved_origin = None
    headers = request_headers(
        None,
        referer=referer,
        origin=resolved_origin,
        accept=ACCEPT_FETCH,
        url=url,
        referrer_policy=referrer_policy,
        client_hints=client_hints,
    )
    _apply_sec_fetch(
        headers,
        url=url,
        referer=referer,
        origin=origin,
        initiator=None,
        site=site,
        mode=mode_key,
        dest="empty",
        user_activation=True if user_activation else None,
    )
    return _merge_extra(headers, extra, url)


def image_headers(
    *,
    url: str | None = None,
    referer: str | None = None,
    origin: str | None = None,
    site: str | None = None,
    referrer_policy: str | None = None,
    extra: Mapping[str, str] | None = None,
    client_hints: bool = True,
) -> dict[str, str]:
    """图片/图标子资源头 (no-cors)。"""
    headers = request_headers(
        None,
        referer=referer,
        accept=ACCEPT_IMAGE,
        url=url,
        referrer_policy=referrer_policy,
        client_hints=client_hints,
    )
    _apply_sec_fetch(
        headers,
        url=url,
        referer=referer,
        origin=origin,
        initiator=None,
        site=site,
        mode="no-cors",
        dest="image",
    )
    return _merge_extra(headers, extra, url)


def media_headers(
    *,
    url: str | None = None,
    referer: str | None = None,
    origin: str | None = None,
    site: str | None = None,
    dest: str = "video",
    referrer_policy: str | None = None,
    extra: Mapping[str, str] | None = None,
    client_hints: bool = True,
) -> dict[str, str]:
    """video/audio 子资源头; 编码仍由底层 HTTP 栈决定。"""
    headers = request_headers(
        None,
        referer=referer,
        accept=ACCEPT_MEDIA,
        url=url,
        referrer_policy=referrer_policy,
        client_hints=client_hints,
    )
    _apply_sec_fetch(
        headers,
        url=url,
        referer=referer,
        origin=origin,
        initiator=None,
        site=site,
        mode="no-cors",
        dest="video" if dest == "video" else "audio",
    )
    return _merge_extra(headers, extra, url)


def desktop_headers(
    *,
    referer: str | None = None,
    origin: str | None = None,
    accept: str | None = None,
    url: str | None = None,
    referrer_policy: str | None = None,
    extra: Mapping[str, str] | None = None,
    client_hints: bool = True,
) -> dict[str, str]:
    """桌面 Chrome 头; 默认带 client hints, 与 stealth 指纹一致。"""
    return request_headers(
        DEFAULT_UA,
        referer=referer,
        origin=origin,
        accept=accept,
        url=url,
        referrer_policy=referrer_policy,
        extra=extra,
        client_hints=client_hints,
    )


def mobile_headers(
    *,
    referer: str | None = None,
    accept: str | None = None,
    url: str | None = None,
    referrer_policy: str | None = None,
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """移动 Safari 头 (抖音); Safari 不发 client hints。"""
    return request_headers(
        MOBILE_UA,
        referer=referer,
        accept=accept,
        url=url,
        referrer_policy=referrer_policy,
        extra=extra,
        client_hints=False,
    )


# ------------------------------------------------------------------ redirect recomputation

_REDIRECT_BODY_HEADERS = (
    "Origin",
    "Content-Length",
    "Content-Type",
    "Content-Encoding",
    "Content-Language",
    "Content-Location",
)
_RELATION_RANK = {"same-origin": 0, "same-site": 1, "cross-site": 2}


def _ci_get(headers: Mapping[str, str], name: str) -> str | None:
    target = name.lower()
    for key, value in headers.items():
        if str(key).lower() == target:
            return value
    return None


def _ci_pop(headers: dict[str, str], name: str) -> None:
    target = name.lower()
    for key in [key for key in headers if str(key).lower() == target]:
        headers.pop(key, None)


def _ci_set(headers: dict[str, str], name: str, value: str) -> None:
    _ci_pop(headers, name)
    headers[name] = value


def compute_method_for_redirect(method: str, status_code: int) -> str:
    """对应 ``ComputeMethodForRedirect`` (redirect_info.cc L19-35)。"""
    verb = str(method or "GET").strip().upper() or "GET"
    code = int(status_code)
    if (code == 303 and verb != "HEAD") or (
        code in (301, 302) and verb == "POST"
    ):
        return "GET"
    return verb


def _origin_relation_to_source(target: str | None, source: str | None) -> str:
    if not source or str(source).strip().lower() == "null":
        return "cross-site"
    source_value = str(source).strip()
    if origin_of(source_value) == "null":
        return "cross-site"
    if not target or origin_of(target) == "null":
        return "cross-site"
    if origin_of(target) == origin_of(source_value):
        return "same-origin"
    if same_site(target, source_value):
        return "same-site"
    return "cross-site"


def recompute_redirect_headers(
    headers: Mapping[str, str],
    *,
    original_url: str,
    new_url: str,
    status_code: int,
    method: str = "GET",
    referer: str | None = None,
    referrer_policy: str | None = None,
    response_headers: Mapping[str, str] | None = None,
    initiator: str | None = None,
    url_chain: Sequence[str] | None = None,
    mode: str | None = None,
    dest: str | None = None,
    user_activation: bool | None = None,
    site: str | None = None,
) -> dict[str, str]:
    """按 Chromium 150 源码重算跨源/跨 scheme 重定向后的请求头。

    对应:
    - ``ComputeRedirectInfo`` / ``ProcessReferrerPolicyHeaderOnRedirect``:
      方法变化、响应 Referrer-Policy 覆盖原策略、新 Referer 裁剪。
    - ``RedirectUtil::UpdateHttpRequest``: 方法变化时移除 Origin 及 body 头;
      跨源保留 Origin 时写 ``Origin: null``。
    - ``URLLoader::FollowRedirect`` -> ``MaybeRemoveSecHeaders`` +
      ``SetFetchMetadataHeaders``: 新目标不可信时移除 sec-ch-/sec-fetch-*;
      可信时按 ``request.url_chain + pending_redirect_url`` 对 initiator 取最差
      关系重算 Sec-Fetch-Site, 并重算 Mode/User/Dest。
    - 返回新的 headers (不修改输入映射)。
    """
    result: dict[str, str] = dict(headers)
    existing_referer = _ci_get(result, "Referer")
    existing_origin = _ci_get(result, "Origin")
    existing_mode = _ci_get(result, "Sec-Fetch-Mode")
    existing_dest = _ci_get(result, "Sec-Fetch-Dest")
    existing_user = _ci_get(result, "Sec-Fetch-User")

    if initiator is not None and str(initiator).strip():
        effective_initiator: str | None = str(initiator).strip()
    elif existing_origin is not None and str(existing_origin).strip():
        effective_initiator = str(existing_origin).strip()
    elif existing_referer and str(existing_referer).strip():
        effective_initiator = str(existing_referer).strip()
    else:
        effective_initiator = None

    original_method = str(method or "GET").strip().upper() or "GET"
    new_method = compute_method_for_redirect(original_method, status_code)
    if new_method != original_method:
        for header_name in _REDIRECT_BODY_HEADERS:
            _ci_pop(result, header_name)

    original_origin = origin_of(original_url)
    new_origin = origin_of(new_url)
    cross_origin = (
        original_origin != "null"
        and new_origin != "null"
        and original_origin != new_origin
    )
    if cross_origin and _ci_get(result, "Origin") is not None:
        # url::Origin().Serialize() 为 "null" (跨源重定向后隐藏真实 Origin)。
        _ci_set(result, "Origin", "null")

    effective_policy = _resolve_referrer_policy(referrer_policy)
    if response_headers is not None:
        policy_header = _ci_get(response_headers, "Referrer-Policy")
        if policy_header is not None:
            parsed_policy = referrer_policy_from_header(policy_header)
            if parsed_policy is not None:
                effective_policy = parsed_policy
    base_referer = referer if referer is not None else existing_referer
    if base_referer:
        new_referer = compute_referrer(base_referer, new_url, policy=effective_policy)
        if new_referer:
            _ci_set(result, "Referer", new_referer)
        else:
            _ci_pop(result, "Referer")
    elif existing_referer is not None or referer is not None:
        _ci_pop(result, "Referer")

    if not is_potentially_trustworthy(new_url):
        for key in list(result):
            lower = str(key).lower()
            if lower.startswith("sec-fetch-") or lower.startswith("sec-ch-"):
                result.pop(key, None)
        return result

    effective_mode = (
        str(mode).strip().lower()
        if mode is not None and str(mode).strip()
        else (str(existing_mode).strip().lower() if existing_mode else "cors")
    )
    effective_dest = (
        str(dest).strip().lower()
        if dest is not None and str(dest).strip()
        else (str(existing_dest).strip().lower() if existing_dest else "empty")
    )

    if site is not None and str(site).strip():
        effective_site = sec_fetch_site(site=str(site))
    elif effective_initiator is None:
        effective_site = "none"
    else:
        targets = [str(item) for item in (url_chain or [original_url])]
        if new_url:
            targets.append(str(new_url))
        worst = 0
        for target in targets:
            relation = _origin_relation_to_source(target, effective_initiator)
            worst = max(worst, _RELATION_RANK[relation])
        effective_site = ("same-origin", "same-site", "cross-site")[worst]

    _ci_set(result, "Sec-Fetch-Site", effective_site)
    _ci_set(result, "Sec-Fetch-Mode", effective_mode)
    _ci_set(result, "Sec-Fetch-Dest", effective_dest)
    if user_activation is True:
        _ci_set(result, "Sec-Fetch-User", "?1")
    elif user_activation is False:
        _ci_pop(result, "Sec-Fetch-User")
    elif existing_user == "?1":
        _ci_set(result, "Sec-Fetch-User", "?1")
    else:
        _ci_pop(result, "Sec-Fetch-User")
    return result
