"""TLS 指纹 HTTP 客户端: curl_cffi (BoringSSL) 与自编译 tls_client.exe 双后端。

公开 API:
- ``fetch(url, ...)`` / ``download(url, path, ...)``: 一次性请求。
- ``Session(...)``: 复用连接的客户端 (curl_cffi 后端会保持连接池)。
- ``Response`` / ``TlsClientError`` / ``available`` / ``format_cookies``。

设计约束:
- 失败时抛 ``TlsClientError``; ``backend="auto"`` 会在 curl_cffi 失败后回退 exe。
- ``download`` 先写 ``.<name>.part`` 再 ``os.replace``, 失败不会留下半截文件。
- 重试由 ``_run`` 统一处理: 只重试网络类错误与 429/5xx, 指数退避。
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Mapping, Sequence

try:  # 作为包导入 (stealth.tls_fetch)
    from .profiles import (
        DEFAULT_PROFILE,
        KNOWN_PROFILES,
        connect_timeout as _connect_timeout,
        profile_headers,
        resolve_impersonate,
    )
except ImportError:  # 直接运行 stealth/tls_fetch.py
    from profiles import (  # type: ignore[no-redef]
        DEFAULT_PROFILE,
        KNOWN_PROFILES,
        connect_timeout as _connect_timeout,
        profile_headers,
        resolve_impersonate,
    )

__all__ = [
    "Response",
    "Session",
    "TlsClientError",
    "available",
    "download",
    "fetch",
    "format_cookies",
]

_MSYS_BIN = Path(r"C:\msys64\ucrt64\bin")
_DEFAULT_EXE = Path(__file__).resolve().with_name("tls_client.exe")

DEFAULT_RETRY_STATUSES = (429, 500, 502, 503, 504)
_MAX_BACKOFF = 8.0

_HTTP_VERSION_NAMES = {
    1: "http/1.0",
    2: "http/1.1",
    3: "h2",
    30: "h3",
    31: "h3",
}
_ALPN_NAMES = {3: "h2", 30: "h3", 31: "h3"}

# 重复出现的头一般用 ", " 合并, 但 Set-Cookie 用 ", " 合并会破坏 Expires 里的逗号。
_NEWLINE_JOIN = {"set-cookie"}

# exe 后端的错误文本里出现这些词才认为值得重试。
_NETWORK_HINTS = (
    "timeout",
    "timed out",
    "connection",
    "connect",
    "resolve",
    "could not",
    "name or service",
    "ssl",
    "tls",
    "handshake",
    "recv",
    "send",
    "broken pipe",
    "reset",
    "network",
    "proxy",
)


class TlsClientError(RuntimeError):
    """TLS 客户端执行失败 (网络、证书或 exe 返回非 0)。"""

    def __init__(self, message: str, *, returncode: int = 2, stderr: str = "") -> None:
        super().__init__(message)
        self.returncode = returncode
        self.stderr = stderr


@dataclass
class Response:
    status: int
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    url: str = ""
    meta: dict[str, str] = field(default_factory=dict)
    stderr: str = ""
    # 未合并的原始头: 小写名 -> 值列表 (Set-Cookie 可能有多条)。
    headers_multi: dict[str, list[str]] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def header_values(self, name: str) -> list[str]:
        key = name.lower()
        return list(self.headers_multi.get(key) or ())

    @property
    def cookies(self) -> list[str]:
        """所有 Set-Cookie 原始值 (按响应顺序)。"""
        return self.header_values("set-cookie")

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "")

    @property
    def charset(self) -> str:
        for part in self.content_type.split(";")[1:]:
            key, _, value = part.partition("=")
            if key.strip().lower() == "charset":
                return value.strip().strip('"') or "utf-8"
        return "utf-8"

    @property
    def text(self) -> str:
        return self.body.decode(self.charset, errors="replace")

    def json(self):
        # 有些接口返回带 UTF-8 BOM 的 JSON, json.loads 默认不接受。
        return json.loads(self.text.lstrip("\ufeff"))


# --------------------------------------------------------------------------- 工具


def exe_path() -> Path:
    override = os.environ.get("TLS_CLIENT_EXE")
    return Path(override) if override else _DEFAULT_EXE


def _env() -> dict[str, str]:
    env = dict(os.environ)
    if _MSYS_BIN.is_dir():
        env["PATH"] = str(_MSYS_BIN) + os.pathsep + env.get("PATH", "")
    return env


def _exe_available() -> bool:
    path = exe_path()
    if not path.is_file():
        return False
    try:
        proc = subprocess.run(
            [str(path), "--help"],
            capture_output=True,
            timeout=15,
            env=_env(),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def _curl_cffi_requests():
    try:
        from curl_cffi import requests as creq  # noqa: WPS433
    except Exception:  # noqa: BLE001
        return None
    return creq


def curl_cffi_available() -> bool:
    return _curl_cffi_requests() is not None


def _pick_backend(backend: str) -> str:
    value = (backend or "auto").strip().lower()
    if value == "auto":
        return "curl_cffi" if curl_cffi_available() else "exe"
    if value not in ("curl_cffi", "exe"):
        raise ValueError(f"未知 backend: {backend!r}")
    return value


def available(backend: str = "auto") -> bool:
    try:
        chosen = _pick_backend(backend)
    except ValueError:
        return False
    return curl_cffi_available() if chosen == "curl_cffi" else _exe_available()


def format_cookies(cookies: Mapping[str, str] | str | None) -> str | None:
    """Mapping / 字符串统一转成 Cookie 头。"""
    if not cookies:
        return None
    if isinstance(cookies, str):
        return cookies or None
    return "; ".join(f"{key}={value}" for key, value in cookies.items() if key) or None


def _cookie_header(cookie: Mapping[str, str] | str | None) -> str | None:
    return format_cookies(cookie)


def _cookie_map(cookie: Mapping[str, str] | str | None) -> dict[str, str]:
    """把 Mapping / Cookie 头字符串转成 {name: value}, 便于合并 Set-Cookie。"""
    if not cookie:
        return {}
    if isinstance(cookie, Mapping):
        return {str(key): str(value) for key, value in cookie.items() if key}
    jar: dict[str, str] = {}
    for part in str(cookie).split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name:
            jar[name] = value
    return jar


def _merge_set_cookie(cookie: Mapping[str, str] | str | None, values: Sequence[str]) -> dict[str, str]:
    """把响应的 Set-Cookie 原始值合并进现有 Cookie。"""
    jar = _cookie_map(cookie)
    for raw in values:
        first = str(raw).split(";", 1)[0].strip()
        name, sep, value = first.partition("=")
        if sep and name.strip():
            jar[name.strip()] = value.strip()
    return jar


def _last_header_block(raw: str) -> str:
    """只保留最后一个响应块 (去掉 100-continue / 重定向留下的中间头)。"""
    lines = raw.splitlines(keepends=True)
    start = 0
    for index, line in enumerate(lines):
        if line.startswith("HTTP/"):
            start = index
    return "".join(lines[start:])


def _parse_header_pairs(raw: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for line in _last_header_block(raw).splitlines():
        if not line.strip() or line.startswith("HTTP/"):
            continue
        if line[0] in " \t" and pairs:  # obs-fold
            key, value = pairs[-1]
            pairs[-1] = (key, value + " " + line.strip())
            continue
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().lower()
        if not key:
            continue
        pairs.append((key, value.strip()))
    return pairs


def _merge_header_pairs(pairs: Sequence[tuple[str, str]]) -> dict[str, list[str]]:
    merged: dict[str, list[str]] = {}
    for key, value in pairs:
        merged.setdefault(key, []).append(value)
    return merged


def _headers_dict(multi: Mapping[str, Sequence[str]]) -> dict[str, str]:
    result: dict[str, str] = {}
    for key, values in multi.items():
        separator = "\n" if key in _NEWLINE_JOIN else ", "
        result[key] = separator.join(values)
    return result


def _parse_headers(raw: str) -> dict[str, str]:
    """兼容旧接口: 返回合并后的头。Set-Cookie 用换行合并。"""
    return _headers_dict(_merge_header_pairs(_parse_header_pairs(raw)))


def _parse_meta(raw: str) -> dict[str, str]:
    meta: dict[str, str] = {}
    for line in raw.splitlines():
        key, sep, value = line.partition("=")
        if sep:
            meta[key.strip()] = value
    return meta


def _http_version_name(value) -> str:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return str(value or "?")
    return _HTTP_VERSION_NAMES.get(number, f"http/?({number})")


def _backoff_seconds(attempt: int) -> float:
    return min(_MAX_BACKOFF, 0.5 * (2 ** attempt))


def _sleep_backoff(attempt: int) -> None:
    time.sleep(_backoff_seconds(attempt))


def _retryable_error(exc: TlsClientError) -> bool:
    text = f"{exc} {exc.stderr}".lower()
    return any(hint in text for hint in _NETWORK_HINTS)


# ------------------------------------------------------------------- curl_cffi


try:
    from crawler.headers import merge_headers as _merge_headers_ci
except ImportError:  # pragma: no cover - 直接在 stealth/ 目录运行时保留本地实现

    def _merge_headers_ci(*mappings: dict[str, str] | None) -> dict[str, str]:
        """大小写不敏感地合并请求头, 同名后者覆盖前者且不保留重复 key。"""
        merged: dict[str, str] = {}
        canonical: dict[str, str] = {}
        for mapping in mappings:
            if not mapping:
                continue
            for key, value in mapping.items():
                lower = str(key).lower()
                old = canonical.get(lower)
                if old is not None and old != key:
                    merged.pop(old, None)
                merged[key] = value
                canonical[lower] = key
        return merged


def _curl_cffi_kwargs(
    *,
    headers: dict[str, str] | None,
    timeout: float,
    connect_timeout: float | None,
    profile: str,
    impersonate: str | None,
    proxy: str | None,
    insecure: bool,
    http1: bool,
    no_compress: bool,
    data,
) -> dict:
    kwargs: dict = {
        "headers": dict(headers or {}),
        "timeout": (_connect_timeout(timeout, connect_timeout), float(timeout)),
        "verify": not insecure,
        "allow_redirects": True,
        "impersonate": resolve_impersonate(profile, impersonate),
    }
    if proxy:
        kwargs["proxies"] = {"http": proxy, "https": proxy}
    if http1:
        kwargs["http_version"] = "v1.1"
    if no_compress:
        kwargs["accept_encoding"] = None
    if data is not None:
        kwargs["data"] = data
    return kwargs


def _curl_response_header_pairs(headers) -> list[tuple[str, str]]:
    """提取 curl_cffi 响应头, 保留多条 Set-Cookie (兼容普通 dict 替身)。"""
    if headers is None:
        return []
    pairs: list[tuple[str, str]] = []
    multi_items = getattr(headers, "multi_items", None)
    if callable(multi_items):
        try:
            items = list(multi_items())
        except Exception:  # noqa: BLE001
            items = []
        if items:
            for key, value in items:
                pairs.append((str(key).lower(), str(value)))
            return pairs
    try:
        items = list(headers.items())
    except Exception:  # noqa: BLE001
        return []
    for key, value in items:
        lower = str(key).lower()
        values = list(value) if isinstance(value, (list, tuple)) else [value]
        if lower == "set-cookie":
            for method_name in ("get_list", "get_all"):
                getter = getattr(headers, method_name, None)
                if callable(getter):
                    try:
                        listed = getter(key) or getter("set-cookie")
                    except Exception:  # noqa: BLE001
                        listed = None
                    if listed:
                        values = list(listed)
                        break
        for item in values:
            pairs.append((lower, str(item)))
    return pairs


def _run_curl_cffi(
    url: str,
    *,
    out_path: Path | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
    connect_timeout: float | None = None,
    profile: str = DEFAULT_PROFILE,
    impersonate: str | None = None,
    proxy: str | None = None,
    insecure: bool = False,
    http1: bool = False,
    no_compress: bool = False,
    data=None,
    client: Callable[..., object] | None = None,
) -> Response:
    if client is None:
        creq = _curl_cffi_requests()
        if creq is None:
            raise TlsClientError("curl_cffi 未安装")
        request = creq.request
    else:
        request = client.request

    try:
        resp = request(
            "POST" if data is not None else "GET",
            url,
            stream=out_path is not None,
            **_curl_cffi_kwargs(
                headers=headers,
                timeout=timeout,
                connect_timeout=connect_timeout,
                profile=profile,
                impersonate=impersonate,
                proxy=proxy,
                insecure=insecure,
                http1=http1,
                no_compress=no_compress,
                data=data,
            ),
        )
    except Exception as exc:  # noqa: BLE001
        raise TlsClientError(f"curl_cffi 请求失败: {exc}") from exc

    multi = _merge_header_pairs(_curl_response_header_pairs(resp.headers))
    http_version = getattr(resp, "http_version", None)
    version_name = _http_version_name(http_version)
    content_type = (multi.get("content-type") or [""])[0]

    written = 0
    if out_path is None:
        body = bytes(resp.content or b"")
        written = len(body)
    else:
        body = b""
        try:
            with open(out_path, "wb") as handle:
                for chunk in resp.iter_content(65536):
                    if chunk:
                        handle.write(chunk)
                        written += len(chunk)
        except Exception as exc:  # noqa: BLE001
            raise TlsClientError(f"curl_cffi 下载失败: {exc}") from exc

    return Response(
        status=int(getattr(resp, "status_code", 0) or 0),
        headers=_headers_dict(multi),
        headers_multi=multi,
        body=body,
        url=str(getattr(resp, "url", "") or url),
        meta={
            "status": str(getattr(resp, "status_code", 0) or 0),
            "url": str(getattr(resp, "url", "") or url),
            "content_type": content_type,
            "http_version": version_name,
            "tls": "curl_cffi",
            "cipher": "",
            "alpn": _ALPN_NAMES.get(http_version, "") if isinstance(http_version, int) else "",
            "bytes": str(written),
        },
    )


# ------------------------------------------------------------------------- exe


def _run_exe(
    url: str,
    *,
    out_path: Path | None = None,
    headers: dict[str, str] | None = None,
    ua: str | None = None,
    referer: str | None = None,
    cookie: str | None = None,
    data=None,
    timeout: float = 30.0,
    connect_timeout: float | None = None,
    retries: int = 0,
    profile: str = DEFAULT_PROFILE,
    http1: bool = False,
    proxy: str | None = None,
    insecure: bool = False,
    no_compress: bool = False,
) -> Response:
    path = exe_path()
    if not path.is_file():
        raise TlsClientError(f"找不到 tls_client.exe: {path}")

    with tempfile.TemporaryDirectory(prefix="tls_client_") as tmp:
        header_file = Path(tmp) / "headers.txt"
        meta_file = Path(tmp) / "meta.txt"
        cmd = [
            str(path),
            "-q",
            "-D",
            str(header_file),
            "--meta",
            str(meta_file),
            "--profile",
            profile,
            "--timeout",
            str(int(timeout)),
            "--connect-timeout",
            str(int(_connect_timeout(timeout, connect_timeout))),
        ]
        if out_path is not None:
            cmd[1:1] = ["-o", str(out_path)]
        if retries > 0:
            cmd.extend(["--retry", str(int(retries))])
        for key, value in (headers or {}).items():
            cmd.extend(["-H", f"{key}: {value}"])
        if ua:
            cmd.extend(["--ua", ua])
        if referer:
            cmd.extend(["--referer", referer])
        if cookie:
            cmd.extend(["--cookie", cookie])
        if data is not None:
            cmd.extend(["--data", data])
        if proxy:
            cmd.extend(["--proxy", proxy])
        if http1:
            cmd.append("--http1")
        if insecure:
            cmd.append("--insecure")
        if no_compress:
            cmd.append("--no-compress")
        cmd.append(url)

        waited = timeout * (retries + 1) + 15
        try:
            proc = subprocess.run(
                cmd, capture_output=True, timeout=waited, env=_env()
            )
        except subprocess.TimeoutExpired as exc:
            raise TlsClientError(f"tls_client.exe 超时 ({waited:.0f}s)") from exc
        except OSError as exc:
            raise TlsClientError(f"无法运行 tls_client.exe: {exc}") from exc

        stderr = proc.stderr.decode("utf-8", errors="replace") if proc.stderr else ""
        # returncode 1 是 exe 对 HTTP status >= 400 的正常返回, 响应头/状态仍完整;
        # 其它非 0/1 才是崩溃, 不能当成 status=0 的成功响应。
        if proc.returncode not in (0, 1):
            detail = stderr.strip()
            if proc.returncode == 2:
                message = detail or "tls_client.exe 请求失败"
            else:
                message = f"tls_client.exe 异常退出 (code {proc.returncode})"
                if detail:
                    message += f": {detail}"
            raise TlsClientError(
                message,
                returncode=proc.returncode,
                stderr=stderr,
            )

        header_raw = header_file.read_text(encoding="utf-8", errors="replace") if header_file.is_file() else ""
        meta = _parse_meta(meta_file.read_text(encoding="utf-8", errors="replace")) if meta_file.is_file() else {}
        if "http_version" in meta:
            meta["http_version"] = _http_version_name(meta["http_version"])
        multi = _merge_header_pairs(_parse_header_pairs(header_raw))
        status = int(meta.get("status") or 0)

    body = b""
    if out_path is None:
        # 无 -o 时正文在 stdout; 这里给 stdout 模式提供兼容 (fetch 走临时文件)。
        body = b""
    return Response(
        status=status,
        headers=_headers_dict(multi),
        headers_multi=multi,
        body=body,
        url=meta.get("url", url),
        meta=meta,
        stderr=stderr,
    )


def _run_exe_capture(url: str, **kwargs) -> Response:
    """需要正文时先落临时文件再读回, 避免依赖 stdout 编码。"""
    with tempfile.TemporaryDirectory(prefix="tls_client_") as tmp:
        body_path = Path(tmp) / "body.bin"
        resp = _run_exe(url, out_path=body_path, **kwargs)
        resp.body = body_path.read_bytes() if body_path.is_file() else b""
        if resp.meta.get("bytes") is None:
            resp.meta["bytes"] = str(len(resp.body))
        return resp


# ------------------------------------------------------------------------- 入口


def _write_atomic(path, fetch_to: Callable[[Path], Response]) -> Response:
    out_path = Path(path).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(f".{out_path.name}.part")
    tmp_path.unlink(missing_ok=True)
    try:
        resp = fetch_to(tmp_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    # 4xx/5xx 是错误页, 不能覆盖/落盘成目标文件; 调用方按返回的 status 判断失败
    if resp.status >= 400:
        tmp_path.unlink(missing_ok=True)
        return resp
    os.replace(tmp_path, out_path)
    return resp


def _run(
    url: str,
    *,
    backend: str = "auto",
    out_path: Path | None = None,
    headers: dict[str, str] | None = None,
    ua: str | None = None,
    referer: str | None = None,
    cookie: Mapping[str, str] | str | None = None,
    data=None,
    timeout: float = 30.0,
    connect_timeout: float | None = None,
    retries: int = 0,
    profile: str = DEFAULT_PROFILE,
    http1: bool = False,
    proxy: str | None = None,
    insecure: bool = False,
    no_compress: bool = False,
    impersonate: str | None = None,
    retry_statuses: Sequence[int] | None = None,
    client=None,
) -> Response:
    chosen = _pick_backend(backend)
    requested = str(backend or "auto").strip().lower()
    statuses = DEFAULT_RETRY_STATUSES if retry_statuses is None else tuple(retry_statuses)
    attempts = max(0, int(retries))
    cookie_header = _cookie_header(cookie)
    merged_headers = _merge_headers_ci(headers)
    if cookie_header and not any(k.lower() == "cookie" for k in merged_headers):
        merged_headers["Cookie"] = cookie_header
    if ua and not any(k.lower() == "user-agent" for k in merged_headers):
        merged_headers["User-Agent"] = ua
    if referer and not any(k.lower() == "referer" for k in merged_headers):
        merged_headers["Referer"] = referer

    last_error: TlsClientError | None = None
    attempt = 0
    switched = False
    while attempt <= attempts:
        try:
            if chosen == "curl_cffi":
                resp = _run_curl_cffi(
                    url,
                    out_path=out_path,
                    headers=merged_headers,
                    timeout=timeout,
                    connect_timeout=connect_timeout,
                    profile=profile,
                    impersonate=impersonate,
                    proxy=proxy,
                    insecure=insecure,
                    http1=http1,
                    no_compress=no_compress,
                    data=data,
                    client=client,
                )
            else:
                remaining_retries = max(0, attempts - attempt)
                if out_path is None:
                    resp = _run_exe_capture(
                        url,
                        headers=merged_headers,
                        data=data,
                        timeout=timeout,
                        connect_timeout=connect_timeout,
                        retries=remaining_retries,
                        profile=profile,
                        http1=http1,
                        proxy=proxy,
                        insecure=insecure,
                        no_compress=no_compress,
                    )
                else:
                    resp = _run_exe(
                        url,
                        out_path=out_path,
                        headers=merged_headers,
                        data=data,
                        timeout=timeout,
                        connect_timeout=connect_timeout,
                        retries=remaining_retries,
                        profile=profile,
                        http1=http1,
                        proxy=proxy,
                        insecure=insecure,
                        no_compress=no_compress,
                    )
        except TlsClientError as exc:
            last_error = exc
            # curl_cffi 失败时切到 exe 属于换后端, 不消耗重试次数
            if chosen == "curl_cffi" and requested == "auto" and not switched and _exe_available():
                chosen = "exe"
                switched = True
                continue
            if attempt >= attempts or not _retryable_error(exc):
                raise
            _sleep_backoff(attempt)
            attempt += 1
            continue

        if resp.status in statuses and attempt < attempts:
            _sleep_backoff(attempt)
            attempt += 1
            continue
        return resp

    if last_error is not None:
        raise last_error
    raise TlsClientError("请求失败 (未知原因)")


def fetch(
    url: str,
    *,
    backend: str = "auto",
    headers: dict[str, str] | None = None,
    ua: str | None = None,
    referer: str | None = None,
    cookie: Mapping[str, str] | str | None = None,
    data=None,
    timeout: float = 30.0,
    connect_timeout: float | None = None,
    retries: int = 0,
    profile: str = DEFAULT_PROFILE,
    http1: bool = False,
    proxy: str | None = None,
    insecure: bool = False,
    no_compress: bool = False,
    impersonate: str | None = None,
    retry_statuses: Sequence[int] | None = None,
) -> Response:
    return _run(
        url,
        backend=backend,
        headers=headers,
        ua=ua,
        referer=referer,
        cookie=cookie,
        data=data,
        timeout=timeout,
        connect_timeout=connect_timeout,
        retries=retries,
        profile=profile,
        http1=http1,
        proxy=proxy,
        insecure=insecure,
        no_compress=no_compress,
        impersonate=impersonate,
        retry_statuses=retry_statuses,
    )


def download(url: str, path, **kwargs) -> Response:
    return _write_atomic(path, lambda target: _run(url, out_path=target, **kwargs))


class Session:
    """复用连接的客户端。

    curl_cffi 后端会保持连接池 (跨请求复用 TCP/TLS); exe 后端每次仍是独立进程。
    """

    def __init__(
        self,
        *,
        backend: str = "auto",
        profile: str = DEFAULT_PROFILE,
        impersonate: str | None = None,
        headers: dict[str, str] | None = None,
        ua: str | None = None,
        referer: str | None = None,
        cookie: Mapping[str, str] | str | None = None,
        proxy: str | None = None,
        insecure: bool = False,
        timeout: float = 30.0,
        connect_timeout: float | None = None,
        retries: int = 0,
        http1: bool = False,
        no_compress: bool = False,
        retry_statuses: Sequence[int] | None = None,
    ) -> None:
        if profile not in KNOWN_PROFILES:
            raise ValueError(f"未知 profile: {profile!r}")
        self.backend = backend
        self.profile = profile
        self.impersonate = impersonate
        self.headers = dict(headers or {})
        self.ua = ua
        self.referer = referer
        self.cookie = cookie
        self.proxy = proxy
        self.insecure = insecure
        self.timeout = timeout
        self.connect_timeout = connect_timeout
        self.retries = retries
        self.http1 = http1
        self.no_compress = no_compress
        self.retry_statuses = retry_statuses
        self._client = None
        self._lock = threading.Lock()

    def _curl_client(self):
        if self._client is None:
            creq = _curl_cffi_requests()
            if creq is None:
                return None
            with self._lock:
                if self._client is None:
                    self._client = creq.Session()
        return self._client

    def close(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass

    def __enter__(self) -> "Session":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def _call(self, url: str, *, out_path: Path | None, overrides: dict) -> Response:
        kwargs = {
            "backend": self.backend,
            "headers": _merge_headers_ci(self.headers),
            "ua": self.ua,
            "referer": self.referer,
            "cookie": self.cookie,
            "timeout": self.timeout,
            "connect_timeout": self.connect_timeout,
            "retries": self.retries,
            "profile": self.profile,
            "http1": self.http1,
            "proxy": self.proxy,
            "insecure": self.insecure,
            "no_compress": self.no_compress,
            "impersonate": self.impersonate,
            "retry_statuses": self.retry_statuses,
        }
        extra_headers = overrides.pop("headers", None)
        if extra_headers:
            kwargs["headers"] = _merge_headers_ci(kwargs["headers"], extra_headers)
        kwargs.update(overrides)
        chosen = _pick_backend(kwargs["backend"])
        client = self._curl_client() if chosen == "curl_cffi" else None
        if self.cookie and not overrides.get("cookie"):
            # 显式带上已累积的 Cookie, curl/exe 后端行为一致
            kwargs["cookie"] = self.cookie
        resp = _run(url, out_path=out_path, client=client, **kwargs)
        if resp.cookies:
            # 手动吸收 Set-Cookie, 让后续请求能复用 (例如抖音的 ttwid); exe 与 curl 后端一致
            self.cookie = _merge_set_cookie(self.cookie, resp.cookies)
        return resp

    def fetch(self, url: str, **kwargs) -> Response:
        return self._call(url, out_path=None, overrides=dict(kwargs))

    def download(self, url: str, path, **kwargs) -> Response:
        overrides = dict(kwargs)
        return _write_atomic(
            path, lambda target: self._call(url, out_path=target, overrides=overrides)
        )
