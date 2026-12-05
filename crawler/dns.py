"""DNS over HTTPS 回退。

部分网络环境里系统 DNS 解析不了抖音 CDN 域名 (jomoxc.com / ydycdn.cn 等),
但 DoH 可以正常拿到 A 记录。这里提供:

- ``resolve(host)``: 通过 DoH 解析 IPv4, 带进程内缓存;
- ``doh_getaddrinfo()``: 上下文管理器, 临时替换 ``socket.getaddrinfo``,
  让 requests / urllib3 在下载时自动走 DoH 解析结果, 退出后恢复。

只影响当前进程, 不修改系统 hosts 或 DNS 设置。
"""
from __future__ import annotations

import ipaddress
import socket
import threading
import time
from contextlib import contextmanager

import requests

__all__ = ["DOH_ENDPOINTS", "doh_getaddrinfo", "resolve"]

# 阿里公共 DNS 优先 (国内直连稳定), 后面是备用
DOH_ENDPOINTS = (
    "https://223.5.5.5/resolve",
    "https://1.12.12.12/resolve",
    "https://8.8.8.8/resolve",
    "https://1.1.1.1/dns-query",
)

_CACHE_TTL = 300.0
_cache: dict[str, tuple[str, float]] = {}
_cache_lock = threading.Lock()

_state_lock = threading.RLock()
_install_count = 0
_orig_getaddrinfo = socket.getaddrinfo


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True


def _lookup(host: str, timeout: float) -> str | None:
    """依次尝试 DoH 端点, 返回第一个 A 记录。"""
    for endpoint in DOH_ENDPOINTS:
        try:
            resp = requests.get(
                endpoint,
                params={"name": host, "type": "A"},
                headers={"Accept": "application/dns-json"},
                timeout=timeout,
            )
            if resp.status_code != 200:
                continue
            data = resp.json()
        except (requests.RequestException, ValueError):
            continue
        for answer in data.get("Answer") or []:
            if answer.get("type") == 1:
                ip = str(answer.get("data", "")).strip()
                if _is_ip(ip):
                    return ip
    return None


def resolve(host: str, *, timeout: float = 3.0) -> str | None:
    """把主机名解析成 IPv4; 已是 IP 时原样返回, 失败返回 None。"""
    host = (host or "").strip().strip("[]")
    if not host:
        return None
    if _is_ip(host):
        return host

    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get(host)
        if cached and cached[1] > now:
            return cached[0]

    # 缓存过期时先删掉, 避免解析失败后仍返回旧值
    with _cache_lock:
        _cache.pop(host, None)

    ip = _lookup(host, timeout)
    if ip:
        with _cache_lock:
            _cache[host] = (ip, now + _CACHE_TTL)
        return ip
    return None


def _patched_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    name = host.decode("ascii", "ignore") if isinstance(host, (bytes, bytearray)) else str(host)
    if name and not _is_ip(name):
        ip = resolve(name)
        if ip:
            return _orig_getaddrinfo(ip, port, family, type, proto, flags)
    return _orig_getaddrinfo(host, port, family, type, proto, flags)


@contextmanager
def doh_getaddrinfo():
    """在当前线程内启用 DoH 解析, 可嵌套; 所有线程共享同一个替换函数。"""
    global _install_count
    with _state_lock:
        if _install_count == 0:
            socket.getaddrinfo = _patched_getaddrinfo
        _install_count += 1
    try:
        yield
    finally:
        with _state_lock:
            _install_count -= 1
            if _install_count == 0:
                socket.getaddrinfo = _orig_getaddrinfo
