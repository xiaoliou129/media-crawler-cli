"""stealth.browser 离线单元测试 (stub CDP, 不启动真实浏览器)。"""

from __future__ import annotations

import base64
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    from stealth import browser as browser_mod
    from stealth import fingerprint as fingerprint_mod
    from stealth.browser import Browser
except ImportError:  # 直接在 stealth/ 目录下运行
    import browser as browser_mod  # type: ignore[no-redef]
    import fingerprint as fingerprint_mod  # type: ignore[no-redef]
    from browser import Browser  # type: ignore[no-redef]


class StubCdp:
    def __init__(self, values=None):
        self.calls = []
        self.values = list(values or [])

    def call(self, method, **params):
        self.calls.append((method, params))
        if method == "Runtime.evaluate":
            value = self.values.pop(0) if self.values else None
            return {"result": {"value": value}}
        if method == "Page.captureScreenshot":
            return {"data": base64.b64encode(b"png-bytes").decode("ascii")}
        return {}


def make_browser(values=None):
    browser = object.__new__(Browser)
    browser.cdp = StubCdp(values)
    return browser


class TestInteraction(unittest.TestCase):
    def test_wait_for_polls_until_true(self):
        browser = make_browser([False, None, "yes"])
        self.assertTrue(browser.wait_for("window.ready === 1", timeout=2, poll=0.01))
        self.assertEqual(
            sum(1 for method, _ in browser.cdp.calls if method == "Runtime.evaluate"), 3
        )

    def test_wait_for_timeout(self):
        browser = make_browser([False, False])
        self.assertFalse(browser.wait_for("false", timeout=0.05, poll=0.01))

    def test_click_uses_selector_and_index(self):
        browser = make_browser([True])
        self.assertTrue(browser.click("button.submit", index=2))
        _, params = browser.cdp.calls[0]
        expression = params["expression"]
        self.assertIn('"button.submit"', expression)
        self.assertIn("els[2]", expression)
        self.assertIn(".click()", expression)

    def test_click_missing_returns_false(self):
        self.assertFalse(make_browser([False]).click("#nope"))

    def test_fill_sets_value_and_fires_events(self):
        browser = make_browser([True])
        self.assertTrue(browser.fill("input[name=q]", "hello"))
        expression = browser.cdp.calls[0][1]["expression"]
        self.assertIn('"input[name=q]"', expression)
        self.assertIn('"hello"', expression)
        self.assertIn("Object.getOwnPropertyDescriptor", expression)
        self.assertIn("new Event('input'", expression)
        self.assertIn("new Event('change'", expression)

    def test_press_sends_key_down_and_up(self):
        browser = make_browser()
        browser.press("Enter")
        methods = [method for method, _ in browser.cdp.calls]
        self.assertEqual(methods, ["Input.dispatchKeyEvent", "Input.dispatchKeyEvent"])
        self.assertEqual(browser.cdp.calls[0][1]["windowsVirtualKeyCode"], 13)
        self.assertEqual(browser.cdp.calls[0][1]["type"], "keyDown")
        self.assertEqual(browser.cdp.calls[1][1]["type"], "keyUp")

    def test_type_text_uses_insert_text(self):
        browser = make_browser()
        browser.type_text("你好")
        self.assertEqual(browser.cdp.calls[0][0], "Input.insertText")
        self.assertEqual(browser.cdp.calls[0][1]["text"], "你好")

    def test_screenshot_writes_png(self):
        browser = make_browser()
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "shot.png"
            data = browser.screenshot(target, full_page=True)
            self.assertEqual(data, b"png-bytes")
            self.assertEqual(target.read_bytes(), b"png-bytes")
        method, params = browser.cdp.calls[0]
        self.assertEqual(method, "Page.captureScreenshot")
        self.assertTrue(params["captureBeyondViewport"])

    def test_wait_capture_defaults_json_only(self):
        browser = make_browser()
        with mock.patch.object(browser_mod.Browser, "capture", return_value=[{"json": 1}]) as cap:
            result = browser.wait_capture("aweme/post", timeout=0.1)
        self.assertEqual(result, [{"json": 1}])
        self.assertIs(cap.call_args.kwargs["json_only"], True)


