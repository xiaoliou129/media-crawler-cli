"""tls_fetch 离线单元测试 (不联网, 不依赖真实 exe / curl_cffi)。

运行:
    python -m unittest stealth.test_tls_fetch -v
"""

from __future__ import annotations

import base64
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    from stealth import tls_fetch
    from stealth import profiles
except ImportError:  # 直接在 stealth/ 目录下运行
    import tls_fetch  # type: ignore[no-redef]
    import profiles  # type: ignore[no-redef]


HEADER_BLOCK = (
    "HTTP/1.1 302 Found\r\n"
    "Location: /next\r\n"
    "Set-Cookie: a=1; Path=/\r\n"
    "\r\n"
    "HTTP/1.1 200 OK\r\n"
    "Content-Type: text/plain; charset=utf-8\r\n"
    "Set-Cookie: b=2; Expires=Wed, 21 Oct 2026 07:28:00 GMT\r\n"
    "X-Long: first\r\n"
    "  second\r\n"
    "\r\n"
)


class FakeCurlResponse:
    def __init__(self, status_code=200, content=b"ok", headers=None, url="https://example.com/", version=3):
        self.status_code = status_code
        self.content = content
        self.headers = headers if headers is not None else {"Content-Type": "text/plain"}
        self.url = url
        self.http_version = version

    def iter_content(self, size):
        for index in range(0, len(self.content), size):
            yield self.content[index : index + size]


