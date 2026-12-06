"""stealth.browser 离线单元测试 (stub CDP, 不启动真实浏览器)。"""

from __future__ import annotations

import base64
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    from stealth.browser import Browser
except ImportError:  # 直接在 stealth/ 目录下运行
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
