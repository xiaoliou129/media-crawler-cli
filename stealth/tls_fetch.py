"""请求封装: 优先用 curl_cffi 模拟真实 Chrome 指纹, 回退到 tls_client.exe。

- `curl_cffi` 使用 BoringSSL, 能发出与 Chrome 一致的 GREASE、扩展顺序和
  HTTP/2 设置, JA3/JA4 基本就是 Chrome 本尊, 适合过主流站点的 TLS 风控。
- `tls_client.exe` 是 msys2 g++ 编译的独立客户端, 不依赖第三方 Python 包,
  但 OpenSSL 发不了 GREASE, 指纹只能"接近" Chrome。

默认 `backend="auto"`: 装了 curl_cffi 就用它, 否则用 exe。
也可以用 `backend="exe"` / `backend="curl_cffi"` 强制指定。
"""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

__all__ = [
    "Response",
    "TlsClientError",
    "available",
    "download",
    "fetch",
    "format_cookies",
]

_MSYS_BIN = Path(r"C:\msys64\ucrt64\bin")
_DEFAULT_EXE = Path(__file__).resolve().with_name("tls_client.exe")

# curl_cffi 的 "chrome" 会解析成最新版 (146), 部分站点 (如 B 站) 会因此返回风控灰页;
# 固定用 chrome136 更稳, 实测 B 站返回完整首页。
_IMPERSONATE = {
    "chrome": "chrome136",
    "firefox": "firefox135",
    "safari": "safari184",
}


class TlsClientError(RuntimeError):
    """tls_client 网络/TLS 失败 (退出码 2)。"""

    def __init__(self, message: str, *, returncode: int = 2, stderr: str = ""):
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

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "")

    @property
    def charset(self) -> str:
        lowered = self.content_type.lower()
        marker = "charset="
        if marker in lowered:
            value = lowered.split(marker, 1)[1].split(";", 1)[0].strip().strip('"\'')
            if value:
                return value
        return "utf-8"

    @property
    def text(self) -> str:
        return self.body.decode(self.charset, errors="replace")

    def json(self):
        return json.loads(self.text)


def exe_path() -> Path:
    override = os.environ.get("TLS_CLIENT_EXE")
    return Path(override) if override else _DEFAULT_EXE


def _env() -> dict[str, str]:
    env = dict(os.environ)
    if _MSYS_BIN.is_dir():
        env["PATH"] = str(_MSYS_BIN) + os.pathsep + env.get("PATH", "")
    return env


