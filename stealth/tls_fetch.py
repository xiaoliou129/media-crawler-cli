"""调用 stealth/tls_client.exe 的 Python 封装 (可选组件)。

用法:
    from stealth.tls_fetch import fetch, available
    if available():
        body = fetch("https://example.com/api", cookie="a=1", ua="...")
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

HERE = Path(__file__).resolve().parent
EXE = HERE / "tls_client.exe"
_MSYS_BIN = Path(r"C:\msys64\ucrt64\bin")


@dataclass
class Response:
    status: int
    body: bytes
    stderr: str


def available() -> bool:
    """tls_client.exe 是否存在。"""
    return EXE.is_file()


def _env() -> dict[str, str]:
    env = dict(os.environ)
    if _MSYS_BIN.is_dir():
        env["PATH"] = str(_MSYS_BIN) + os.pathsep + env.get("PATH", "")
    return env


def fetch(
    url: str,
    *,
    headers: list[str] | None = None,
    ua: str | None = None,
    referer: str | None = None,
    cookie: str | None = None,
    data: str | None = None,
    timeout: float = 30.0,
    profile: str = "chrome",
    http1: bool = False,
    proxy: str | None = None,
) -> Response:
    """请求 URL 并返回正文; HTTP >= 400 不抛异常, 网络错误抛 RuntimeError。"""
    if not available():
        raise RuntimeError(f"未找到 {EXE}, 请先运行 build.bat 编译")

    cmd = [str(EXE), "--timeout", str(int(timeout)), "--profile", profile, url]
    for header in headers or []:
        cmd += ["-H", header]
    if ua:
        cmd += ["--ua", ua]
    if referer:
        cmd += ["--referer", referer]
    if cookie:
        cmd += ["--cookie", cookie]
    if data is not None:
        cmd += ["--data", data]
    if http1:
        cmd.append("--http1")
    if proxy:
        cmd += ["--proxy", proxy]

    proc = subprocess.run(
        cmd,
        capture_output=True,
        env=_env(),
        timeout=timeout + 10,
    )
    stderr = proc.stderr.decode("utf-8", "replace")
    if proc.returncode == 2:
        raise RuntimeError(stderr.strip() or "tls_client 请求失败")
    match = re.search(r"status=(\d+)", stderr)
    status = int(match.group(1)) if match else (200 if proc.returncode == 0 else 400)
    return Response(status=status, body=proc.stdout, stderr=stderr)
