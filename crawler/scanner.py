"""通用网址扫描器: 抓取页面/脚本, 发现接口与媒体地址, 探测验证并保存站点配方。

不针对单个站点写死逻辑: 扫描器只做与站点无关的候选 URL 提取、GET 探测、
Content-Type / 扩展名 / 文件魔数判断以及 JSON 媒体地址递归查找。找到可验证的
视频/流媒体/音频/文件后, 生成 ``sites/<host>/recipe.json`` 供 auto / video
后续自动复用。
"""
from __future__ import annotations

import html as html_mod
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import urljoin, urlsplit, urlunsplit

import requests

from . import core
from .headers import DEFAULT_UA, same_site
from . import recipes as recipes_mod

__all__ = [
    "ScannerError",
    "classify_media",
    "normalize_text",
    "discover_endpoints",
    "discover_script_urls",
    "find_json_media",
    "probe_media",
    "scan_url",
]


class ScannerError(RuntimeError):
    """页面抓取失败等扫描错误。"""


def log(msg: str) -> None:
    core.log(msg)


VIDEO_EXTS = {
    "mp4", "webm", "mkv", "flv", "mov", "avi", "m4v", "ts", "mpeg", "mpg",
    "3gp", "wmv", "m2ts",
}
AUDIO_EXTS = {"mp3", "m4a", "aac", "wav", "flac", "ogg", "opus", "wma", "mka"}
STREAM_EXTS = {"m3u8", "m3u", "mpd"}
MEDIA_EXTS = VIDEO_EXTS | AUDIO_EXTS | STREAM_EXTS
FILE_EXTS = {"zip", "rar", "7z", "pdf", "apk", "exe", "dmg", "iso", "tar", "gz"}
STATIC_EXTS = {
    "js", "mjs", "css", "map", "png", "jpg", "jpeg", "gif", "webp", "bmp",
    "svg", "ico", "woff", "woff2", "ttf", "eot", "otf", "html", "htm",
    "shtml", "xhtml",
}
_SKIP_WORDS = (
    "google-analytics", "googletagmanager", "doubleclick", "facebook.net",
    "facebook.com/tr", "analytics", "sentry", "hotjar", "beacon", "pixel",
    "/track", "/log", "/report", "favicon", "manifest", "service-worker",
    "logout", "signout", "www.w3.org",
)
_URL_STRING_RE = re.compile(
    r"""(?P<q>["'])(?P<url>(?:(?:https?:)?//|/)[^"'\\\s<>]+"""
    r"""|(?:\.\.?/)?[A-Za-z0-9_~%!$&()*+,;=:@./-]+(?:\?[^"'\\\s<>]*)?)\1""",
    re.IGNORECASE,
)
_MIME_PREFIXES = (
    "text/", "application/", "image/", "video/", "audio/", "font/",
    "multipart/", "message/",
)
_BARE_MEDIA_RE = re.compile(
    r"""(?:https?:)?//[^\s"'<>\\]+?\.(?:m3u8|m3u|mpd|mp4|webm|mkv|flv|mov|avi|m4v|"""
    r"""ts|mp3|m4a|aac|wav|flac|ogg|opus)(?:\?[^"'<>\s\\]*)?""",
    re.IGNORECASE,
)
_SCRIPT_SRC_RE = re.compile(
    r"""<script[^>]+src\s*=\s*["']([^"']+)["']""", re.IGNORECASE
)
_API_HINT_RE = re.compile(
    r"(api|ajax|play|video|stream|media|detail|info|share|query|get|list|album|watch|source|file)",
    re.IGNORECASE,
)


def normalize_text(text: str | None) -> str:
    value = html_mod.unescape(str(text or ""))
    value = value.replace("\\/", "/").replace("\\u0026", "&").replace("\\u003d", "=")
    return value


