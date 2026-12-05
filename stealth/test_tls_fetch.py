"""tls_fetch 的离线测试 (不访问网络, 不需要 exe)。

运行: python -m unittest discover -s stealth -p "test_*.py"
"""

from __future__ import annotations

import os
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
                backend="exe",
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
                resp = tls_fetch.download("https://x/a.webp", out, backend="exe")
            self.assertEqual(out.read_bytes(), b"hello")
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.body, b"")

    def test_subprocess_timeout_scales_with_retries(self):
        seen = {}

        def fake_run(cmd, capture_output=True, timeout=None, env=None):
            seen["timeout"] = timeout
            return self._fake_run(
                cmd, capture_output=capture_output, timeout=timeout, env=env
            )

        with mock.patch.object(tls_fetch, "exe_path", lambda: Path("tls_client.exe")), \
                mock.patch.object(Path, "is_file", lambda self: True), \
                mock.patch.object(tls_fetch.subprocess, "run", fake_run):
            tls_fetch.fetch("https://x/", timeout=30, retries=2, backend="exe")
        self.assertEqual(seen["timeout"], 30 * 3 + 15)

    def test_download_resolves_relative_path(self):
        cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            os.chdir(tmp)
            try:
                with mock.patch.object(tls_fetch, "exe_path", lambda: Path("tls_client.exe")), \
                        mock.patch.object(Path, "is_file", lambda self: True), \
                        mock.patch.object(tls_fetch.subprocess, "run", self._fake_run):
                    tls_fetch.download("https://x/a.webp", "a.webp", backend="exe")
                self.assertTrue((Path(tmp) / "a.webp").is_file())
            finally:
                os.chdir(cwd)

    def test_network_error_raises(self):
        def fake_run(cmd, capture_output=True, timeout=None, env=None):
            return subprocess.CompletedProcess(cmd, 2, b"", b"[error] boom\n")

        with mock.patch.object(tls_fetch, "exe_path", lambda: Path("tls_client.exe")), \
                mock.patch.object(Path, "is_file", lambda self: True), \
                mock.patch.object(tls_fetch.subprocess, "run", fake_run):
            with self.assertRaises(tls_fetch.TlsClientError) as ctx:
                tls_fetch.fetch("https://x/", backend="exe")
        self.assertIn("boom", str(ctx.exception))

    def test_missing_exe_raises(self):
        with mock.patch.object(tls_fetch, "exe_path", lambda: Path("nope.exe")):
            with self.assertRaises(tls_fetch.TlsClientError):
                tls_fetch.fetch("https://x/", backend="exe")


class TestCurlCffiBackend(unittest.TestCase):
    class FakeResponse:
        def __init__(self, content=b"hello", status_code=200, http_version=3):
            self.status_code = status_code
            self.headers = {"Content-Type": "text/html; charset=utf-8"}
            self.url = "https://example.com/"
            self.http_version = http_version
            self.content = content

        def iter_content(self, size):
            yield self.content

    def test_fetch_uses_curl_cffi(self):
        fake = mock.MagicMock()
        fake.request.return_value = self.FakeResponse()
        with mock.patch.object(tls_fetch, "_curl_cffi_requests", lambda: fake):
            resp = tls_fetch.fetch(
                "https://example.com/",
                backend="curl_cffi",
                ua="UA/1",
                cookie="a=1",
                referer="https://example.com/",
            )
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.body, b"hello")
        self.assertEqual(resp.meta["tls"], "curl_cffi")
        self.assertEqual(resp.meta["http_version"], "h2")
        kwargs = fake.request.call_args.kwargs
        self.assertEqual(kwargs["impersonate"], "chrome136")
        self.assertEqual(kwargs["headers"]["User-Agent"], "UA/1")
        self.assertEqual(kwargs["headers"]["Cookie"], "a=1")
        self.assertEqual(kwargs["headers"]["Referer"], "https://example.com/")

    def test_impersonate_override(self):
        fake = mock.MagicMock()
        fake.request.return_value = self.FakeResponse()
        with mock.patch.object(tls_fetch, "_curl_cffi_requests", lambda: fake):
            tls_fetch.fetch("https://example.com/", backend="curl_cffi", impersonate="chrome124")
        self.assertEqual(fake.request.call_args.kwargs["impersonate"], "chrome124")

    def test_auto_falls_back_to_exe(self):
        fake = mock.MagicMock()
        fake.request.side_effect = RuntimeError("tls failed")
        exe_case = TestFetchCommand()
        with mock.patch.object(tls_fetch, "_curl_cffi_requests", lambda: fake), \
                mock.patch.object(tls_fetch, "exe_path", lambda: Path("tls_client.exe")), \
                mock.patch.object(Path, "is_file", lambda self: True), \
                mock.patch.object(tls_fetch.subprocess, "run", exe_case._fake_run), \
                mock.patch.object(tls_fetch, "curl_cffi_available", lambda: True), \
                mock.patch.object(tls_fetch, "_exe_available", lambda: True):
            resp = tls_fetch.fetch("https://example.com/", backend="auto")
        self.assertEqual(resp.body, b"hello")
        self.assertEqual(resp.meta["tls"], "TLSv1.3")

    def test_download_uses_curl_cffi_stream(self):
        fake = mock.MagicMock()
        fake.request.return_value = self.FakeResponse(content=b"abc")
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "a.bin"
            with mock.patch.object(tls_fetch, "_curl_cffi_requests", lambda: fake):
                resp = tls_fetch.download("https://x/a.bin", out, backend="curl_cffi")
            self.assertEqual(out.read_bytes(), b"abc")
        self.assertEqual(resp.meta["bytes"], "3")
        self.assertTrue(fake.request.call_args.kwargs["stream"])

    def test_curl_cffi_error_wrapped(self):
        fake = mock.MagicMock()
        fake.request.side_effect = RuntimeError("boom")
        with mock.patch.object(tls_fetch, "_curl_cffi_requests", lambda: fake):
            with self.assertRaises(tls_fetch.TlsClientError) as ctx:
                tls_fetch.fetch("https://x/", backend="curl_cffi")
        self.assertIn("boom", str(ctx.exception))

    def test_pick_backend_invalid(self):
        with self.assertRaises(ValueError):
            tls_fetch._pick_backend("nope")

    def test_pick_backend_auto_prefers_curl_cffi(self):
        with mock.patch.object(tls_fetch, "curl_cffi_available", lambda: True):
            self.assertEqual(tls_fetch._pick_backend("auto"), "curl_cffi")
        with mock.patch.object(tls_fetch, "curl_cffi_available", lambda: False):
            self.assertEqual(tls_fetch._pick_backend("auto"), "exe")


if __name__ == "__main__":
    unittest.main()
