"""无头浏览器 (Edge / Chrome + CDP)。

比直接用 requests 多的能力:
- 真正执行页面 JS, 等首屏渲染完成;
- 复用页面自身的登录态 (Cookie 注入);
- 监听网络: 直接拿到页面自己发出的 XHR/fetch JSON
  (例如抖音主页的 ``/aweme/v1/web/aweme/post/``), 绕过 DOM 解析和签名问题;
- 可选注入 ``stealth.js`` 反检测脚本;
- 不弹窗口, 不占用鼠标。

只依赖标准库, 不需要 selenium / playwright。
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import ssl
import struct
import subprocess
import tempfile
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping
from urllib.parse import urlparse

try:  # 作为 stealth.browser 导入
    from . import fingerprint as fingerprint_mod
except ImportError:  # 直接按文件导入 (测试/脚本)
    import fingerprint as fingerprint_mod  # type: ignore[no-redef]

__all__ = ["Browser", "BrowserError", "find_browser", "json_items"]

_DEBUG_HOST = "127.0.0.1"

# 无头浏览器默认会发送 HeadlessChrome/... 或 HeadlessEdg/..., 很容易被识别;
# 启动后统一覆盖成普通桌面 Chrome 的 UA 与 Client Hints。
_DESKTOP_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)
_UA_METADATA = {
    "brands": [
        {"brand": "Chromium", "version": "140"},
        {"brand": "Not=A?Brand", "version": "24"},
        {"brand": "Google Chrome", "version": "140"},
    ],
    "fullVersionList": [
        {"brand": "Chromium", "version": "140.0.0.0"},
        {"brand": "Not=A?Brand", "version": "24.0.0.0"},
        {"brand": "Google Chrome", "version": "140.0.0.0"},
    ],
    "fullVersion": "140.0.0.0",
    "platform": "Windows",
    "platformVersion": "15.0.0",
    "architecture": "x86",
    "model": "",
    "mobile": False,
    "bitness": "64",
    "wow64": False,
}


def _language_list(value: str) -> str:
    """把 ``zh-CN,zh;q=0.9`` 规范成 CDP 需要的语言列表 ``zh-CN,zh``。

    CDP 的 ``acceptLanguage`` 只要语言列表; 传带 q 值的完整头会让 Blink 再补
    一次 q, 实际发出 ``zh-CN,zh;q=0.9;q=0.9`` 这种明显异常的头。
    """
    parts = []
    for item in value.split(","):
        lang = item.split(";", 1)[0].strip()
        if lang:
            parts.append(lang)
    return ",".join(parts)


class BrowserError(RuntimeError):
    """浏览器启动、CDP 调用或页面操作失败。"""


def find_browser() -> str | None:
    """查找本机 Edge / Chrome 可执行文件。"""
    env = os.environ.get("CRAWLER_BROWSER") or os.environ.get("BROWSER_PATH")
    if env and Path(env).is_file():
        return env
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        / "Google/Chrome/Application/chrome.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome/Application/chrome.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return shutil.which("msedge") or shutil.which("chrome")


def json_items(payload: Any, *keys: str) -> list[dict[str, Any]]:
    """从接口返回里取作品列表, 兼容 dict / list / 嵌套字段。"""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return []
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    for key in keys or ("aweme_list", "item_list", "data", "items", "list"):
        value = payload.get(key)
        if isinstance(value, list) and value:
            return [item for item in value if isinstance(item, dict)]
        if isinstance(value, dict):
            nested = json_items(value, *keys)
            if nested:
                return nested
    return []


class _WebSocket:
    """够用的 WebSocket 客户端: 文本帧、分片、ping/pong。"""

    def __init__(self, url: str, timeout: float = 20.0):
        parsed = urlparse(url)
        if parsed.scheme not in ("ws", "wss"):
            raise BrowserError(f"不支持的 WebSocket 地址: {url}")
        host = parsed.hostname or _DEBUG_HOST
        port = parsed.port or (443 if parsed.scheme == "wss" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        raw_sock = socket.create_connection((host, port), timeout=timeout)
        self.sock = raw_sock
        try:
            if parsed.scheme == "wss":
                context = ssl.create_default_context()
                self.sock = context.wrap_socket(raw_sock, server_hostname=host)
            self.sock.settimeout(timeout)
            key = base64.b64encode(os.urandom(16)).decode()
            request = (
                f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\n"
                "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
            )
            self.sock.sendall(request.encode("utf-8"))
            response = b""
            while b"\r\n\r\n" not in response:
                chunk = self.sock.recv(4096)
                if not chunk:
                    raise BrowserError("WebSocket 握手失败")
                response += chunk
            if b" 101 " not in response.split(b"\r\n", 1)[0]:
                raise BrowserError("WebSocket 握手被拒绝")
        except BaseException:
            try:
                self.sock.close()
            except OSError:
                pass
            raise
        self._buffer = b""
        self._lock = threading.Lock()

    def _read_exact(self, size: int, deadline: float) -> bytes:
        while len(self._buffer) < size:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("WebSocket 读取超时")
            self.sock.settimeout(remaining)
            chunk = self.sock.recv(65536)
            if not chunk:
                raise BrowserError("WebSocket 连接已断开")
            self._buffer += chunk
        data, self._buffer = self._buffer[:size], self._buffer[size:]
        return data

    def _send_frame(self, payload: bytes, opcode: int = 0x1) -> None:
        header = bytearray([0x80 | opcode])
        mask = os.urandom(4)
        size = len(payload)
        if size < 126:
            header.append(0x80 | size)
        elif size < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", size)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", size)
        header += mask
        masked = bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))
        with self._lock:
            self.sock.sendall(bytes(header) + masked)

    def send(self, text: str) -> None:
        self._send_frame(text.encode("utf-8"))

    def recv(self, timeout: float | None = None) -> str | None:
        deadline = time.monotonic() + (timeout if timeout is not None else self.sock.gettimeout() or 20.0)
        parts: list[bytes] = []
        while True:
            first, second = self._read_exact(2, deadline)
            opcode = first & 0x0F
            masked = bool(second & 0x80)
            size = second & 0x7F
            if size == 126:
                size = struct.unpack(">H", self._read_exact(2, deadline))[0]
            elif size == 127:
                size = struct.unpack(">Q", self._read_exact(8, deadline))[0]
            mask = self._read_exact(4, deadline) if masked else b""
            payload = self._read_exact(size, deadline)
            if masked:
                payload = bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))
            if opcode == 0x8:
                raise BrowserError("WebSocket 已关闭")
            if opcode == 0x9:
                self._send_frame(payload, opcode=0xA)
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x1, 0x2):
                parts.append(payload)
                if not (first & 0x80):
                    continue
                return b"".join(parts).decode("utf-8", "replace")
            if opcode == 0x0:
                parts.append(payload)
                if first & 0x80:
                    return b"".join(parts).decode("utf-8", "replace")

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


_CDP_CLOSED = object()


class _Cdp:
    """CDP 客户端: 后台线程读消息, 区分命令响应和事件。"""

    def __init__(self, ws_url: str, timeout: float = 20.0, max_events: int = 50000):
        self.ws = _WebSocket(ws_url, timeout=timeout)
        self._next_id = 0
        self._lock = threading.Lock()
        self._pending: dict[int, "queue.Queue[dict]" ] = {}
        self._events: list[dict[str, Any]] = []
        self._max_events = max_events
        self._event_cv = threading.Condition()
        self._closed = False
        self._reader = threading.Thread(target=self._read_loop, name="cdp-reader", daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        try:
            while not self._closed:
                try:
                    text = self.ws.recv(timeout=0.5)
                except TimeoutError:
                    continue
                except Exception:  # noqa: BLE001 - 连接关闭
                    break
                if text is None:
                    continue
                try:
                    message = json.loads(text)
                except ValueError:
                    continue
                if "id" in message:
                    with self._lock:
                        queue = self._pending.pop(int(message["id"]), None)
                    if queue is not None:
                        queue.put(message)
                else:
                    with self._event_cv:
                        self._events.append(message)
                        if len(self._events) > self._max_events:
                            del self._events[: len(self._events) - self._max_events]
                        self._event_cv.notify_all()
        finally:
            self._mark_closed()

    def _mark_closed(self) -> None:
        with self._lock:
            self._closed = True
            pending = list(self._pending.values())
            self._pending.clear()
        for slot in pending:
            try:
                slot.put_nowait(_CDP_CLOSED)
            except Exception:  # noqa: BLE001
                pass
        with self._event_cv:
            self._event_cv.notify_all()

    def call(self, method: str, timeout: float = 30.0, **params: Any) -> dict[str, Any]:
        if self._closed:
            raise BrowserError("CDP 连接已关闭")
        import queue as _queue

        with self._lock:
            self._next_id += 1
            call_id = self._next_id
            slot: "_queue.Queue[dict]" = _queue.Queue(maxsize=1)
            self._pending[call_id] = slot
        try:
            self.ws.send(json.dumps({"id": call_id, "method": method, "params": params}))
            message = slot.get(timeout=timeout)
        except Exception:  # noqa: BLE001
            with self._lock:
                self._pending.pop(call_id, None)
            if self._closed:
                raise BrowserError("CDP 连接已关闭") from None
            raise BrowserError(f"CDP 调用超时: {method}") from None
        if message is _CDP_CLOSED:
            raise BrowserError("CDP 连接已关闭")
        if message.get("error"):
            raise BrowserError(f"{method} 失败: {message['error']}")
        return message.get("result") or {}

    def events(self, method: str | None = None) -> list[dict[str, Any]]:
        with self._event_cv:
            if method is None:
                return list(self._events)
            return [event for event in self._events if event.get("method") == method]

    def clear_events(self) -> None:
        with self._event_cv:
            self._events.clear()

    def wait_events(
        self,
        method: str,
        *,
        predicate: Callable[[dict[str, Any]], bool] | None = None,
        timeout: float = 30.0,
    ) -> list[dict[str, Any]]:
        deadline = time.monotonic() + timeout
        with self._event_cv:
            while True:
                found = [
                    event
                    for event in self._events
                    if event.get("method") == method
                    and (predicate is None or predicate(event))
                ]
                if found:
                    return found
                if self._closed:
                    return []
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return []
                self._event_cv.wait(min(remaining, 0.5))

    def close(self) -> None:
        self._mark_closed()
        self.ws.close()


def _debug_ws_url(port: int, timeout: float = 20.0) -> str:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://{_DEBUG_HOST}:{port}/json/list", timeout=1.5) as resp:
                tabs = json.loads(resp.read().decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001
            tabs = []
        for tab in tabs:
            if tab.get("type") == "page" and tab.get("webSocketDebuggerUrl"):
                return str(tab["webSocketDebuggerUrl"])
        time.sleep(0.25)
    return ""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((_DEBUG_HOST, 0))
        return int(sock.getsockname()[1])


_SCROLL_JS = """(() => {
  const scrollable = (el) => {
    if (!el || el === document.body) return false;
    const oy = getComputedStyle(el).overflowY;
    return (oy === 'auto' || oy === 'scroll' || oy === 'overlay')
      && el.scrollHeight > el.clientHeight + 20;
  };
  let target = null;
  const list = document.querySelector("[data-e2e='scroll-list']");
  for (let el = list; el && el !== document.body; el = el.parentElement) {
    if (scrollable(el)) { target = el; break; }
  }
  if (!target) {
    const doc = document.scrollingElement || document.documentElement;
    if (doc && doc.scrollHeight > doc.clientHeight + 20) target = doc;
  }
  if (!target) {
    for (const el of document.querySelectorAll('*')) {
      if (!scrollable(el)) continue;
      if (!target || el.scrollHeight > target.scrollHeight) target = el;
    }
  }
  if (!target) target = document.scrollingElement || document.documentElement;
  if (!target) return 0;
  target.scrollTop = target.scrollHeight;
  if (target === document.scrollingElement || target === document.documentElement) {
    window.scrollTo(0, target.scrollHeight);
  }
  try { target.dispatchEvent(new Event('scroll', {bubbles: true})); } catch (e) {}
  return Math.round(target.scrollTop);
})()"""


class Browser:
    """无头浏览器会话。

    用法::

        with Browser() as page:
            page.set_cookies({"sessionid": "..."}, domain=".douyin.com")
            page.goto("https://www.douyin.com/user/xxx")
            for data in page.wait_capture("aweme/post", timeout=20):
                print(data["json"])
    """

    def __init__(
        self,
        browser: str | None = None,
        *,
        headless: bool = True,
        width: int = 1400,
        height: int = 1000,
        stealth_js: bool | str | None = None,
        user_agent: str | None = None,
        language: str = "zh-CN,zh;q=0.9,en;q=0.8",
        startup_timeout: float = 20.0,
        disable_gpu: bool = True,
        extra_args: list[str] | None = None,
        profile_dir: str | Path | None = None,
        fingerprint: Any = "auto",
        fingerprint_seed: int | None = None,
        logger: Callable[[str], None] | None = None,
    ):
        self.executable = browser or find_browser()
        self.headless = headless
        self.width = width
        self.height = height
        self.stealth_js = stealth_js
        self.user_agent = user_agent
        self.language = language
        self.startup_timeout = startup_timeout
        self.disable_gpu = disable_gpu
        self.extra_args = list(extra_args or [])
        self.profile_dir = Path(profile_dir).expanduser().resolve() if profile_dir else None
        self._owned_profile = profile_dir is None
        self.fingerprint = fingerprint
        self.fingerprint_seed = fingerprint_seed
        self.identity: fingerprint_mod.Fingerprint | None = None
        self.log = logger or (lambda _msg: None)
        self.proc: subprocess.Popen | None = None
        self.cdp: _Cdp | None = None
        self._profile_dir: Path | None = None
        self._started = False

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> "Browser":
        if self._started:
            return self
        if not self.executable:
            raise BrowserError("未找到 Edge / Chrome, 请设置 CRAWLER_BROWSER 指向浏览器路径。")
        try:
            self._profile_dir = self.profile_dir or Path(tempfile.mkdtemp(prefix="crawler_browser_"))
            self._profile_dir.mkdir(parents=True, exist_ok=True)
            port = _free_port()
            cmd = [
                self.executable,
                "--headless=new",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-background-networking",
                "--remote-allow-origins=*",
                f"--window-size={self.width},{self.height}",
                f"--user-data-dir={self._profile_dir}",
                f"--remote-debugging-port={port}",
            ]
            if self.disable_gpu:
                cmd.append("--disable-gpu")
            cmd.extend(self.extra_args)
            cmd.append("about:blank")
            if not self.headless:
                cmd.remove("--headless=new")
            self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            ws_url = _debug_ws_url(port, timeout=self.startup_timeout)
            if not ws_url:
                raise BrowserError("无头浏览器调试端口未就绪。")
            self.cdp = _Cdp(ws_url)
            self.cdp.call("Page.enable")
            self.cdp.call("Runtime.enable")
            try:
                self.cdp.call("Network.enable")
            except BrowserError:
                pass

            identity = None
            try:
                identity = fingerprint_mod.resolve(
                    self.fingerprint, seed=self.fingerprint_seed
                )
            except ValueError as exc:
                self.log(f"[浏览器] 指纹配置无效, 改用默认 UA: {exc}")
            self.identity = identity

            if identity is None:
                try:
                    self.cdp.call(
                        "Emulation.setDeviceMetricsOverride",
                        width=self.width,
                        height=self.height,
                        deviceScaleFactor=1,
                        mobile=False,
                    )
                except BrowserError:
                    pass
                if self.user_agent:
                    self.set_user_agent(self.user_agent)
                else:
                    # headless UA 自带 HeadlessChrome/HeadlessEdg 标记, 默认覆盖
                    self.set_user_agent(_DESKTOP_UA)
            else:
                self._apply_fingerprint(identity)

            self._inject_stealth()
            if identity is not None:
                self._inject_fingerprint(identity)
            self._started = True
            return self
        except BaseException:
            self.close()
            raise

    # ------------------------------------------------------------------ 指纹
    def _apply_fingerprint(self, fp: fingerprint_mod.Fingerprint) -> None:
        """把身份里能由 CDP 原生覆盖的部分先设好, 其余交给注入脚本。"""
        try:
            self.cdp.call("Emulation.setTimezoneOverride", timezoneId=fp.timezone)
        except BrowserError as exc:
            self.log(f"[浏览器] 时区覆盖失败: {exc}")
        try:
            self.cdp.call("Emulation.setLocaleOverride", locale=fp.locale)
        except BrowserError:
            pass
        try:
            self.cdp.call(
                "Emulation.setDeviceMetricsOverride",
                width=self.width,
                height=self.height,
                deviceScaleFactor=fp.device_scale_factor,
                mobile=False,
                screenWidth=fp.screen_width,
                screenHeight=fp.screen_height,
            )
        except BrowserError:
            pass
        self.language = fp.accept_language
        self.set_user_agent(
            self.user_agent or fp.user_agent,
            ua_metadata=fp.ua_metadata,
            platform=fp.platform,
        )
        self.log(
            f"[浏览器] 设备指纹: {fp.os_name} "
            f"{fp.screen_width}x{fp.screen_height}@{fp.device_scale_factor:g} "
            f"({fp.webgl_vendor})"
        )

    def _inject_fingerprint(self, fp: fingerprint_mod.Fingerprint) -> None:
        try:
            self.cdp.call(
                "Page.addScriptToEvaluateOnNewDocument",
                source=fp.to_js(),
            )
            self.log("[浏览器] 已注入设备指纹脚本")
        except BrowserError as exc:
            self.log(f"[浏览器] 指纹脚本注入失败: {exc}")

    def _inject_stealth(self) -> None:
        if not self.stealth_js:
            return
        if isinstance(self.stealth_js, str):
            source = self.stealth_js
        else:
            path = Path(__file__).with_name("stealth.js")
            if not path.is_file():
                return
            source = path.read_text(encoding="utf-8")
        try:
            self.cdp.call("Page.addScriptToEvaluateOnNewDocument", source=source)
            self.log("[浏览器] 已注入反检测 JS")
        except BrowserError as exc:
            self.log(f"[浏览器] 反检测 JS 注入失败: {exc}")

    def close(self) -> None:
        if self.cdp is not None:
            try:
                self.cdp.close()
            except Exception:  # noqa: BLE001
                pass
            self.cdp = None
        if self.proc is not None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=5)
            except Exception:  # noqa: BLE001
                try:
                    self.proc.kill()
                except Exception:  # noqa: BLE001
                    pass
            self.proc = None
        if self._profile_dir is not None:
            if self._owned_profile:
                shutil.rmtree(self._profile_dir, ignore_errors=True)
            self._profile_dir = None
        self._started = False

    def __enter__(self) -> "Browser":
        return self.start()

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # ------------------------------------------------------------------ 页面
    def set_user_agent(
        self,
        user_agent: str,
        *,
        metadata: bool = True,
        ua_metadata: dict[str, Any] | None = None,
        platform: str | None = None,
    ) -> None:
        params: dict[str, Any] = {
            "userAgent": user_agent,
            "acceptLanguage": _language_list(self.language),
        }
        if metadata:
            params["userAgentMetadata"] = ua_metadata or _UA_METADATA
        if platform:
            params["platform"] = platform
        self.cdp.call("Network.setUserAgentOverride", **params)

    def set_cookies(
        self,
        cookies: Mapping[str, str] | Iterable[dict[str, Any]],
        *,
        domain: str = ".douyin.com",
    ) -> int:
        """注入 Cookie, 返回成功数量; 失败项静默跳过 (部分 cookie 不支持同域)。"""
        count = 0
        if isinstance(cookies, Mapping):
            items: Iterable[dict[str, Any]] = (
                {"name": str(name), "value": str(value), "domain": domain, "path": "/"}
                for name, value in cookies.items()
            )
        else:
            items = cookies
        for item in items:
            try:
                self.cdp.call("Network.setCookie", **dict(item))
                count += 1
            except BrowserError:
                continue
        self.log(f"[浏览器] 已注入 {count} 个 Cookie。")
        return count

    def goto(self, url: str, *, wait_ready: bool = True, timeout: float = 20.0) -> str:
        self.cdp.call("Page.navigate", url=url)
        if not wait_ready:
            return url
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                state = self.evaluate("document.readyState")
            except BrowserError:
                state = None
            if state in ("interactive", "complete"):
                return url
            time.sleep(0.2)
        return url

    def evaluate(self, expression: str, *, await_promise: bool = False) -> Any:
        result = self.cdp.call(
            "Runtime.evaluate",
            expression=expression,
            returnByValue=True,
            awaitPromise=await_promise,
        )
        return (result.get("result") or {}).get("value")

    def html(self) -> str:
        return str(self.evaluate("document.documentElement.outerHTML") or "")

    def title(self) -> str:
        return str(self.evaluate("document.title") or "")

    def wait_for(self, expression: str, *, timeout: float = 15.0, poll: float = 0.3) -> bool:
        """轮询 JS 表达式直到返回真值 (超时返回 False)。"""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            try:
                if self.evaluate(expression):
                    return True
            except BrowserError:
                pass
            if time.monotonic() >= deadline:
                return False
            time.sleep(max(0.05, poll))

    def click(self, selector: str, *, index: int = 0) -> bool:
        """点击第 index 个匹配元素, 找不到返回 False。"""
        js = (
            "(() => { const els = document.querySelectorAll(%s);"
            " const el = els[%d]; if (!el) return false;"
            " el.scrollIntoView({block: 'center'}); el.click(); return true; })()"
        ) % (json.dumps(selector), int(index))
        return bool(self.evaluate(js))

    def fill(self, selector: str, value: str, *, index: int = 0) -> bool:
        """给输入框赋值并触发 input/change (兼容 React 受控组件)。"""
        js = (
            "(() => { const els = document.querySelectorAll(%s);"
            " const el = els[%d]; if (!el) return false;"
            " const proto = el instanceof HTMLTextAreaElement"
            "   ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;"
            " const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;"
            " setter.call(el, %s);"
            " el.dispatchEvent(new Event('input', {bubbles: true}));"
            " el.dispatchEvent(new Event('change', {bubbles: true}));"
            " return true; })()"
        ) % (json.dumps(selector), int(index), json.dumps(value))
        return bool(self.evaluate(js))

    def type_text(self, text: str) -> None:
        """向当前焦点元素输入文本 (模拟真实键盘输入)。"""
        self.cdp.call("Input.insertText", text=text)

    def press(self, key: str) -> None:
        """按下一个键, 支持 Enter/Escape/Tab/Backspace/Arrow* 等。"""
        codes = {
            "Enter": 13,
            "Escape": 27,
            "Tab": 9,
            "Backspace": 8,
            "ArrowLeft": 37,
            "ArrowUp": 38,
            "ArrowRight": 39,
            "ArrowDown": 40,
            "Delete": 46,
            " ": 32,
        }
        virtual = codes.get(key, 0)
        base = {
            "type": "keyDown",
            "key": key,
            "text": key if len(key) == 1 else "",
            "windowsVirtualKeyCode": virtual,
        }
        self.cdp.call("Input.dispatchKeyEvent", **base)
        self.cdp.call("Input.dispatchKeyEvent", type="keyUp", key=key,
                      windowsVirtualKeyCode=virtual)

    def screenshot(self, path: str | Path | None = None, *, full_page: bool = False) -> bytes:
        """截图 (PNG), 传入 path 时同时写文件。"""
        result = self.cdp.call(
            "Page.captureScreenshot",
            format="png",
            captureBeyondViewport=bool(full_page),
        )
        data = base64.b64decode(result.get("data") or "")
        if path is not None:
            target = Path(path).expanduser()
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        return data

    def challenge(self) -> str:
        """检测验证码/安全验证页, 命中返回关键词, 否则空串。"""
        script = """(() => {
          const visible = (el) => {
            if (!el) return false;
            const rect = el.getBoundingClientRect();
            const style = getComputedStyle(el);
            return rect.width > 40 && rect.height > 40
              && style.visibility !== 'hidden' && style.display !== 'none'
              && Number(style.opacity || '1') > 0.1;
          };
          if (visible(document.querySelector('iframe[src*=captcha]'))) return 'captcha';
          if (visible(document.querySelector('#captcha_container'))) return 'captcha';
          if (visible(document.querySelector('.captcha_verify_container'))) return 'captcha';
          const text = (document.body && document.body.innerText || '').slice(0, 4000);
          for (const hint of ['请完成下列验证', '拖动滑块', '安全验证', '完成验证']) {
            if (text.includes(hint)) return hint;
          }
          return '';
        })()"""
        try:
            return str(self.evaluate(script) or "")
        except BrowserError:
            return ""


    def scroll(self, times: int = 1, delay: float = 0.8) -> None:
        for _ in range(max(0, times)):
            try:
                self.evaluate(_SCROLL_JS)
            except BrowserError:
                return
            time.sleep(delay)

    # ------------------------------------------------------------------ 网络捕获
    def responses(self, pattern: str = "", *, method: str = "Network.responseReceived") -> list[dict[str, Any]]:
        events = self.cdp.events(method)
        result = []
        for event in events:
            params = event.get("params") or {}
            response = params.get("response") or {}
            url = str(response.get("url") or "")
            if pattern and pattern not in url:
                continue
            result.append(
                {
                    "request_id": params.get("requestId"),
                    "url": url,
                    "status": response.get("status"),
                    "mime": response.get("mimeType") or "",
                    "type": params.get("type") or "",
                }
            )
        return result

    def body(self, request_id: str) -> bytes:
        result = self.cdp.call("Network.getResponseBody", requestId=request_id)
        body = str(result.get("body") or "")
        if result.get("base64Encoded"):
            return base64.b64decode(body)
        return body.encode("utf-8", "replace")

    def capture(
        self,
        pattern: str = "",
        *,
        json_only: bool = True,
        limit: int = 0,
        seen: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """取已发生的响应正文; 每个 requestId 只取一次。

        传入 ``seen`` 时会在多次调用间累积已处理的 requestId, 避免重复读取。
        """
        captured: list[dict[str, Any]] = []
        done: set[str] = seen if seen is not None else set()
        skip_mimes = ("html", "javascript", "ecmascript", "css", "image/", "video/", "audio/", "font/", "wasm")
        for item in self.responses(pattern):
            request_id = item["request_id"]
            if not request_id or request_id in done:
                continue
            if item["status"] and int(item["status"]) >= 400:
                done.add(request_id)
                continue
            mime = str(item.get("mime") or "").lower()
            if json_only:
                if any(token in mime for token in skip_mimes):
                    done.add(request_id)
                    continue
                if mime and "json" not in mime and "text/plain" not in mime and "octet-stream" not in mime:
                    done.add(request_id)
                    continue
            try:
                raw = self.body(request_id)
            except BrowserError:
                # 响应体暂时还取不到 (如页面尚未加载完成), 保留 requestId 下次重试
                continue
            entry = dict(item)
            entry["body"] = raw
            entry["text"] = raw.decode("utf-8", "replace")
            if json_only:
                try:
                    entry["json"] = json.loads(entry["text"])
                except ValueError:
                    done.add(request_id)
                    continue
            done.add(request_id)
            captured.append(entry)
            if limit and len(captured) >= limit:
                break
        return captured

    def wait_capture(
        self,
        pattern: str,
        *,
        json_only: bool = True,
        min_count: int = 1,
        timeout: float = 30.0,
        poll: float = 0.4,
        seen: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """等待匹配的响应出现并返回正文。"""
        deadline = time.monotonic() + timeout
        while True:
            captured = self.capture(pattern, json_only=json_only, seen=seen)
            if len(captured) >= min_count:
                return captured
            if time.monotonic() >= deadline:
                return captured
            time.sleep(poll)