def _looks_like_m3u8(text: str) -> bool:
    """校验内联 HLS 文本: 首行 #EXTM3U 且包含媒体/主播放列表标记或 URI 行。"""
    value = str(text or "").lstrip("\ufeff \t\r\n")
    if not value.startswith("#EXTM3U"):
        return False
    if re.search(r"^#EXT-X-STREAM-INF:", value, re.MULTILINE) or re.search(
        r"^#EXTINF:", value, re.MULTILINE
    ):
        return True
    return bool(re.search(r"^(?!#)\S+", value, re.MULTILINE))


def _header(headers: Mapping[str, str] | None, name: str) -> str:
    target = name.lower()
    for key, value in (headers or {}).items():
        if str(key).lower() == target:
            return str(value)
    return ""


def _ext_of(url: str) -> str:
    try:
        path = urlsplit(str(url)).path
    except ValueError:
        return ""
    leaf = path.rsplit("/", 1)[-1]
    return leaf.rsplit(".", 1)[-1].lower() if "." in leaf else ""


def classify_media(
    url: str,
    content_type: str = "",
    data: bytes = b"",
    content_disposition: str = "",
) -> tuple[str, str] | None:
    """根据响应头 + 前几 KB 魔数判断是否媒体/文件; 返回 (kind, ext) 或 None。"""
    ctype = (content_type or "").split(";")[0].strip().lower()
    ext = _ext_of(url)
    disposition = (content_disposition or "").strip().lower()
    attachment = disposition.startswith("attachment")
    if not ext and attachment:
        match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)', content_disposition, re.I)
        if match:
            filename = match.group(1).strip('"')
            ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    head = bytes(data or b"")[:512]
    if ctype in ("text/html", "application/xhtml+xml") or ext in ("html", "htm", "xhtml"):
        return None
    if ctype in ("application/json", "text/json") or ctype.endswith("+json"):
        return None

    if (
        "mpegurl" in ctype
        or ext in ("m3u8", "m3u")
        or b"#EXTM3U" in head[:200].lstrip(b"\xef\xbb\xbf \t\r\n")
    ):
        return "stream", "m3u8"
    if (
        "dash+xml" in ctype
        or ext == "mpd"
        or b"<MPD" in head[:500]
    ):
        return "stream", "mpd"

    is_video_magic = (
        b"ftyp" in head[:32]
        or head.startswith(b"\x1aE\xdf\xa3")
        or head.startswith(b"FLV")
        or (head.startswith(b"RIFF") and head[8:12] == b"AVI ")
        or (len(head) > 188 and head[0] == 0x47 and head[188] == 0x47)
    )
    if ctype.startswith("video/") or ext in VIDEO_EXTS or is_video_magic:
        return "video", ext or "mp4"
    if (
        ctype.startswith("audio/")
        or ext in AUDIO_EXTS
        or head.startswith(b"ID3")
        or head.startswith(b"fLaC")
        or head.startswith(b"OggS")
        or (head.startswith(b"RIFF") and head[8:12] == b"WAVE")
    ):
        return "audio", ext or "mp3"

    length = len(head)
    if attachment or ext in FILE_EXTS or (
        ctype in (
            "application/octet-stream",
            "application/zip",
            "application/pdf",
            "application/x-msdownload",
            "binary/octet-stream",
        )
        and length > 0
    ):
        return "file", ext or "bin"
    return None


def discover_script_urls(html_text: str, base_url: str, max_scripts: int = 6) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    limit = max(0, int(max_scripts))
    if limit == 0:
        return result
    for match in _SCRIPT_SRC_RE.finditer(str(html_text or "")):
        if len(result) >= limit:
            break
        raw = html_mod.unescape(match.group(1)).strip()
        if not raw or raw.startswith(("data:", "javascript:")):
            continue
        full = urljoin(base_url, raw)
        try:
            parts = urlsplit(full)
        except ValueError:
            continue
        if parts.scheme not in ("http", "https") or not parts.hostname:
            continue
        if not same_site(base_url, full):
            continue
        full = urlunsplit((parts.scheme, parts.netloc, parts.path or "/", parts.query, ""))
        if full in seen:
            continue
        seen.add(full)
        result.append(full)
    return result


