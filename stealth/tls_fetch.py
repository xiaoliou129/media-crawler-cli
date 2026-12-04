"""调用 stealth/tls_client.exe 的 Python 封装。

只依赖标准库; 需要先运行 build.bat 生成 tls_client.exe。
运行 exe 时会把 msys2 的 bin 目录临时加进 PATH, 因为 exe 是动态链接的。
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


def available() -> bool:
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


def _run(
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
            proc = subprocess.run(
                cmd,
                capture_output=True,
                timeout=timeout + 15,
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


def fetch(
    url: str,
    *,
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
    """请求 URL 并把正文读进内存。HTTP >= 400 不抛异常, 看 ``Response.status``。"""
    return _run(
        url,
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
    )


def download(url: str, path: str | Path, **kwargs) -> Response:
    """把响应正文直接流式写入 path (适合图片/视频等大文件)。"""
    out_path = Path(path).expanduser()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    return _run(url, out_path=out_path, **kwargs)
