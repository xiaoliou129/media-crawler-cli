import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
STEALTH_JS = ROOT / "stealth" / "stealth.js"
TLS_CLIENT_CPP = ROOT / "stealth" / "tls_client.cpp"


class TestStealthJs(unittest.TestCase):
    def test_webdriver_and_removed_chrome_legacy_apis(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        script = """
const fs = require("fs");
const vm = require("vm");
const source = fs.readFileSync(process.env.STEALTH_JS, "utf8");
const proto = {};
Object.defineProperty(proto, "webdriver", {
  get() { return true; },
  configurable: true,
});
Object.defineProperty(proto, "languages", {
  get() { return []; },
  configurable: true,
});
const navigator = Object.create(proto);
const context = {
  navigator,
  performance: { now: () => 0 },
  Date,
  Object,
  String,
  Error,
};
context.window = context;
vm.runInNewContext(source, context);
console.log(JSON.stringify({
  webdriverIn: "webdriver" in navigator,
  webdriverUndefined: navigator.webdriver === undefined,
  csi: "csi" in context.chrome,
  loadTimes: "loadTimes" in context.chrome,
  app: !!context.chrome.app,
  languages: navigator.languages,
}));
"""
        env = dict(os.environ, STEALTH_JS=str(STEALTH_JS))
        proc = subprocess.run(
            [node, "-e", script],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=15,
            env=env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)
        self.assertFalse(data["webdriverIn"])
        self.assertTrue(data["webdriverUndefined"])
        self.assertFalse(data["csi"])
        self.assertFalse(data["loadTimes"])
        self.assertTrue(data["app"])
        self.assertEqual(data["languages"], ["zh-CN", "zh", "en"])

    def test_tls_client_profile_has_no_implicit_accept_or_language(self):
        source = TLS_CLIENT_CPP.read_text(encoding="utf-8")
        self.assertNotIn("const char* accept;", source)
        self.assertNotIn("const char* language;", source)
        self.assertIn("const char* sec_ch_ua;", source)
        self.assertIn("kChromeHeaderOrder", source)


if __name__ == "__main__":
    unittest.main()
