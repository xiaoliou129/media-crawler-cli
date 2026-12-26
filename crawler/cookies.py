"""Cookie: JSON -> Netscape 转换、Cookie 字符串/文件解析。"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from urllib.parse import urlparse

from . import core


def log(msg: str) -> None:
    """转发到 core.log, 便于统一打补丁。"""
    core.log(msg)

__all__ = [
    "normalize_cookie_file",
    "cookie_domains",
    "_parse_cookie_string",
    "load_cookie_dict",
    "COOKIE_SITE_LABELS",
    "COOKIE_SITE_DOMAINS",
    "cookie_site_options",
    "normalize_cookie_site",
    "cookie_site_label",
    "cookie_site_for_url",
    "cookie_site_for_source",
    "detect_cookie_site",
    "merge_cookie_profiles",
]


def normalize_cookie_file(path: str) -> str:
    """yt-dlp 只认 Netscape 格式; 若是浏览器扩展导出的 JSON, 自动转换。"""
    p = Path(path).expanduser()
    if not p.is_file():
        log(f"[Cookie] 找不到 Cookie 文件: {p}")
        return path
    try:
        raw = p.read_text(encoding="utf-8-sig")
    except Exception:  # noqa: BLE001
        return path
    if raw.lstrip()[:1] not in ("[", "{"):
        return path  # 已经是 Netscape 或其它格式
    try:
        data = json.loads(raw)
    except Exception:  # noqa: BLE001
        return path
    if isinstance(data, dict):
        data = data.get("cookies", data)
    if not isinstance(data, list):
        return path

    lines = ["# Netscape HTTP Cookie File", "# Converted from JSON by CrawlerTool", ""]
    count = 0
    for item in data:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        if not name:
            continue
        domain = str(item.get("domain", "") or "").strip()
        if not domain:
            continue
        host_only = item.get("hostOnly")
        if host_only is None:
            host_only = not domain.startswith(".")
        elif isinstance(host_only, str):
            host_only = host_only.strip().lower() in ("1", "true", "yes")
        else:
            host_only = bool(host_only)
        flag = "FALSE" if host_only else "TRUE"

        cpath = str(item.get("path", "/") or "/")
        secure = item.get("secure", False)
        if isinstance(secure, str):
            secure = secure.strip().lower() in ("1", "true", "yes")
        exp = item.get("expirationDate", item.get("expires", item.get("expiration", 0)))
        try:
            exp = int(float(exp)) if exp not in (None, "") else 0
        except (TypeError, ValueError):
            exp = 0
        if exp < 0:
            exp = 0

        value = str(item.get("value", "")).replace("\t", " ").replace("\r", "").replace("\n", "")
        lines.append(f"{domain}\t{flag}\t{cpath}\t{'TRUE' if secure else 'FALSE'}\t{exp}\t{name}\t{value}")
        count += 1

    if not count:
        return path
    # 使用 mkstemp 生成不可预测的 0600 临时文件, 避免共享 temp 目录下固定文件名被抢占/符号链接覆盖
    tmp_fd = -1
    tmp_name = ""
    try:
        tmp_fd, tmp_name = tempfile.mkstemp(prefix="crawler_cookies_", suffix=".txt")
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as handle:
            tmp_fd = -1
            handle.write("\n".join(lines) + "\n")
    except Exception as exc:  # noqa: BLE001
        if tmp_fd != -1:
            try:
                os.close(tmp_fd)
            except OSError:
                pass
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        log(f"[Cookie] JSON 转换失败: {exc}")
        return path
    out = Path(tmp_name)
    log(f"[Cookie] 已将 JSON 转换为 Netscape 格式: {out} ({count} 条)")
    return str(out)


def cookie_domains(path: str | None) -> list[str]:
    if not path:
        return []
    p = Path(path).expanduser()
    if not p.is_file():
        return []
    try:
        raw = p.read_text(encoding="utf-8-sig", errors="ignore")
    except Exception:  # noqa: BLE001
        return []
    domains: set[str] = set()

    def add(domain: object) -> None:
        host = str(domain or "").strip().lower().lstrip(".")
        if host:
            domains.add(host)

    if raw.lstrip()[:1] in ("[", "{"):
        try:
            data = json.loads(raw)
        except Exception:  # noqa: BLE001
            return []
        if isinstance(data, dict):
            data = data.get("cookies", data)
        if not isinstance(data, list):
            return []
        for item in data:
            if isinstance(item, dict) and str(item.get("name", "")).strip():
                add(item.get("domain", ""))
        return sorted(domains)

    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        elif not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 7 and parts[5].strip():
            add(parts[0])
    return sorted(domains)


def _parse_cookie_string(cookie: str | None) -> dict[str, str]:
    """把 "a=1; b=2" 形式的 Cookie 字符串转成字典。"""
    result: dict[str, str] = {}
    for part in (cookie or "").split(";"):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip()
        if key:
            result[key] = value.strip()
    return result


def load_cookie_dict(
    path: str | None, domains: tuple[str, ...] | None = None
) -> dict[str, str]:
    """读取 JSON / Netscape Cookie 文件, 返回 {name: value}。

    domains 非空时只保留域名中包含这些关键字的 Cookie。
    """
    if not path:
        return {}
    p = Path(path).expanduser()
    if not p.is_file():
        return {}
    try:
        raw = p.read_text(encoding="utf-8-sig", errors="ignore")
    except Exception:  # noqa: BLE001
        return {}

    normalized_domains = tuple(
        str(item).strip().lower().lstrip(".") for item in (domains or ()) if str(item).strip()
    )

    def keep(domain: str) -> bool:
        if not normalized_domains:
            return True
        host = str(domain or "").strip().lower().lstrip(".")
        if not host:
            return False
        # 按域名边界匹配, 防止 "douyin" 误命中 notdouyin.com
        return any(
            host == key
            or host.endswith("." + key)
            or ("." not in key and len(host.split(".")) >= 2 and host.split(".")[-2] == key)
            for key in normalized_domains
        )

    if raw.lstrip()[:1] in ("[", "{"):
        try:
            data = json.loads(raw)
        except Exception:  # noqa: BLE001
            return {}
        if isinstance(data, dict):
            data = data.get("cookies", data)
        if not isinstance(data, list):
            return {}
        result: dict[str, str] = {}
        for item in data:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "")).strip()
            domain = str(item.get("domain", "") or "")
            if name and keep(domain):
                result[name] = str(item.get("value", ""))
        return result

    result = {}
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        elif not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 7 and keep(parts[0]):
            result[parts[5]] = parts[6]
    return result


COOKIE_SITE_LABELS = {
    "general": "通用",
    "douyin": "抖音",
    "bilibili": "哔哩哔哩",
    "iqiyi": "爱奇艺",
    "netease": "网易云音乐",
    "qq": "QQ 音乐",
    "kugou": "酷狗音乐",
}

COOKIE_SITE_DOMAINS = {
    "douyin": ("douyin.com", "iesdouyin.com", "snssdk.com", "bytedance.com", "amemv.com"),
    "bilibili": ("bilibili.com", "b23.tv", "bilivideo.com", "hdslb.com", "bili2233.cn"),
    "iqiyi": ("iqiyi.com", "qy.net", "71.am"),
    "netease": ("music.163.com", "163.com", "126.com", "127.net"),
    "qq": ("qq.com", "y.qq.com", "music.qq.com"),
    "kugou": ("kugou.com",),
}

_COOKIE_SITE_ALIASES = {
    "general": "general",
    "common": "general",
    "通用": "general",
    "默认": "general",
    "douyin": "douyin",
    "dy": "douyin",
    "抖音": "douyin",
    "bilibili": "bilibili",
    "bili": "bilibili",
    "b站": "bilibili",
    "哔哩哔哩": "bilibili",
    "iqiyi": "iqiyi",
    "爱奇艺": "iqiyi",
    "netease": "netease",
    "music163": "netease",
    "163": "netease",
    "网易云": "netease",
    "网易云音乐": "netease",
    "qq": "qq",
    "qqmusic": "qq",
    "qq音乐": "qq",
    "kugou": "kugou",
    "酷狗": "kugou",
    "酷狗音乐": "kugou",
}


def cookie_site_options():
    return [(label, key) for key, label in COOKIE_SITE_LABELS.items()]


def normalize_cookie_site(site) -> str:
    text = str(site or "").strip().lower()
    if not text:
        return "general"
    if text in _COOKIE_SITE_ALIASES:
        return _COOKIE_SITE_ALIASES[text]
    for key, label in COOKIE_SITE_LABELS.items():
        if text == label.lower():
            return key
    return "general"


def cookie_site_label(site) -> str:
    return COOKIE_SITE_LABELS.get(normalize_cookie_site(site), COOKIE_SITE_LABELS["general"])


def cookie_site_for_url(url) -> str:
    text = str(url or "").strip()
    if not text:
        return ""
    host = urlparse(text).hostname
    if not host and "://" not in text:
        host = urlparse("https://" + text).hostname
    host = str(host or "").strip().lower().rstrip(".")
    if not host:
        return ""
    for site, domains in COOKIE_SITE_DOMAINS.items():
        for domain in domains:
            if host == domain or host.endswith("." + domain):
                return site
    return ""


def cookie_site_for_source(source) -> str:
    text = str(source or "").strip().lower()
    if not text or text in ("all", "github"):
        return ""
    site = normalize_cookie_site(text)
    if site != "general" or text in ("general", "common", "通用"):
        return site
    return ""


def detect_cookie_site(path=None, text=None) -> str:
    scores = {key: 0 for key in COOKIE_SITE_DOMAINS}
    filenames = []
    if path:
        p = Path(str(path))
        filenames.append(p.name.lower())
        filenames.append(p.stem.lower())
        domains = cookie_domains(str(path))
    else:
        domains = []
    if text:
        filenames.append(str(text).lower())
    for domain in domains:
        host = str(domain).lower().lstrip(".")
        for site, site_domains in COOKIE_SITE_DOMAINS.items():
            for pattern in site_domains:
                if host == pattern or host.endswith("." + pattern):
                    scores[site] += 3
    hints = {
        "douyin": ("douyin", "抖音", "snssdk"),
        "bilibili": ("bilibili", "bili", "b站", "哔哩"),
        "iqiyi": ("iqiyi", "爱奇艺", "qiyi"),
        "netease": ("netease", "网易云", "music.163", "163music"),
        "qq": ("qqmusic", "qq音乐", "cookies_qq", "cookie_qq", "y.qq"),
        "kugou": ("kugou", "酷狗"),
    }
    for name in filenames:
        if not name:
            continue
        candidates = (name, name.replace("_", "").replace("-", "").replace(" ", ""))
        for site, words in hints.items():
            for candidate in candidates:
                for word in words:
                    if word in candidate:
                        scores[site] += 2
                        break
                else:
                    continue
                break
    best = ""
    best_score = 0
    for site in COOKIE_SITE_DOMAINS:
        score = scores.get(site, 0)
        if score > best_score:
            best = site
            best_score = score
    return best or "general"


def merge_cookie_profiles(
    cookie_profiles=None,
    profile_files=None,
    profile_browsers=None,
    base=None,
):
    profiles: dict[str, dict[str, str]] = {}
    for site, values in (base or {}).items():
        key = normalize_cookie_site(site)
        if not isinstance(values, dict):
            continue
        item = {
            "cookie": str(values.get("cookie", "") or "").strip(),
            "cookie_file": str(values.get("cookie_file", "") or "").strip(),
            "cookies_from_browser": str(values.get("cookies_from_browser", "") or "").strip(),
        }
        if any(item.values()):
            profiles[key] = item
    specs = (
        (cookie_profiles, "cookie"),
        (profile_files, "cookie_file"),
        (profile_browsers, "cookies_from_browser"),
    )
    for values, field in specs:
        for spec in values or []:
            text = str(spec or "")
            if "=" not in text:
                continue
            raw_site, value = text.split("=", 1)
            key = normalize_cookie_site(raw_site)
            item = profiles.setdefault(
                key,
                {"cookie": "", "cookie_file": "", "cookies_from_browser": ""},
            )
            item[field] = value.strip()
    return {
        key: values
        for key, values in profiles.items()
        if any(values.values())
    }