def _candidate_score(url: str) -> int:
    ext = _ext_of(url)
    if ext in MEDIA_EXTS:
        return 0
    try:
        parts = urlsplit(url)
    except ValueError:
        return 2
    if _API_HINT_RE.search(parts.path or "") or _API_HINT_RE.search(parts.query or ""):
        return 1
    if ext in ("json", "php", "asp", "aspx", "jsp", "do", "cgi"):
        return 1
    return 2


def discover_endpoints(
    text: str,
    base_url: str,
    *,
    max_candidates: int = 40,
) -> list[str]:
    """从 HTML / JS / JSON 文本里提取同站候选媒体 URL 与 API 接口。"""
    value = normalize_text(text)
    found: list[str] = []
    seen: set[str] = set()

    def add(raw: str) -> None:
        if not raw:
            return
        raw = html_mod.unescape(str(raw).strip()).strip("\"'")
        if not raw or any(ch in raw for ch in ("{", "}", "$", "\\")):
            return
        if raw.startswith(("data:", "blob:", "javascript:", "mailto:", "tel:")):
            return
        lower_raw = raw.lower()
        if lower_raw.startswith(_MIME_PREFIXES):
            tail = lower_raw.split("/", 1)[1]
            # 纯 MIME (application/json) 跳过; video/rel.mp4 这类相对路径保留。
            if "/" not in tail and "." not in tail:
                return
        if not raw.startswith(("http://", "https://", "//", "/", "./", "../")):
            # 相对地址: 必须像路径 (带 / 或查询串) 或媒体/接口文件, 避免误收普通文本。
            relative_ext = _ext_of(urljoin(base_url, raw))
            if "/" not in raw and "?" not in raw and relative_ext not in (
                MEDIA_EXTS | FILE_EXTS | {"json", "php", "asp", "aspx", "jsp", "do", "cgi"}
            ):
                return
        try:
            # 协议相对地址交给 urljoin 继承 base_url 的 scheme, 不能硬编码 https
            full = urljoin(base_url, raw)
            parts = urlsplit(full)
        except ValueError:
            return
        scheme = (parts.scheme or "").lower()
        host = (parts.hostname or "").lower()
        if scheme not in ("http", "https") or not host:
            return
        lower_full = full.lower()
        if any(word in lower_full for word in _SKIP_WORDS):
            return
        ext = _ext_of(full)
        if ext in STATIC_EXTS:
            return
        if not same_site(base_url, full):
            return
        full = urlunsplit((parts.scheme, parts.netloc, parts.path or "/", parts.query, ""))
        if full in seen or full.rstrip("/") == str(base_url).rstrip("/"):
            return
        seen.add(full)
        found.append(full)

    for match in _URL_STRING_RE.finditer(value):
        add(match.group("url"))
    for match in _BARE_MEDIA_RE.finditer(value):
        add(match.group(0))
    found.sort(key=_candidate_score)
    limit = max(0, int(max_candidates))
    return found[:limit]


def find_json_media(
    data: Any,
    base_url: str,
    *,
    max_results: int = 30,
) -> list[dict]:
    """递归查找 JSON 中可能指向媒体/文件的 URL 或内联 m3u8。"""
    results: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def add(entry_type: str, value: str, path: list) -> None:
        if len(results) >= max_results:
            return
        key = (entry_type, value)
        if key in seen:
            return
        seen.add(key)
        results.append({"type": entry_type, "value": value, "path": path})

    def walk(node: Any, path: list, depth: int) -> None:
        if len(results) >= max_results or depth > 10:
            return
        if isinstance(node, dict):
            for key, item in node.items():
                walk(item, path + [key], depth + 1)
        elif isinstance(node, list):
            for index, item in enumerate(node):
                walk(item, path + [index], depth + 1)
        elif isinstance(node, str):
            text = node.strip()
            if not text or len(text) > 8192:
                return
            normalized = normalize_text(text)
            if normalized.lstrip().startswith("#EXTM3U"):
                if _looks_like_m3u8(normalized):
                    add("m3u8", normalized, path)
                return
            if normalized.startswith(("http://", "https://", "//", "/")):
                add("url", urljoin(base_url, normalized), path)
            elif normalized.startswith(("./", "../")):
                add("url", urljoin(base_url, normalized), path)
            elif _ext_of(urljoin(base_url, normalized)) in (MEDIA_EXTS | FILE_EXTS):
                add("url", urljoin(base_url, normalized), path)

    walk(data, [], 0)
    return results