class TestLifecycle(unittest.TestCase):
    def test_websocket_wss_wraps_tls(self):
        class Raw:
            def __init__(self):
                self.sent = b""
                self.closed = False

            def settimeout(self, value):
                pass

            def sendall(self, data):
                self.sent += data

            def recv(self, size):
                data = b"HTTP/1.1 101 Switching Protocols\r\n\r\n"
                return data[:size]

            def close(self):
                self.closed = True

        class Tls:
            def __init__(self, raw):
                self.raw = raw
                self.closed = False

            def settimeout(self, value):
                pass

            def sendall(self, data):
                self.raw.sendall(data)

            def recv(self, size):
                return self.raw.recv(size)

            def close(self):
                self.closed = True

        raw = Raw()
        wrapped = Tls(raw)
        ctx = mock.Mock()
        ctx.wrap_socket.return_value = wrapped
        with mock.patch.object(browser_mod.socket, "create_connection", return_value=raw), \
                mock.patch.object(browser_mod.ssl, "create_default_context", return_value=ctx):
            ws = browser_mod._WebSocket("wss://example.com:443/devtools/page/1")
        ctx.wrap_socket.assert_called_once_with(raw, server_hostname="example.com")
        self.assertIs(ws.sock, wrapped)
        self.assertIn(b"GET /devtools/page/1 HTTP/1.1", raw.sent)

    def test_websocket_tls_failure_closes_raw_socket(self):
        class Raw:
            def __init__(self):
                self.closed = False

            def settimeout(self, value):
                pass

            def close(self):
                self.closed = True

        raw = Raw()
        ctx = mock.Mock()
        ctx.wrap_socket.side_effect = OSError("handshake failed")
        with mock.patch.object(browser_mod.socket, "create_connection", return_value=raw), \
                mock.patch.object(browser_mod.ssl, "create_default_context", return_value=ctx):
            with self.assertRaises(OSError):
                browser_mod._WebSocket("wss://example.com/devtools")
        self.assertTrue(raw.closed)

    @staticmethod
    def _bare_cdp():
        cdp = object.__new__(browser_mod._Cdp)
        cdp.ws = mock.Mock()
        cdp._next_id = 0
        cdp._lock = threading.Lock()
        cdp._pending = {}
        cdp._events = []
        cdp._max_events = 100
        cdp._event_cv = threading.Condition()
        cdp._closed = False
        return cdp

    def test_cdp_mark_closed_wakes_pending_call(self):
        cdp = self._bare_cdp()
        errors = []

        def caller():
            try:
                cdp.call("Runtime.evaluate", timeout=5)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        thread = threading.Thread(target=caller)
        thread.start()
        deadline = time.monotonic() + 1
        while not cdp._pending and time.monotonic() < deadline:
            time.sleep(0.01)
        cdp._mark_closed()
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertIsInstance(errors[0], browser_mod.BrowserError)
        self.assertIn("已关闭", str(errors[0]))

    def test_cdp_mark_closed_wakes_wait_events(self):
        cdp = self._bare_cdp()
        results = []
        thread = threading.Thread(target=lambda: results.append(cdp.wait_events("X", timeout=5)))
        thread.start()
        time.sleep(0.05)
        cdp._mark_closed()
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results, [[]])

    def test_start_failure_cleans_process_cdp_and_profile(self):
        class FakeProc:
            def __init__(self):
                self.terminated = False
                self.waited = False
                self.killed = False

            def terminate(self):
                self.terminated = True

            def wait(self, timeout=None):
                self.waited = True
                return 0

            def kill(self):
                self.killed = True

        created = {}

        class FailingCdp:
            def __init__(self, *args, **kwargs):
                self.closed = False
                created["cdp"] = self

            def call(self, method, **params):
                raise browser_mod.BrowserError("enable failed")

            def close(self):
                self.closed = True

        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp) / "profile"
            proc = FakeProc()
            browser = Browser(browser="fake-browser")
            with mock.patch.object(browser_mod, "_free_port", return_value=12345), \
                    mock.patch.object(browser_mod.subprocess, "Popen", return_value=proc), \
                    mock.patch.object(browser_mod, "_debug_ws_url", return_value="ws://x"), \
                    mock.patch.object(browser_mod, "_Cdp", FailingCdp), \
                    mock.patch.object(browser_mod.tempfile, "mkdtemp", return_value=str(profile)):
                with self.assertRaises(browser_mod.BrowserError):
                    browser.start()
            self.assertTrue(proc.terminated)
            self.assertTrue(proc.waited)
            self.assertTrue(created["cdp"].closed)
            self.assertFalse(profile.exists())
            self.assertIsNone(browser.proc)
            self.assertIsNone(browser.cdp)
            self.assertFalse(browser._started)