def _exe_available() -> bool:
    """tls_client.exe 是否存在且能启动。"""
    exe = exe_path()
    if not exe.is_file():
        return False
    try:
        proc = subprocess.run(
            [str(exe), "--help"], capture_output=True, timeout=10, env=_env()
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def available(backend: str = "auto") -> bool:
    """指定后端是否可用。auto 表示 exe 或 curl_cffi 任一可用。"""
    if backend == "curl_cffi":
        return curl_cffi_available()
    if backend == "exe":
        return _exe_available()
    return curl_cffi_available() or _exe_available()


def format_cookies(cookies: Mapping[str, str]) -> str:
    """把 {name: value} 拼成 Cookie 请求头。"""
    return "; ".join(f"{name}={value}" for name, value in cookies.items() if name)


def _parse_headers(raw: str) -> dict[str, str]:
    headers: dict[str, str] = {}
    last_key = ""
    for line in raw.splitlines():
        if not line.strip() or line.startswith("HTTP/"):
            continue
        if line[0] in " \t" and last_key:
            headers[last_key] = headers[last_key] + " " + line.strip()
            continue
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().lower()
        value = value.strip()
        if not key:
            continue
        headers[key] = f"{headers[key]}, {value}" if key in headers else value
        last_key = key
    return headers


def _parse_meta(raw: str) -> dict[str, str]:
    meta: dict[str, str] = {}
    for line in raw.splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            meta[key.strip()] = value.strip()
    return meta


def _curl_cffi_requests():
    """返回 curl_cffi.requests 模块, 没装则返回 None。"""
    try:
        from curl_cffi import requests as creq
    except ImportError:
        return None
    return creq


def curl_cffi_available() -> bool:
    return _curl_cffi_requests() is not None


def _pick_backend(backend: str) -> str:
    if backend == "auto":
        return "curl_cffi" if curl_cffi_available() else "exe"
    if backend not in ("exe", "curl_cffi"):
        raise ValueError(f"未知 backend: {backend} (可选 auto/exe/curl_cffi)")
    return backend


def _http_version_name(value) -> str:
    return {2: "http/1.1", 3: "h2", 30: "h3"}.get(value, str(value) if value else "")


def _run_curl_cffi(
    url: str,
    *,
    out_path: Path | None,
    headers: Mapping[str, str] | None,
    ua: str | None,
    referer: str | None,
    cookie: str | None,
    data: str | None,
    timeout: float,
    retries: int,
    profile: str,
    proxy: str | None,
    insecure: bool,
    impersonate: str | None = None,
) -> Response:
    creq = _curl_cffi_requests()
    if creq is None:
        raise TlsClientError("curl_cffi 未安装, 请 pip install curl_cffi 或改用 backend='exe'")

    if not impersonate:
        impersonate = _IMPERSONATE.get(profile, "chrome136")
    req_headers = dict(headers or {})
    if ua:
        req_headers.setdefault("User-Agent", ua)
    if referer:
        req_headers.setdefault("Referer", referer)
    if cookie:
        req_headers.setdefault("Cookie", cookie)
    method = "POST" if data is not None else "GET"

    kwargs = {
        "impersonate": impersonate,
        "timeout": timeout,
        "verify": not insecure,
        "allow_redirects": True,
    }
    if proxy:
        kwargs["proxies"] = {"http": proxy, "https": proxy}

    written = 0
    body = b""
    resp = None
    last_exc: Exception | None = None
    for attempt in range(int(retries) + 1):
        try:
            if out_path is None:
                resp = creq.request(method, url, headers=req_headers or None, data=data, **kwargs)
                body = resp.content or b""
            else:
                resp = creq.request(
                    method, url, headers=req_headers or None, data=data, stream=True, **kwargs
                )
                with open(out_path, "wb") as fh:
                    for chunk in resp.iter_content(65536):
                        if chunk:
                            fh.write(chunk)
                            written += len(chunk)
            break
        except Exception as exc:  # curl_cffi 的异常类型随版本变化, 统一包装
            last_exc = exc
            if attempt >= int(retries):
                raise TlsClientError(f"curl_cffi 请求失败: {exc}") from exc

    if resp is None:
        raise TlsClientError(f"curl_cffi 请求失败: {last_exc}")

    headers_map = {str(k).lower(): str(v) for k, v in resp.headers.items()}
    http_version = getattr(resp, "http_version", None)
    size = written if out_path is not None else len(body)
    meta = {
        "status": str(resp.status_code),
        "url": str(getattr(resp, "url", "") or url),
        "content_type": headers_map.get("content-type", ""),
        "http_version": _http_version_name(http_version),
        "tls": "curl_cffi",
        "cipher": "",
        "alpn": {3: "h2", 30: "h3"}.get(http_version, ""),
        "bytes": str(size),
    }
    return Response(
        status=int(resp.status_code),
        headers=headers_map,
        body=body,
        url=meta["url"],
        meta=meta,
    )


def _run_exe(
    url: str,
    *,
    out_path: Path | None = None,
    headers: Mapping[str, str] | None = None,
    ua: str | None = None,
    referer: str | None = None,
    cookie: str | None = None,
    data: str | None = None,
    timeout: float = 30,
    connect_timeout: float | None = None,
    retries: int = 0,
    profile: str = "chrome",
    http1: bool = False,
    proxy: str | None = None,
    insecure: bool = False,
    no_compress: bool = False,
) -> Response:
    exe = exe_path()
    if not exe.is_file():
        raise TlsClientError(f"找不到 {exe}, 请先运行 build.bat 编译。")

    with tempfile.TemporaryDirectory(prefix="tls_client_") as tmp:
        tmp_dir = Path(tmp)
        body_file = out_path or (tmp_dir / "body.bin")
        header_file = tmp_dir / "headers.txt"
        meta_file = tmp_dir / "meta.txt"

        cmd = [
            str(exe),
            "-q",
            "-o",
            str(body_file),
            "-D",
            str(header_file),
            "--meta",
            str(meta_file),
            "--profile",
            profile,
            "--timeout",
            str(max(1, int(timeout))),
        ]
        if connect_timeout:
            cmd += ["--connect-timeout", str(max(1, int(connect_timeout)))]
        if retries > 0:
            cmd += ["--retry", str(int(retries))]
        if headers:
            for key, value in headers.items():
                cmd += ["-H", f"{key}: {value}"]
        if ua:
            cmd += ["--ua", ua]
        if referer:
            cmd += ["--referer", referer]
        if cookie:
            cmd += ["--cookie", cookie]
        if data is not None:
            cmd += ["--data", data]
        if proxy:
            cmd += ["--proxy", proxy]
        if http1:
            cmd.append("--http1")
        if insecure:
            cmd.append("--insecure")
        if no_compress:
            cmd.append("--no-compress")
        cmd.append(url)

        try:
            # --retry 会让 exe 最多跑 (retries + 1) 轮, 每轮都可能用满 timeout
            proc = subprocess.run(
                cmd,
                capture_output=True,
                timeout=timeout * (int(retries) + 1) + 15,
                env=_env(),
            )
        except subprocess.TimeoutExpired as exc:
            raise TlsClientError(f"请求超时: {url}") from exc
        except OSError as exc:
            raise TlsClientError(f"无法启动 tls_client: {exc}") from exc

        stderr = proc.stderr.decode("utf-8", errors="replace")
        if proc.returncode == 2:
            raise TlsClientError(stderr.strip() or "tls_client 请求失败", stderr=stderr)

        raw_headers = ""
        if header_file.is_file():
            raw_headers = header_file.read_text(encoding="utf-8", errors="replace")
        meta: dict[str, str] = {}
        if meta_file.is_file():
            meta = _parse_meta(meta_file.read_text(encoding="utf-8", errors="replace"))

        body = b""
        if out_path is None and body_file.is_file():
            body = body_file.read_bytes()

        status = int(meta.get("status", "0") or 0)
        return Response(
            status=status,
            headers=_parse_headers(raw_headers),
            body=body,
            url=meta.get("url", url),
            meta=meta,
            stderr=stderr,
        )


def _run(
    url: str,
    *,
    backend: str = "auto",
    out_path: Path | None = None,
    headers: Mapping[str, str] | None = None,
    ua: str | None = None,
    referer: str | None = None,
    cookie: str | None = None,
    data: str | None = None,
    timeout: float = 30,
    connect_timeout: float | None = None,
    retries: int = 0,
    profile: str = "chrome",
    http1: bool = False,
    proxy: str | None = None,
    insecure: bool = False,
    no_compress: bool = False,
    impersonate: str | None = None,
) -> Response:
    chosen = _pick_backend(backend)
    if chosen == "curl_cffi":
        try:
            return _run_curl_cffi(
                url,
                out_path=out_path,
                headers=headers,
                ua=ua,
                referer=referer,
                cookie=cookie,
                data=data,
                timeout=timeout,
                retries=retries,
                profile=profile,
                proxy=proxy,
                insecure=insecure,
                impersonate=impersonate,
            )
        except TlsClientError:
            # auto 模式下 curl_cffi 失败 (如版本不匹配/网络异常) 再试独立 exe
            if backend != "auto" or not _exe_available():
                raise
    return _run_exe(
        url,
        out_path=out_path,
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
    )


def fetch(
    url: str,
    *,
    backend: str = "auto",
    headers: Mapping[str, str] | None = None,
    ua: str | None = None,
    referer: str | None = None,
    cookie: str | None = None,
    data: str | None = None,
    timeout: float = 30,
    connect_timeout: float | None = None,
    retries: int = 0,
    profile: str = "chrome",
    http1: bool = False,
    proxy: str | None = None,
    insecure: bool = False,
    no_compress: bool = False,
    impersonate: str | None = None,
) -> Response:
    """请求 URL 并把正文读进内存。HTTP >= 400 不抛异常, 看 ``Response.status``。"""
    return _run(
        url,
        backend=backend,
        out_path=None,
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
    )


def download(url: str, path: str | Path, **kwargs) -> Response:
    """把响应正文直接流式写入 path (适合图片/视频等大文件)。"""
    # 转成绝对路径, 避免以后给 _run 加 cwd 时相对路径落到错误位置
    out_path = Path(path).expanduser().resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    return _run(url, out_path=out_path, **kwargs)
