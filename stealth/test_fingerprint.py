"""stealth.fingerprint 离线单元测试 (不启动浏览器、不联网)。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    from stealth import fingerprint as fp_mod
except ImportError:  # 直接在 stealth/ 目录下运行
    import fingerprint as fp_mod  # type: ignore[no-redef]


class TestConsistency(unittest.TestCase):
    def test_windows_identity(self):
        fp = fp_mod.generate("windows", seed=1)
        self.assertEqual(fp.os_name, "windows")
        self.assertIn("Windows NT 10.0", fp.user_agent)
        self.assertEqual(fp.platform, "Win32")
        self.assertEqual(fp.ua_metadata["platform"], "Windows")
        self.assertEqual(fp.ua_metadata["architecture"], "x86")
        self.assertFalse(fp.ua_metadata["mobile"])
        self.assertEqual(fp.timezone, "Asia/Shanghai")
        self.assertEqual(fp.languages[0], "zh-CN")
        self.assertGreater(fp.screen_width, 0)
        self.assertGreater(fp.device_scale_factor, 0)

    def test_macos_identity(self):
        fp = fp_mod.generate("macos", seed=2)
        self.assertEqual(fp.os_name, "macos")
        self.assertIn("Macintosh", fp.user_agent)
        self.assertEqual(fp.platform, "MacIntel")
        self.assertEqual(fp.ua_metadata["platform"], "macOS")
        self.assertEqual(fp.ua_metadata["architecture"], "arm")
        self.assertEqual(fp.locale, "en-US")
        self.assertEqual(fp.timezone, "America/Los_Angeles")
        self.assertEqual(fp.languages, ["en-US", "en"])

    def test_linux_identity(self):
        fp = fp_mod.generate("linux", seed=3)
        self.assertEqual(fp.os_name, "linux")
        self.assertIn("X11; Linux x86_64", fp.user_agent)
        self.assertEqual(fp.platform, "Linux x86_64")
        self.assertEqual(fp.ua_metadata["platform"], "Linux")
        self.assertEqual(fp.locale, "en-US")
        self.assertEqual(fp.timezone, "America/New_York")
        self.assertEqual(fp.languages, ["en-US", "en"])

    def test_auto_follows_host(self):
        fp = fp_mod.resolve("auto")
        self.assertEqual(fp.os_name, fp_mod.host_os())

    def test_seed_is_deterministic(self):
        first = fp_mod.generate("windows", seed=42).as_dict()
        second = fp_mod.generate("windows", seed=42).as_dict()
        self.assertEqual(first, second)
        self.assertEqual(first["canvas"], second["canvas"])
        self.assertGreater(first["canvas"]["seed"], 0)
        other = fp_mod.generate("windows", seed=43).as_dict()
        self.assertNotEqual(first["canvas"]["seed"], other["canvas"]["seed"])

    def test_canvas_noise_can_be_disabled(self):
        fp = fp_mod.Fingerprint(canvas_noise=False, canvas_seed=7)
        self.assertEqual(fp.as_dict()["canvas"], {"enabled": False, "seed": 7})

    def test_accept_language(self):
        fp = fp_mod.generate("windows", seed=1)
        self.assertEqual(fp.accept_language, "zh-CN,zh;q=0.9,en;q=0.8")
        self.assertEqual(
            fp_mod.generate("macos", seed=1).accept_language, "en-US,en;q=0.9"
        )
        self.assertEqual(
            fp_mod.generate("linux", seed=1).accept_language, "en-US,en;q=0.9"
        )

    def test_client_hints_versions(self):
        fp = fp_mod.generate("windows", seed=1)
        brands = {item["brand"]: item["version"] for item in fp.ua_brands}
        self.assertEqual(brands["Chromium"], fp_mod.CHROME_MAJOR)
        self.assertEqual(fp.ua_full_version_list[0]["version"], fp_mod.CHROME_VERSION)


class TestResolve(unittest.TestCase):
    def test_off_returns_none(self):
        for value in (None, False, "off", "none", "0", "false", "no", ""):
            self.assertIsNone(fp_mod.resolve(value))

    def test_instance_passthrough(self):
        fp = fp_mod.generate("linux", seed=5)
        self.assertIs(fp_mod.resolve(fp), fp)

    def test_unknown_raises(self):
        with self.assertRaises(ValueError):
            fp_mod.resolve("beos")


class TestScript(unittest.TestCase):
    def test_identity_is_embedded(self):
        fp = fp_mod.generate("windows", seed=3)
        js = fp.to_js()
        self.assertNotIn("__FP_JSON__", js)
        self.assertIn(fp.webgl_renderer, js)
        self.assertIn(fp.user_agent, js)
        self.assertIn("Asia/Shanghai", js)

    def test_platform_version_matches_os(self):
        for os_name, version in (
            ("windows", "15.0.0"),
            ("macos", "14.5.0"),
            ("linux", "6.5.0"),
        ):
            fp = fp_mod.generate(os_name, seed=4)
            self.assertEqual(fp.ua_platform_version, version)
            js = fp.to_js().replace('\\"', '"')
            self.assertIn(f'"uaPlatformVersion": "{version}"', js)
            self.assertIn("platformVersion: FP.uaPlatformVersion", js)
            self.assertNotIn('platformVersion: "15.0.0"', js)

    def test_covers_key_surfaces(self):
        js = fp_mod.generate("windows", seed=1).to_js()
        for token in (
            "userAgentData",
            "hardwareConcurrency",
            "deviceMemory",
            "Screen.prototype",
            "matchMedia",
            "37445",
            "37446",
            "getHighEntropyValues",
            "permissions",
            "Canvas 指纹",
            "getImageData",
            "toDataURL",
            "toBlob",
            "applyCanvasNoise",
            "canvasCfg.seed",
        ):
            self.assertIn(token, js)
        fp = fp_mod.generate("windows", seed=1)
        self.assertIn(f'\"seed\": {fp.canvas_seed}', js.replace('\\"', '"'))
        # Audio 仍不加噪声
        self.assertNotIn("AudioBuffer", js)


if __name__ == "__main__":
    unittest.main(verbosity=2)
