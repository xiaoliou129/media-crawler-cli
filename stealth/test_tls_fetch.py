"""tls_fetch 的离线测试 (不访问网络, 不需要 exe)。

运行: python -m unittest discover -s stealth -p "test_*.py"
"""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from stealth import tls_fetch
except ImportError:  # 直接运行本文件时
    import tls_fetch  # type: ignore[no-redef]


class TestParsing(unittest.TestCase):
    def test_parse_headers(self):
        raw = (
            "HTTP/2 200 \r\n"
            "Content-Type: text/html; charset=gbk\r\n"
            "Set-Cookie: a=1\r\n"
            "Set-Cookie: b=2\r\n"
            "X-Long: first\r\n"
            "  second\r\n"
            "\r\n"
        )
        headers = tls_fetch._parse_headers(raw)
        self.assertEqual(headers["content-type"], "text/html; charset=gbk")
        self.assertEqual(headers["set-cookie"], "a=1, b=2")
        self.assertEqual(headers["x-long"], "first second")

    def test_parse_meta(self):
        meta = tls_fetch._parse_meta("status=200\nurl=https://x/?a=1\nbytes=5\n")
        self.assertEqual(meta["status"], "200")
        self.assertEqual(meta["url"], "https://x/?a=1")

    def test_format_cookies(self):
        self.assertEqual(tls_fetch.format_cookies({"a": "1", "b": "2"}), "a=1; b=2")
        self.assertEqual(tls_fetch.format_cookies({"a": "1", "": "x"}), "a=1")

    def test_response_text_and_json(self):
        resp = tls_fetch.Response(
            status=200,
            headers={"content-type": "application/json; charset=utf-8"},
            body=b'{"a": 1}',
        )
        self.assertTrue(resp.ok)
        self.assertEqual(resp.charset, "utf-8")
        self.assertEqual(resp.json(), {"a": 1})

    def test_response_gbk(self):
        resp = tls_fetch.Response(
            status=200,
            headers={"content-type": "text/html; charset=gbk"},
            body="中文".encode("gbk"),
        )
        self.assertEqual(resp.text, "中文")

    def test_response_error_status(self):
        self.assertFalse(tls_fetch.Response(status=404).ok)


class TestFetchCommand(unittest.TestCase):
    def _fake_run(self, cmd, capture_output=True, timeout=None, env=None):
        def arg(flag: str) -> str:
            return cmd[cmd.index(flag) + 1]

        Path(arg("-D")).write_text(
            "HTTP/2 200 \r\nContent-Type: text/html; charset=utf-8\r\n\r\n",
            encoding="utf-8",
        )
        Path(arg("--meta")).write_text(
            "status=200\nurl=https://example.com/\ncontent_type=text/html\n"
            "http_version=h2\ntls=TLSv1.3\ncipher=C\nalpn=h2\nbytes=5\n",
            encoding="utf-8",
        )
        Path(arg("-o")).write_bytes(b"hello")
        return subprocess.CompletedProcess(cmd, 0, b"", b"[tls] h2 ...\n")

    def test_fetch_builds_command_and_parses(self):
        with mock.patch.object(tls_fetch, "exe_path", lambda: Path("tls_client.exe")), \
                mock.patch.object(Path, "is_file", lambda self: True), \
                mock.patch.object(tls_fetch.subprocess, "run", self._fake_run):
            resp = tls_fetch.fetch(
                "https://example.com/",
                headers={"X-A": "1"},
                ua="UA/1",
                cookie="a=1",
                retries=2,
                http1=True,
                insecure=True,
                no_compress=True,
            )
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.body, b"hello")
        self.assertEqual(resp.url, "https://example.com/")
        self.assertEqual(resp.headers["content-type"], "text/html; charset=utf-8")
        self.assertEqual(resp.meta["tls"], "TLSv1.3")

    def test_download_streams_to_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "sub" / "a.webp"
            with mock.patch.object(tls_fetch, "exe_path", lambda: Path("tls_client.exe")), \
                    mock.patch.object(Path, "is_file", lambda self: True), \
                    mock.patch.object(tls_fetch.subprocess, "run", self._fake_run):
                resp = tls_fetch.download("https://x/a.webp", out)
            self.assertEqual(out.read_bytes(), b"hello")
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.body, b"")

    def test_network_error_raises(self):
        def fake_run(cmd, capture_output=True, timeout=None, env=None):
            return subprocess.CompletedProcess(cmd, 2, b"", b"[error] boom\n")

        with mock.patch.object(tls_fetch, "exe_path", lambda: Path("tls_client.exe")), \
                mock.patch.object(Path, "is_file", lambda self: True), \
                mock.patch.object(tls_fetch.subprocess, "run", fake_run):
            with self.assertRaises(tls_fetch.TlsClientError) as ctx:
                tls_fetch.fetch("https://x/")
        self.assertIn("boom", str(ctx.exception))

    def test_missing_exe_raises(self):
        with mock.patch.object(tls_fetch, "exe_path", lambda: Path("nope.exe")):
            with self.assertRaises(tls_fetch.TlsClientError):
                tls_fetch.fetch("https://x/")


if __name__ == "__main__":
    unittest.main()