def _read_bytes(resp: Any, limit: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    try:
        iterator = resp.iter_content(chunk_size=8192)
    except Exception:  # noqa: BLE001
        iterator = None
    if iterator is not None:
        try:
            for chunk in iterator:
                if not chunk:
                    continue
                if isinstance(chunk, str):
                    chunk = chunk.encode("utf-8", "replace")
                chunks.append(bytes(chunk))
                total += len(chunk)
                if total >= limit:
                    break
        except Exception:  # noqa: BLE001
            pass
    else:
        content = getattr(resp, "content", b"") or b""
        if isinstance(content, str):
            content = content.encode("utf-8", "replace")
        chunks.append(bytes(content))
    return b"".join(chunks)[: max(0, int(limit))]


def _close_resp(resp: Any) -> None:
    try:
        resp.close()
    except Exception:  # noqa: BLE001
        pass


def probe_media(
    url: str,
    session: requests.Session,
    *,
    timeout: float = 30.0,
    headers: Mapping[str, str] | None = None,
) -> dict | None:
    """GET 只读前 512 字节, 验证 URL 是否视频/流/音频/文件。"""
    resp = None
    try:
        resp = session.get(
            url,
            headers=dict(headers or {}),
            timeout=timeout,
            allow_redirects=True,
            stream=True,
        )
        status = int(getattr(resp, "status_code", 0) or 0)
        if status >= 400 or status in (204, 304):
            return None
        resp_headers = getattr(resp, "headers", {}) or {}
        ctype = _header(resp_headers, "Content-Type")
        disposition = _header(resp_headers, "Content-Disposition")
        data = _read_bytes(resp, 512)
        final_url = getattr(resp, "url", None) or url
        classified = classify_media(final_url, ctype, data, disposition)
        if not classified:
            classified = classify_media(url, ctype, data, disposition)
        if not classified:
            return None
        kind, ext = classified
        try:
            size = int(_header(resp_headers, "Content-Length") or 0)
        except ValueError:
            size = 0
        return {
            "url": url,
            "final_url": final_url,
            "kind": kind,
            "extension": ext,
            "content_type": ctype.split(";")[0].strip().lower(),
            "size": size,
        }
    except Exception:  # noqa: BLE001
        return None
    finally:
        if resp is not None:
            _close_resp(resp)


def _probe_endpoint(
    url: str,
    session: requests.Session,
    *,
    timeout: float,
    headers: Mapping[str, str],
) -> dict:
    """探测候选接口: 返回 {'direct': media|None, 'json': (data, title)} / 空。"""
    resp = None
    try:
        resp = session.get(
            url,
            headers=dict(headers),
            timeout=timeout,
            allow_redirects=True,
            stream=True,
        )
        status = int(getattr(resp, "status_code", 0) or 0)
        if status >= 400 or status in (204, 304):
            return {}
        resp_headers = getattr(resp, "headers", {}) or {}
        ctype = _header(resp_headers, "Content-Type")
        base_ctype = ctype.split(";")[0].strip().lower()
        final_url = getattr(resp, "url", None) or url
        ext = _ext_of(final_url) or _ext_of(url)
        if base_ctype.startswith(("video/", "audio/")) or "mpegurl" in base_ctype or "dash+xml" in base_ctype or ext in MEDIA_EXTS:
            data = _read_bytes(resp, 512)
            classified = classify_media(final_url, ctype, data, _header(resp_headers, "Content-Disposition"))
            if classified:
                kind, ext = classified
                return {
                    "direct": {
                        "url": url,
                        "final_url": final_url,
                        "kind": kind,
                        "extension": ext,
                        "content_type": base_ctype,
                    }
                }
            return {}
        if base_ctype in ("text/html", "application/xhtml+xml"):
            return {}
        raw = _read_bytes(resp, 1_500_000)
        if not raw:
            return {}
        # 内联 m3u8 / MPD / 二进制媒体
        classified = classify_media(final_url, ctype, raw[:512], _header(resp_headers, "Content-Disposition"))
        if classified and classified[0] in ("stream", "video", "audio"):
            kind, ext = classified
            return {
                "direct": {
                    "url": url,
                    "final_url": final_url,
                    "kind": kind,
                    "extension": ext,
                    "content_type": base_ctype,
                }
            }
        text = raw.decode("utf-8", "replace").strip()
        if text.startswith(("{", "[")):
            try:
                data = json.loads(text)
            except ValueError:
                return {}
            return {"json": data, "final_url": final_url, "content_type": base_ctype}
        if classified:
            kind, ext = classified
            return {
                "direct": {
                    "url": url,
                    "final_url": final_url,
                    "kind": kind,
                    "extension": ext,
                    "content_type": base_ctype,
                }
            }
        return {}
    except Exception:  # noqa: BLE001
        return {}
    finally:
        if resp is not None:
            _close_resp(resp)


_find_title_in_json = recipes_mod.find_json_title


_KIND_RANK = {"video": 0, "stream": 1, "audio": 2, "file": 3}


def _probe_headers(page_url: str, headers: Mapping[str, str] | None) -> dict[str, str]:
    result = dict(headers or {})
    result.setdefault("Accept", "*/*")
    result.setdefault("Referer", page_url)
    return result


def _build_recipe(
    *,
    sample_url: str,
    final_url: str,
    source: str,
    kind: str,
    api_url_template: str | None,
    extract_type: str,
    extract_path: list,
    title: str = "",
    title_path: list | None = None,
    content_type: str = "",
    extension: str = "",
) -> dict:
    host = urlsplit(sample_url).hostname or urlsplit(final_url).hostname or ""
    recipe: dict[str, Any] = {
        "version": recipes_mod.RECIPE_VERSION,
        "host": host.lower(),
        "url_pattern": recipes_mod.build_url_pattern(sample_url),
        "sample_url": sample_url,
        "sample_final_url": final_url,
        "media_kind": kind,
        "source": source,
        "api_url_template": api_url_template,
        "extract": {"type": extract_type, "path": list(extract_path or [])},
        "title": title,
        "title_path": list(title_path or []),
        "content_type": content_type,
        "extension": extension,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    return recipe


def scan_url(
    url: str,
    session: requests.Session,
    *,
    timeout: float = 30.0,
    headers: Mapping[str, str] | None = None,
    max_candidates: int = 40,
    max_scripts: int = 6,
    fetch_scripts: bool = True,
    recipe_dir: str | Path | None = None,
    save: bool = True,
) -> dict:
    """扫描一个网址: 发现候选接口/媒体, 验证媒体类型并保存配方。"""
    url = str(url).strip()
    if not url.lower().startswith(("http://", "https://")):
        raise ScannerError(f"仅支持 http(s) 网址: {url!r}")
    report: dict[str, Any] = {
        "url": url,
        "final_url": url,
        "endpoints": [],
        "found_results": [],
        "recipe": None,
        "recipe_path": None,
    }
    request_headers = dict(headers or {})
    resp = None
    page_text = ""
    page_final = url
    page_ctype = ""
    initial_direct: dict | None = None
    try:
        resp = session.get(
            url,
            headers=request_headers,
            timeout=timeout,
            allow_redirects=True,
            stream=True,
        )
        status = int(getattr(resp, "status_code", 0) or 0)
        if status >= 400:
            raise ScannerError(f"页面返回 HTTP {status}: {url}")
        resp_headers = getattr(resp, "headers", {}) or {}
        page_ctype = _header(resp_headers, "Content-Type").split(";")[0].strip().lower()
        page_final = getattr(resp, "url", None) or url
        report["final_url"] = page_final
        ext = _ext_of(page_final) or _ext_of(url)
        is_probable_media = (
            page_ctype.startswith(("video/", "audio/"))
            or "mpegurl" in page_ctype
            or "dash+xml" in page_ctype
            or ext in MEDIA_EXTS
        )
        if is_probable_media:
            head = _read_bytes(resp, 512)
            classified = classify_media(
                page_final, page_ctype, head, _header(resp_headers, "Content-Disposition")
            )
            if classified:
                kind, media_ext = classified
                initial_direct = {
                    "url": url,
                    "final_url": page_final,
                    "kind": kind,
                    "extension": media_ext,
                    "content_type": page_ctype,
                }
        else:
            raw = _read_bytes(resp, 2_000_000)
            page_text = raw.decode("utf-8", "replace")
            if not page_text.strip() and not page_ctype:
                # 既没有响应头也没有文本, 仍尝试按魔数判断
                classified = classify_media(page_final, page_ctype, raw[:512], "")
                if classified:
                    kind, media_ext = classified
                    initial_direct = {
                        "url": url,
                        "final_url": page_final,
                        "kind": kind,
                        "extension": media_ext,
                        "content_type": page_ctype,
                    }
    except ScannerError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise ScannerError(f"无法访问网址: {exc}") from exc
    finally:
        if resp is not None:
            _close_resp(resp)

    probe_hdrs = _probe_headers(page_final, headers)
    findings: list[dict] = []
    candidate_limit = max(0, int(max_candidates))

    if initial_direct:
        report["endpoints"].append(
            {
                "url": url,
                "source": "direct",
                "result": initial_direct["kind"],
                "kind": initial_direct["kind"],
            }
        )
        report["found_results"].append(
            {"url": url, "source": "direct", "kind": initial_direct["kind"]}
        )
        findings.append(
            {
                "source": "direct",
                "kind": initial_direct["kind"],
                "api_url_template": None,
                "extract_type": "page_direct",
                "extract_path": [],
                "title": "",
                "title_path": [],
                "content_type": initial_direct["content_type"],
                "extension": initial_direct["extension"],
                "endpoint": url,
            }
        )
    elif page_text.strip():
        stripped = page_text.lstrip()
        # 输入本身是 JSON 接口的情况
        if stripped.startswith(("{", "[")):
            try:
                input_json = json.loads(stripped)
            except ValueError:
                input_json = None
            if input_json is not None:
                title_info = _find_title_in_json(input_json)
                api_template = recipes_mod.make_endpoint_template(url, [url])
                for candidate in find_json_media(input_json, page_final)[:candidate_limit]:
                    if candidate["type"] == "m3u8":
                        probe = (
                            {"kind": "stream", "extension": "m3u8", "content_type": ""}
                            if _looks_like_m3u8(candidate["value"])
                            else None
                        )
                    else:
                        probe = probe_media(
                            candidate["value"], session, timeout=timeout, headers=probe_hdrs
                        )
                    if not probe:
                        report["endpoints"].append(
                            {
                                "url": candidate["value"],
                                "source": "json",
                                "result": "not-media",
                                "kind": "",
                            }
                        )
                        continue
                    kind = probe["kind"]
                    report["endpoints"].append(
                        {
                            "url": candidate["value"],
                            "source": "json",
                            "result": kind,
                            "kind": kind,
                        }
                    )
                    report["found_results"].append(
                        {
                            "url": candidate["value"],
                            "source": "json",
                            "kind": kind,
                        }
                    )
                    findings.append(
                        {
                            "source": "api",
                            "kind": kind,
                            "api_url_template": api_template,
                            "extract_type": (
                                "json_m3u8" if candidate["type"] == "m3u8" else "json_url"
                            ),
                            "extract_path": candidate["path"],
                            "title": title_info[0] if title_info else "",
                            "title_path": title_info[1] if title_info else [],
                            "content_type": probe.get("content_type", ""),
                            "extension": probe.get("extension", ""),
                            "endpoint": url,
                        }
                    )
        else:
            text_parts = [page_text]
            if fetch_scripts:
                for script_url in discover_script_urls(page_text, page_final, max_scripts):
                    script_resp = None
                    try:
                        script_resp = session.get(
                            script_url,
                            headers=request_headers,
                            timeout=timeout,
                            allow_redirects=True,
                            stream=True,
                        )
                        if int(getattr(script_resp, "status_code", 0) or 0) < 400:
                            raw_script = _read_bytes(script_resp, 1_500_000)
                            if raw_script:
                                text_parts.append(raw_script.decode("utf-8", "replace"))
                    except Exception:  # noqa: BLE001
                        pass
                    finally:
                        if script_resp is not None:
                            _close_resp(script_resp)
            combined = "\n".join(text_parts)
            candidates = discover_endpoints(
                combined, page_final, max_candidates=max_candidates
            )
            # 若页面 URL 带查询参数, 对无查询串的 API 候选补一份带样例参数的变体
            try:
                page_query = urlsplit(page_final).query
            except ValueError:
                page_query = ""
            expanded: list[str] = []
            seen_candidates: set[str] = set()
            for candidate in candidates:
                for item in (candidate,):
                    if item not in seen_candidates:
                        seen_candidates.add(item)
                        expanded.append(item)
                if page_query and "?" not in candidate and _candidate_score(candidate) <= 1:
                    variant = candidate + "?" + page_query
                    if variant not in seen_candidates:
                        seen_candidates.add(variant)
                        expanded.append(variant)
            candidates = expanded[:candidate_limit * 2]

            for endpoint in candidates:
                ext = _ext_of(endpoint)
                if ext in MEDIA_EXTS:
                    probe = probe_media(endpoint, session, timeout=timeout, headers=probe_hdrs)
                    if probe:
                        kind = probe["kind"]
                        report["endpoints"].append(
                            {
                                "url": endpoint,
                                "source": "page",
                                "result": kind,
                                "kind": kind,
                            }
                        )
                        report["found_results"].append(
                            {"url": probe["final_url"], "source": "page", "kind": kind}
                        )
                        findings.append(
                            {
                                "source": "api",
                                "kind": kind,
                                "api_url_template": recipes_mod.make_endpoint_template(
                                    endpoint, [url, page_final]
                                ),
                                "extract_type": "direct",
                                "extract_path": [],
                                "title": "",
                                "title_path": [],
                                "content_type": probe.get("content_type", ""),
                                "extension": probe.get("extension", ""),
                                "endpoint": endpoint,
                            }
                        )
                    else:
                        report["endpoints"].append(
                            {
                                "url": endpoint,
                                "source": "page",
                                "result": "not-media",
                                "kind": "",
                            }
                        )
                    continue

                probed = _probe_endpoint(
                    endpoint, session, timeout=timeout, headers=probe_hdrs
                )
                if not probed:
                    report["endpoints"].append(
                        {
                            "url": endpoint,
                            "source": "page",
                            "result": "no-media",
                            "kind": "",
                        }
                    )
                    continue
                if probed.get("direct"):
                    direct = probed["direct"]
                    kind = direct["kind"]
                    report["endpoints"].append(
                        {
                            "url": endpoint,
                            "source": "api",
                            "result": kind,
                            "kind": kind,
                        }
                    )
                    report["found_results"].append(
                        {
                            "url": direct.get("final_url") or endpoint,
                            "source": "api",
                            "kind": kind,
                        }
                    )
                    findings.append(
                        {
                            "source": "api",
                            "kind": kind,
                            "api_url_template": recipes_mod.make_endpoint_template(
                                endpoint, [url, page_final]
                            ),
                            "extract_type": "direct",
                            "extract_path": [],
                            "title": "",
                            "title_path": [],
                            "content_type": direct.get("content_type", ""),
                            "extension": direct.get("extension", ""),
                            "endpoint": endpoint,
                        }
                    )
                    continue
                data = probed.get("json")
                if data is None:
                    report["endpoints"].append(
                        {
                            "url": endpoint,
                            "source": "api",
                            "result": "no-media",
                            "kind": "",
                        }
                    )
                    continue
                title_info = _find_title_in_json(data)
                api_template = recipes_mod.make_endpoint_template(
                    endpoint, [url, page_final]
                )
                best_for_api: dict | None = None
                for candidate in find_json_media(data, probed.get("final_url") or endpoint)[:candidate_limit]:
                    if candidate["type"] == "m3u8":
                        probe = (
                            {"kind": "stream", "extension": "m3u8", "content_type": ""}
                            if _looks_like_m3u8(candidate["value"])
                            else None
                        )
                    else:
                        probe = probe_media(
                            candidate["value"], session, timeout=timeout, headers=probe_hdrs
                        )
                        report["endpoints"].append(
                            {
                                "url": candidate["value"],
                                "source": "api-response",
                                "result": probe["kind"] if probe else "not-media",
                                "kind": probe["kind"] if probe else "",
                            }
                        )
                    if not probe:
                        continue
                    finding = {
                        "source": "api",
                        "kind": probe["kind"],
                        "api_url_template": api_template,
                        "extract_type": (
                            "json_m3u8" if candidate["type"] == "m3u8" else "json_url"
                        ),
                        "extract_path": candidate["path"],
                        "title": title_info[0] if title_info else "",
                        "title_path": title_info[1] if title_info else [],
                        "content_type": probe.get("content_type", ""),
                        "extension": probe.get("extension", ""),
                        "endpoint": endpoint,
                        "media_url": candidate["value"],
                    }
                    if best_for_api is None or _KIND_RANK.get(finding["kind"], 9) < _KIND_RANK.get(best_for_api["kind"], 9):
                        best_for_api = finding
                    if candidate_limit and len(
                        [r for r in report["found_results"] if r["source"] == "api"]
                    ) >= candidate_limit:
                        break
                if best_for_api:
                    report["found_results"].append(
                        {
                            "url": best_for_api.get("media_url") or endpoint,
                            "source": "api",
                            "kind": best_for_api["kind"],
                        }
                    )
                    findings.append(best_for_api)
                report["endpoints"].append(
                    {
                        "url": endpoint,
                        "source": "api",
                        "result": best_for_api["kind"] if best_for_api else "no-media",
                        "kind": best_for_api["kind"] if best_for_api else "",
                    }
                )

    if findings:
        findings.sort(key=lambda item: (_KIND_RANK.get(item["kind"], 9), 0 if item["source"] == "api" else 1))
        best = findings[0]
        title = best.get("title") or ""
        if not title:
            match = re.search(r"<title[^>]*>(.*?)</title>", page_text, re.I | re.S)
            if match:
                title = re.sub(r"\s+", " ", html_mod.unescape(match.group(1))).strip()[:200]
        recipe = _build_recipe(
            sample_url=url,
            final_url=page_final,
            source=best["source"],
            kind=best["kind"],
            api_url_template=best.get("api_url_template"),
            extract_type=best["extract_type"],
            extract_path=best.get("extract_path") or [],
            title=title,
            title_path=best.get("title_path") or [],
            content_type=best.get("content_type", ""),
            extension=best.get("extension", ""),
        )
        report["recipe"] = recipe
        if save:
            saved_path = recipes_mod.save_recipe(recipe, recipe_dir)
            report["recipe_path"] = str(saved_path)
    return report