class FakeCurlSession:
    def __init__(self, response=None):
        self.response = response or FakeCurlResponse()
        self.calls = []
        self.closed = False

    def request(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.response

    def close(self):
        self.closed = True


def fake_curl_module(session=None):
    session = session or FakeCurlSession()
    return types.SimpleNamespace(
        request=lambda *a, **kw: session.request(*a, **kw),
        Session=lambda: session,
    )


class TestParsing(unittest.TestCase):
    def test_last_header_block_only(self):
        with_redirect = HEADER_BLOCK
        headers = tls_fetch._parse_headers(with_redirect)
        # 只保留最终响应
        self.assertEqual(headers["content-type"], "text/plain; charset=utf-8")
        self.assertNotIn("location", headers)
        self.assertEqual(headers["x-long"], "first second")

    def test_set_cookie_not_comma_joined(self):
        headers = tls_fetch._parse_headers(HEADER_BLOCK)
        self.assertEqual(headers["set-cookie"], "b=2; Expires=Wed, 21 Oct 2026 07:28:00 GMT")
        multi = tls_fetch._merge_header_pairs(tls_fetch._parse_header_pairs(HEADER_BLOCK))
        self.assertEqual(multi["set-cookie"], ["b=2; Expires=Wed, 21 Oct 2026 07:28:00 GMT"])

    def test_header_pairs_keep_all_values(self):
        raw = "HTTP/1.1 200 OK\r\nSet-Cookie: a=1\r\nSet-Cookie: b=2\r\n\r\n"
        multi = tls_fetch._merge_header_pairs(tls_fetch._parse_header_pairs(raw))
        self.assertEqual(multi["set-cookie"], ["a=1", "b=2"])
        resp = tls_fetch.Response(status=200, headers_multi=multi)
        self.assertEqual(resp.cookies, ["a=1", "b=2"])

    def test_http_version_names(self):
        cases = {1: "http/1.0", 2: "http/1.1", 3: "h2", 30: "h3", 31: "h3"}
        for value, name in cases.items():
            self.assertEqual(tls_fetch._http_version_name(value), name)
        self.assertEqual(tls_fetch._http_version_name("7"), "http/?(7)")

    def test_parse_meta(self):
        meta = tls_fetch._parse_meta("status=200\nurl=https://x/\ntls=TLSv1.3\n")
        self.assertEqual(meta["status"], "200")
        self.assertEqual(meta["tls"], "TLSv1.3")

    def test_format_cookies_accepts_mapping_and_string(self):
        self.assertEqual(tls_fetch.format_cookies({"a": "1", "b": "2"}), "a=1; b=2")
        self.assertEqual(tls_fetch.format_cookies("a=1; b=2"), "a=1; b=2")
        self.assertIsNone(tls_fetch.format_cookies(None))
        self.assertIsNone(tls_fetch.format_cookies({}))

    def test_response_text_and_json_with_bom(self):
        resp = tls_fetch.Response(status=200, body='\ufeff{"a": 1}'.encode("utf-8"))
        self.assertEqual(resp.json(), {"a": 1})
        self.assertTrue(resp.ok)

    def test_response_gbk(self):
        resp = tls_fetch.Response(
            status=200,
            headers={"content-type": "text/html; charset=gbk"},
            body="中文".encode("gbk"),
        )
        self.assertEqual(resp.text, "中文")

    def test_response_error_status(self):
        self.assertFalse(tls_fetch.Response(status=404).ok)


class TestBackendPick(unittest.TestCase):
    def test_pick_backend(self):
        with mock.patch.object(tls_fetch, "curl_cffi_available", lambda: True):
            self.assertEqual(tls_fetch._pick_backend("auto"), "curl_cffi")
        with mock.patch.object(tls_fetch, "curl_cffi_available", lambda: False):
            self.assertEqual(tls_fetch._pick_backend("auto"), "exe")
        with self.assertRaises(ValueError):
            tls_fetch._pick_backend("nope")

    def test_profiles(self):
        self.assertEqual(profiles.resolve_impersonate("chrome"), "chrome136")
        self.assertEqual(profiles.resolve_impersonate("chrome", "chrome120"), "chrome120")
        self.assertEqual(profiles.connect_timeout(30), 10.0)
        self.assertEqual(profiles.connect_timeout(3), 3.0)
        self.assertEqual(profiles.connect_timeout(30, 2.5), 2.5)
        self.assertIn("sec-ch-ua", profiles.profile_headers("chrome"))
        self.assertNotIn("sec-ch-ua", profiles.profile_headers("firefox"))


class TestExeBackend(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.exe = Path(self.tmp.name) / "tls_client.exe"
        self.exe.write_bytes(b"fake")
        patcher = mock.patch.object(tls_fetch, "exe_path", lambda: self.exe)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _fake_run(self, recorder=None, rc=0, stderr=b"", body=b"hello", status=200):
        def run(cmd, capture_output, timeout, env):
            if recorder is not None:
                recorder["cmd"] = list(cmd)
                recorder["timeout"] = timeout
            args = list(cmd)
            header_file = Path(args[args.index("-D") + 1])
            meta_file = Path(args[args.index("--meta") + 1])
            header_file.write_text(HEADER_BLOCK, encoding="utf-8")
            meta_file.write_text(
                f"status={status}\nurl=https://example.com/final\ncontent_type=text/plain\n"
                "http_version=3\nbytes=5\n",
                encoding="utf-8",
            )
            if "-o" in args:
                Path(args[args.index("-o") + 1]).write_bytes(body)
            return subprocess.CompletedProcess(cmd, rc, b"", stderr)

        return run

    def test_fetch_parses_headers_and_body(self):
        with mock.patch.object(tls_fetch.subprocess, "run", self._fake_run()):
            resp = tls_fetch.fetch("https://example.com/", backend="exe")
        self.assertEqual(resp.status, 200)
        self.assertEqual(resp.body, b"hello")
        self.assertEqual(resp.meta["http_version"], "h2")
        self.assertEqual(resp.url, "https://example.com/final")
        self.assertIn("b=2", resp.headers["set-cookie"])

    def test_profile_and_connect_timeout_in_command(self):
        recorder = {}
        with mock.patch.object(tls_fetch.subprocess, "run", self._fake_run(recorder)):
            tls_fetch.fetch(
                "https://example.com/",
                backend="exe",
                profile="firefox",
                timeout=40,
                connect_timeout=3,
            )
        cmd = recorder["cmd"]
        self.assertEqual(cmd[cmd.index("--profile") + 1], "firefox")
        self.assertEqual(cmd[cmd.index("--connect-timeout") + 1], "3")

    def test_headers_and_ua_sent_once(self):
        recorder = {}
        with mock.patch.object(tls_fetch.subprocess, "run", self._fake_run(recorder)):
            tls_fetch.fetch(
                "https://example.com/",
                backend="exe",
                headers={"User-Agent": "Custom/1"},
                ua="Other/2",
                cookie={"a": "1"},
            )
        cmd = recorder["cmd"]
        pairs = [cmd[i + 1] for i, item in enumerate(cmd) if item == "-H"]
        self.assertEqual(pairs, ["User-Agent: Custom/1", "Cookie: a=1"])
        self.assertNotIn("--ua", cmd)
        self.assertNotIn("--cookie", cmd)

    def test_timeout_scales_with_retries(self):
        recorder = {}
        with mock.patch.object(tls_fetch.subprocess, "run", self._fake_run(recorder)):
            tls_fetch._run_exe("https://example.com/", timeout=30, retries=2)
        self.assertEqual(recorder["timeout"], 30 * 3 + 15)

    def test_error_returncode_raises(self):
        with mock.patch.object(tls_fetch.subprocess, "run", self._fake_run(rc=2, stderr=b"boom")):
            with self.assertRaises(tls_fetch.TlsClientError) as ctx:
                tls_fetch.fetch("https://example.com/", backend="exe")
        self.assertEqual(ctx.exception.returncode, 2)
        self.assertIn("boom", str(ctx.exception))

    def test_crash_returncode_raises(self):
        with mock.patch.object(tls_fetch.subprocess, "run", self._fake_run(rc=3, stderr=b"crash")):
            with self.assertRaises(tls_fetch.TlsClientError) as ctx:
                tls_fetch.fetch("https://example.com/", backend="exe")
        self.assertEqual(ctx.exception.returncode, 3)
        self.assertIn("crash", str(ctx.exception))

    def test_http_error_returncode_is_valid_response(self):
        with mock.patch.object(
            tls_fetch.subprocess, "run", self._fake_run(rc=1, status=503)
        ):
            resp = tls_fetch.fetch("https://example.com/", backend="exe")
        self.assertEqual(resp.status, 503)
        self.assertEqual(resp.body, b"hello")

    def test_missing_exe_raises(self):
        self.exe.unlink()
        with self.assertRaises(tls_fetch.TlsClientError):
            tls_fetch.fetch("https://example.com/", backend="exe")

    def test_empty_data_sends_post(self):
        recorder = {}
        with mock.patch.object(tls_fetch.subprocess, "run", self._fake_run(recorder)):
            tls_fetch.fetch("https://example.com/", backend="exe", data="")
        self.assertIn("--data", recorder["cmd"])
        self.assertEqual(recorder["cmd"][recorder["cmd"].index("--data") + 1], "")


class TestDownloadAtomic(unittest.TestCase):
    def test_success_replaces_target(self):
        target = Path(tempfile.mkdtemp()) / "sub" / "file.bin"

        def fake_run(url, *, out_path=None, **kwargs):
            out_path.write_bytes(b"payload")
            return tls_fetch.Response(status=200)

        with mock.patch.object(tls_fetch, "_run", fake_run):
            tls_fetch.download("https://example.com/a.bin", target)
        self.assertEqual(target.read_bytes(), b"payload")
        self.assertFalse(target.with_name(".file.bin.part").exists())

    def test_failure_leaves_no_partial_file(self):
        target = Path(tempfile.mkdtemp()) / "file.bin"

        def fake_run(url, *, out_path=None, **kwargs):
            out_path.write_bytes(b"partial")
            raise tls_fetch.TlsClientError("network down")

        with mock.patch.object(tls_fetch, "_run", fake_run):
            with self.assertRaises(tls_fetch.TlsClientError):
                tls_fetch.download("https://example.com/a.bin", target)
        self.assertFalse(target.exists())
        self.assertFalse(target.with_name(".file.bin.part").exists())

    def test_error_status_does_not_replace_target(self):
        target = Path(tempfile.mkdtemp()) / "file.bin"

        def fake_run(url, *, out_path=None, **kwargs):
            out_path.write_bytes(b"<html>503</html>")
            return tls_fetch.Response(status=503, body=b"<html>503</html>")

        with mock.patch.object(tls_fetch, "_run", fake_run):
            resp = tls_fetch.download("https://example.com/a.bin", target)
        self.assertEqual(resp.status, 503)
        self.assertFalse(target.exists())
        self.assertFalse(target.with_name(".file.bin.part").exists())


class TestRetryPolicy(unittest.TestCase):
    def test_retries_on_503_then_succeeds(self):
        responses = [tls_fetch.Response(status=503), tls_fetch.Response(status=200, body=b"ok")]
        with mock.patch.object(tls_fetch, "_pick_backend", lambda backend: "exe"), \
                mock.patch.object(tls_fetch, "_run_exe_capture", side_effect=responses), \
                mock.patch.object(tls_fetch, "_sleep_backoff", lambda attempt: None):
            resp = tls_fetch.fetch("https://example.com/", backend="exe", retries=2)
        self.assertEqual(resp.status, 200)

    def test_retries_network_error(self):
        sequence = [tls_fetch.TlsClientError("Connection reset by peer"), tls_fetch.Response(status=200)]
        with mock.patch.object(tls_fetch, "_pick_backend", lambda backend: "exe"), \
                mock.patch.object(tls_fetch, "_run_exe_capture", side_effect=sequence), \
                mock.patch.object(tls_fetch, "_sleep_backoff", lambda attempt: None):
            resp = tls_fetch.fetch("https://example.com/", backend="exe", retries=1)
        self.assertEqual(resp.status, 200)

    def test_does_not_retry_non_network_error(self):
        fake = mock.Mock(side_effect=tls_fetch.TlsClientError("unknown certificate"))
        with mock.patch.object(tls_fetch, "_pick_backend", lambda backend: "exe"), \
                mock.patch.object(tls_fetch, "_run_exe_capture", fake):
            with self.assertRaises(tls_fetch.TlsClientError):
                tls_fetch.fetch("https://example.com/", backend="exe", retries=3)
        self.assertEqual(fake.call_count, 1)

    def test_auto_falls_back_to_exe(self):
        with mock.patch.object(tls_fetch, "_pick_backend", lambda backend: "curl_cffi"), \
                mock.patch.object(tls_fetch, "_run_curl_cffi",
                                  side_effect=tls_fetch.TlsClientError("ssl handshake failed")), \
                mock.patch.object(tls_fetch, "_exe_available", lambda: True), \
                mock.patch.object(tls_fetch, "_run_exe_capture",
                                  lambda *a, **kw: tls_fetch.Response(status=200, body=b"exe")):
            resp = tls_fetch.fetch("https://example.com/", backend="auto")
        self.assertEqual(resp.body, b"exe")

    def test_auto_uppercase_falls_back_to_exe(self):
        with mock.patch.object(tls_fetch, "_pick_backend", lambda backend: "curl_cffi"), \
                mock.patch.object(tls_fetch, "_run_curl_cffi",
                                  side_effect=tls_fetch.TlsClientError("ssl handshake failed")), \
                mock.patch.object(tls_fetch, "_exe_available", lambda: True), \
                mock.patch.object(tls_fetch, "_run_exe_capture",
                                  lambda *a, **kw: tls_fetch.Response(status=200, body=b"exe")):
            resp = tls_fetch.fetch("https://example.com/", backend="AUTO")
        self.assertEqual(resp.body, b"exe")

    def test_retry_budget_forwarded_to_exe(self):
        with mock.patch.object(tls_fetch, "_pick_backend", lambda backend: "exe"), \
                mock.patch.object(
                    tls_fetch,
                    "_run_exe_capture",
                    return_value=tls_fetch.Response(status=200),
                ) as capture:
            tls_fetch.fetch("https://example.com/", backend="exe", retries=2)
        self.assertEqual(capture.call_args.kwargs["retries"], 2)


class TestCurlCffiBackend(unittest.TestCase):
    def _patch_module(self):
        session = FakeCurlSession()
        module = fake_curl_module(session)
        patcher = mock.patch.object(tls_fetch, "_curl_cffi_requests", lambda: module)
        patcher.start()
        self.addCleanup(patcher.stop)
        return session

    def test_fetch_uses_impersonate_and_timeout_tuple(self):
        session = self._patch_module()
        resp = tls_fetch.fetch("https://example.com/", backend="curl_cffi", timeout=40)
        self.assertEqual(resp.status, 200)
        args, kwargs = session.calls[0]
        self.assertEqual(args[0], "GET")
        self.assertEqual(kwargs["timeout"], (10.0, 40.0))
        self.assertEqual(kwargs["impersonate"], "chrome136")

    def test_impersonate_override_and_flags(self):
        session = self._patch_module()
        tls_fetch.fetch(
            "https://example.com/",
            backend="curl_cffi",
            profile="firefox",
            impersonate="firefox120",
            http1=True,
            no_compress=True,
        )
        _, kwargs = session.calls[0]
        self.assertEqual(kwargs["impersonate"], "firefox120")
        self.assertEqual(kwargs["http_version"], "v1.1")
        self.assertIsNone(kwargs["accept_encoding"])

    def test_download_streams_to_atomic_part(self):
        session = self._patch_module()
        target = Path(tempfile.mkdtemp()) / "f.bin"
        tls_fetch.download("https://example.com/f.bin", target, backend="curl_cffi")
        self.assertEqual(target.read_bytes(), b"ok")
        self.assertTrue(session.calls[0][1]["stream"])
        self.assertFalse(target.with_name(".f.bin.part").exists())

    def test_curl_set_cookie_list_absorbed(self):
        class Headers(dict):
            def get_list(self, key):
                if str(key).lower() == "set-cookie":
                    return ["a=1", "b=2"]
                return []

        session = FakeCurlSession(
            FakeCurlResponse(headers=Headers({"Content-Type": "text/html", "Set-Cookie": "a=1"}))
        )
        module = fake_curl_module(session)
        with mock.patch.object(tls_fetch, "_curl_cffi_requests", lambda: module):
            resp = tls_fetch.fetch("https://example.com/", backend="curl_cffi")
        self.assertEqual(resp.cookies, ["a=1", "b=2"])
        self.assertEqual(resp.content_type, "text/html")

    def test_curl_error_wrapped(self):
        session = self._patch_module()

        def boom(*a, **kw):
            raise RuntimeError("curl failed")

        session.request = boom
        with self.assertRaises(tls_fetch.TlsClientError):
            tls_fetch.fetch("https://example.com/", backend="curl_cffi")


class TestSession(unittest.TestCase):
    def test_unknown_profile_rejected(self):
        with self.assertRaises(ValueError):
            tls_fetch.Session(profile="netscape")

    def test_reuses_client_and_closes(self):
        session = FakeCurlSession()
        module = fake_curl_module(session)
        with mock.patch.object(tls_fetch, "_curl_cffi_requests", lambda: module):
            client = tls_fetch.Session(profile="chrome")
            client.fetch("https://example.com/a")
            client.fetch("https://example.com/b")
            self.assertEqual(len(session.calls), 2)
            client.close()
        self.assertTrue(session.closed)

    def test_session_download_atomic(self):
        session = FakeCurlSession()
        module = fake_curl_module(session)
        target = Path(tempfile.mkdtemp()) / "out.bin"
        with mock.patch.object(tls_fetch, "_curl_cffi_requests", lambda: module):
            with tls_fetch.Session(profile="chrome") as client:
                client.download("https://example.com/x", target)
        self.assertEqual(target.read_bytes(), b"ok")

    def test_session_headers_ci_merge_has_no_duplicate_keys(self):
        calls = []

        def fake_run(url, **kwargs):
            calls.append(kwargs)
            return types.SimpleNamespace(cookies=[], status=200, body=b"{}")

        session = tls_fetch.Session(
            profile="chrome",
            backend="exe",
            headers={"User-Agent": "BaseUA", "Accept-Language": "zh-CN,zh,en"},
        )
        with mock.patch.object(tls_fetch, "_pick_backend", lambda value: "exe"), \
                mock.patch.object(tls_fetch, "_run", fake_run):
            session.fetch(
                "https://example.com/a",
                headers={"user-agent": "OverrideUA", "accept-language": "en-US,en"},
            )
            session.fetch("https://example.com/b")

        sent = calls[0]["headers"]
        lowers = [key.lower() for key in sent]
        self.assertEqual(len(lowers), len(set(lowers)))
        self.assertEqual(sent.get("user-agent"), "OverrideUA")
        self.assertEqual(sent.get("accept-language"), "en-US,en")
        self.assertNotIn("User-Agent", sent)
        self.assertNotIn("Accept-Language", sent)
        # 未覆盖的后续请求保持 session 默认头
        self.assertEqual(calls[1]["headers"].get("User-Agent"), "BaseUA")

    def test_curl_session_absorbs_cookies(self):
        class Headers(dict):
            def get_list(self, key):
                if str(key).lower() == "set-cookie":
                    return ["sid=1", "tt=2"]
                return []

        session = FakeCurlSession(
            FakeCurlResponse(headers=Headers({"Content-Type": "text/plain", "Set-Cookie": "sid=1"}))
        )
        module = fake_curl_module(session)
        with mock.patch.object(tls_fetch, "_curl_cffi_requests", lambda: module):
            client = tls_fetch.Session(backend="curl_cffi", profile="chrome")
            client.fetch("https://example.com/a")
            client.fetch("https://example.com/b")
            client.close()
        sent = session.calls[1][1]["headers"]
        cookie = next((v for k, v in sent.items() if k.lower() == "cookie"), "")
        self.assertIn("sid=1", cookie)
        self.assertIn("tt=2", cookie)


class _WireHandler(BaseHTTPRequestHandler):
    BR_BODY = base64.b64decode("iwOAY29kZWMtb2sD")
    ZSTD_BODY = base64.b64decode("KLUv/SAIQQAAY29kZWMtb2s=")
    seen: list[dict[str, str]] = []

    def do_GET(self):
        headers = {k.lower(): v for k, v in self.headers.items()}
        type(self).seen.append(headers)
        if self.path == "/br":
            body, encoding = self.BR_BODY, "br"
        elif self.path == "/zstd":
            body, encoding = self.ZSTD_BODY, "zstd"
        elif self.path == "/echo":
            body, encoding = headers.get("accept-encoding", "").encode(), None
        else:
            body, encoding = b"ok", None
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        if encoding:
            self.send_header("Content-Encoding", encoding)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class TestFinalWireHeaders(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), _WireHandler)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def setUp(self):
        _WireHandler.seen.clear()

    def test_curl_cffi_final_accept_encoding_matches_capability(self):
        if not tls_fetch.available("curl_cffi"):
            self.skipTest("curl_cffi 不可用")
        import curl_cffi

        version = curl_cffi.Curl().version()
        if isinstance(version, bytes):
            version = version.decode("ascii", "replace")
        resp = tls_fetch.fetch(self.base + "/echo", backend="curl_cffi", timeout=10)
        ae = resp.text.strip()
        self.assertIn("gzip", ae)
        self.assertIn("deflate", ae)
        if "brotli" in version:
            self.assertIn("br", ae)
            self.assertEqual(
                tls_fetch.fetch(self.base + "/br", backend="curl_cffi", timeout=10).body,
                b"codec-ok",
            )
        if "zstd" in version:
            self.assertIn("zstd", ae)
            self.assertEqual(
                tls_fetch.fetch(self.base + "/zstd", backend="curl_cffi", timeout=10).body,
                b"codec-ok",
            )

    def test_exe_final_headers_not_faked_as_navigation(self):
        if not tls_fetch.available("exe"):
            self.skipTest("tls_client.exe 不可用")
        resp = tls_fetch.fetch(
            self.base + "/echo",
            backend="exe",
            headers={"X-Probe": "1"},
            ua="WireUA/1",
            timeout=15,
        )
        self.assertEqual(_WireHandler.seen[-1].get("user-agent"), "WireUA/1")
        self.assertEqual(_WireHandler.seen[-1].get("x-probe"), "1")
        ae = resp.text.strip()
        self.assertIn("gzip", ae)
        self.assertIn("deflate", ae)
        self.assertIn("br", ae)
        self.assertIn("zstd", ae)
        # 未显式传入浏览器导航头时不得自行伪装
        for name in (
            "accept-language",
            "upgrade-insecure-requests",
            "referer",
            "sec-fetch-site",
            "sec-fetch-mode",
            "sec-fetch-user",
            "sec-fetch-dest",
        ):
            self.assertNotIn(name, _WireHandler.seen[-1])
        headers = _WireHandler.seen[-1]
        self.assertEqual(
            headers.get("sec-ch-ua"),
            '"Chromium";v="140", "Not=A?Brand";v="24", "Google Chrome";v="140"',
        )
        self.assertEqual(headers.get("sec-ch-ua-mobile"), "?0")
        self.assertEqual(headers.get("sec-ch-ua-platform"), '"Windows"')
        # 声明了 br/zstd 就必须能解码
        self.assertEqual(
            tls_fetch.fetch(self.base + "/br", backend="exe", timeout=15).body,
            b"codec-ok",
        )
        self.assertEqual(
            tls_fetch.fetch(self.base + "/zstd", backend="exe", timeout=15).body,
            b"codec-ok",
        )

    def test_exe_profile_sec_ch_defaults_override_and_profiles(self):
        if not tls_fetch.available("exe"):
            self.skipTest("tls_client.exe 不可用")
        tls_fetch.fetch(self.base + "/echo", backend="exe", profile="chrome", timeout=15)
        headers = _WireHandler.seen[-1]
        self.assertEqual(
            headers.get("sec-ch-ua"),
            '"Chromium";v="140", "Not=A?Brand";v="24", "Google Chrome";v="140"',
        )
        self.assertEqual(headers.get("sec-ch-ua-mobile"), "?0")
        self.assertEqual(headers.get("sec-ch-ua-platform"), '"Windows"')
        self.assertNotIn("accept-language", headers)

        tls_fetch.fetch(
            self.base + "/echo",
            backend="exe",
            profile="chrome",
            headers={"sec-ch-ua": "custom-ua", "sec-ch-ua-platform": '"Linux"'},
            timeout=15,
        )
        headers = _WireHandler.seen[-1]
        self.assertEqual(headers.get("sec-ch-ua"), "custom-ua")
        self.assertEqual(headers.get("sec-ch-ua-platform"), '"Linux"')
        self.assertEqual(headers.get("sec-ch-ua-mobile"), "?0")

        for profile in ("none", "firefox", "safari"):
            tls_fetch.fetch(
                self.base + "/echo", backend="exe", profile=profile, timeout=15
            )
            headers = _WireHandler.seen[-1]
            self.assertNotIn("sec-ch-ua", headers)
            self.assertNotIn("sec-ch-ua-mobile", headers)
            self.assertNotIn("sec-ch-ua-platform", headers)

    def test_exe_chrome_header_order_and_host(self):
        if not tls_fetch.available("exe"):
            self.skipTest("tls_client.exe 不可用")
        tls_fetch.fetch(
            self.base + "/echo",
            backend="exe",
            profile="chrome",
            http1=True,
            headers={
                "User-Agent": "WireUA/2",
                "Accept-Language": "zh-CN,zh;q=0.9",
                "Accept": "text/html",
                "Referer": "https://example.com/",
                "Upgrade-Insecure-Requests": "1",
                "Sec-Fetch-User": "?1",
                "Sec-Fetch-Dest": "document",
                "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Site": "cross-site",
                "X-Custom": "1",
            },
            timeout=15,
        )
        names = list(_WireHandler.seen[-1].keys())
        self.assertEqual(names[0], "host")
        expected = [
            "sec-ch-ua",
            "sec-ch-ua-mobile",
            "sec-ch-ua-platform",
            "upgrade-insecure-requests",
            "user-agent",
            "accept",
            "sec-fetch-site",
            "sec-fetch-mode",
            "sec-fetch-user",
            "sec-fetch-dest",
            "referer",
            "accept-language",
            "x-custom",
        ]
        self.assertEqual([name for name in names if name in expected], expected)


class TestSessionCookieJar(unittest.TestCase):
    def test_merge_set_cookie(self):
        jar = tls_fetch._merge_set_cookie(
            "a=1; b=2",
            [
                "ttwid=abc; Path=/; Domain=.douyin.com; HttpOnly",
                "  __ac_nonce = n1 ; Path=/",
                "ttwid=def; Max-Age=3600",
                "novalue",
            ],
        )
        self.assertEqual(jar, {"a": "1", "b": "2", "ttwid": "def", "__ac_nonce": "n1"})

    def test_merge_from_mapping(self):
        jar = tls_fetch._merge_set_cookie({"ttwid": "old"}, ["ttwid=new"])
        self.assertEqual(jar, {"ttwid": "new"})

    def test_exe_backend_reuses_set_cookie(self):
        calls = []

        def fake_run(url, **kwargs):
            calls.append((url, kwargs))
            cookies = ["ttwid=abc; Path=/"] if len(calls) == 1 else []
            return types.SimpleNamespace(cookies=cookies, status=200, body=b"{}")

        session = tls_fetch.Session(profile="chrome", backend="exe")
        with mock.patch.object(tls_fetch, "_pick_backend", lambda value: "exe"), \
                mock.patch.object(tls_fetch, "_run", fake_run):
            session.fetch("https://www.douyin.com/a")
            session.fetch("https://www.iesdouyin.com/b")

        self.assertIsNone(calls[0][1]["cookie"])
        self.assertEqual(calls[1][1]["cookie"], {"ttwid": "abc"})
        self.assertEqual(session.cookie, {"ttwid": "abc"})

    def test_explicit_cookie_override_wins(self):
        calls = []

        def fake_run(url, **kwargs):
            calls.append(kwargs)
            return types.SimpleNamespace(cookies=[], status=200, body=b"{}")

        session = tls_fetch.Session(profile="chrome", backend="exe", cookie={"a": "1"})
        with mock.patch.object(tls_fetch, "_pick_backend", lambda value: "exe"), \
                mock.patch.object(tls_fetch, "_run", fake_run):
            session.fetch("https://example.com/", cookie={"b": "2"})

        self.assertEqual(calls[0]["cookie"], {"b": "2"})


if __name__ == "__main__":
    unittest.main(verbosity=2)