class TestChallenge(unittest.TestCase):
    def test_captcha_iframe_detected(self):
        browser = make_browser(["captcha"])
        self.assertEqual(browser.challenge(), "captcha")

    def test_text_hint_detected(self):
        browser = make_browser(["请完成下列验证"])
        self.assertEqual(browser.challenge(), "请完成下列验证")

    def test_normal_page_returns_empty(self):
        browser = make_browser([""])
        self.assertEqual(browser.challenge(), "")


class TestFingerprintApply(unittest.TestCase):
    def _browser(self):
        browser = make_browser()
        browser.log = lambda _msg: None
        browser.user_agent = None
        browser.language = "zh-CN,zh;q=0.9,en;q=0.8"
        browser.width = 1400
        browser.height = 1000
        return browser

    def test_apply_fingerprint_calls_cdp(self):
        browser = self._browser()
        fp = fingerprint_mod.generate("windows", seed=3)
        browser._apply_fingerprint(fp)

        calls = {method: params for method, params in browser.cdp.calls}
        self.assertEqual(calls["Emulation.setTimezoneOverride"]["timezoneId"], fp.timezone)
        self.assertEqual(calls["Emulation.setLocaleOverride"]["locale"], fp.locale)

        metrics = calls["Emulation.setDeviceMetricsOverride"]
        self.assertEqual(metrics["width"], 1400)
        self.assertEqual(metrics["height"], 1000)
        self.assertEqual(metrics["screenWidth"], fp.screen_width)
        self.assertEqual(metrics["screenHeight"], fp.screen_height)
        self.assertEqual(metrics["deviceScaleFactor"], fp.device_scale_factor)
        self.assertFalse(metrics["mobile"])

        ua = calls["Network.setUserAgentOverride"]
        self.assertEqual(ua["userAgent"], fp.user_agent)
        self.assertEqual(ua["platform"], fp.platform)
        self.assertEqual(ua["userAgentMetadata"]["platform"], fp.ua_platform)
        # CDP 只接收语言列表; 带 q 值会让 Blink 再补一次 q (zh-CN,zh;q=0.9;q=0.9)
        self.assertEqual(ua["acceptLanguage"], "zh-CN,zh,en")
        self.assertEqual(browser.language, fp.accept_language)

    def test_explicit_user_agent_wins(self):
        browser = self._browser()
        browser.user_agent = "Mozilla/5.0 Custom"
        browser._apply_fingerprint(fingerprint_mod.generate("macos", seed=1))
        ua = next(
            params
            for method, params in browser.cdp.calls
            if method == "Network.setUserAgentOverride"
        )
        self.assertEqual(ua["userAgent"], "Mozilla/5.0 Custom")
        self.assertEqual(ua["userAgentMetadata"]["platform"], "macOS")

    def test_inject_fingerprint_script(self):
        browser = self._browser()
        fp = fingerprint_mod.generate("linux", seed=2)
        browser._inject_fingerprint(fp)
        method, params = browser.cdp.calls[0]
        self.assertEqual(method, "Page.addScriptToEvaluateOnNewDocument")
        self.assertIn("userAgentData", params["source"])
        self.assertNotIn("__FP_JSON__", params["source"])

    def test_default_fingerprint_is_auto(self):
        self.assertEqual(Browser().fingerprint, "auto")
        self.assertIsNone(Browser().identity)


class TestOptions(unittest.TestCase):
    def test_default_launch_options(self):
        browser = Browser()
        self.assertTrue(browser.headless)
        self.assertTrue(browser.disable_gpu)
        self.assertEqual(browser.extra_args, [])
        self.assertIsNone(browser.profile_dir)
        self.assertTrue(browser._owned_profile)

    def test_custom_launch_options(self):
        with tempfile.TemporaryDirectory() as tmp:
            browser = Browser(
                headless=False,
                disable_gpu=False,
                extra_args=["--use-angle=d3d11"],
                profile_dir=tmp,
            )
            self.assertFalse(browser.headless)
            self.assertFalse(browser.disable_gpu)
            self.assertEqual(browser.extra_args, ["--use-angle=d3d11"])
            self.assertEqual(Path(browser.profile_dir), Path(tmp).resolve())
            self.assertFalse(browser._owned_profile)


if __name__ == "__main__":
    unittest.main(verbosity=2)
