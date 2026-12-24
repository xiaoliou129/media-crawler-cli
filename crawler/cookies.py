"""Cookie: JSON -> Netscape 转换、Cookie 字符串/文件解析。"""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from . import core


def log(msg: str) -> None:
    """转发到 core.log, 便于统一打补丁。"""
    core.log(msg)

__all__ = [
    "normalize_cookie_file",
    "cookie_domains",
    "_parse_cookie_string",
    "load_cookie_dict",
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


