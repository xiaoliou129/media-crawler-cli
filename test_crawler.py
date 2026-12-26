"""CrawlerTool 回归测试 (纯离线, 不联网、不改真实配置)。

用法:
    python test_crawler.py          # 只报告失败
    python test_crawler.py -v       # 每个用例都打印

每次改完 CrawlerTool.py 都跑一遍, 新增功能时在对应 TestCase 里补用例。
"""

from __future__ import annotations

import argparse
import base64
import importlib.util
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import CrawlerTool as ct  # noqa: E402
import crawler.bilibili as bili_mod  # noqa: E402
import crawler.cli as cli_mod  # noqa: E402
import crawler.core as core_mod  # noqa: E402
import crawler.cookies as ck_mod  # noqa: E402
import crawler.dns as dns_mod  # noqa: E402
import crawler.douyin as dy_mod  # noqa: E402
import crawler.downloader as dl_mod  # noqa: E402
import crawler.github as github_mod
import crawler.headers as headers_mod  # noqa: E402
import crawler.images as img_mod  # noqa: E402
import crawler.iqiyi as iqiyi_mod  # noqa: E402
import crawler.media as media_mod  # noqa: E402
import crawler.native as native_mod  # noqa: E402
import crawler.recipes as recipes_mod  # noqa: E402
import crawler.scanner as scanner_mod  # noqa: E402
import crawler.search as search_mod  # noqa: E402
import crawler.stealth as stealth_mod  # noqa: E402
import crawler.updater as updater_mod
import crawler.wasm as wasm_mod  # noqa: E402
import crawler.web as web_mod  # noqa: E402
import crawler.videoproc as videoproc_mod  # noqa: E402
from stealth import browser as browser_mod  # noqa: E402

# 测试默认不启用 stealth, 避免意外联网; 相关用例会显式 patch。
os.environ.setdefault("CRAWLER_STEALTH", "off")
os.environ.setdefault("CRAWLER_NO_UPDATE_CHECK", "1")


# ============================ 测试替身 ============================
class FakeResponse:
    def __init__(self, status_code=200, headers=None, url="https://example.com/x", text=""):
        self.status_code = status_code
        self.headers = headers or {}
        self.url = url
        self.text = text
        self.encoding = "utf-8"
        self.apparent_encoding = "utf-8"
        self.closed = False

    def close(self):
        self.closed = True

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, size=8192):
        if self.text:
            yield self.text.encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class FakeSession:
    """只实现 head/get, 用于 analyze_url / probe_download。"""

    def __init__(self, head=None, get=None, head_exc=None, get_exc=None):
        self._head = head
        self._get = get
        self._head_exc = head_exc
        self._get_exc = get_exc
        self.calls: list[tuple[str, str]] = []

    def head(self, url, **kwargs):
        self.calls.append(("head", url))
        if self._head_exc:
            raise self._head_exc
        return self._head

    def get(self, url, **kwargs):
        self.calls.append(("get", url))
        if self._get_exc:
            raise self._get_exc
        return self._get


class DummyBar:
    """让 tqdm 不刷屏。"""

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def update(self, n=1):
        pass

    def close(self):
        pass


class LogCapture:
    def __init__(self):
        self.lines: list[str] = []

    def __call__(self, msg):
        self.lines.append(str(msg))

    @property
    def text(self):
        return "\n".join(self.lines)


# ============================ 基础工具函数 ============================
class TestHelpers(unittest.TestCase):
    def test_safe_name(self):
        self.assertEqual(ct.safe_name("a/b:c*.jpg"), "a_b_c_.jpg")
        self.assertEqual(ct.safe_name("   "), "download")
        self.assertEqual(ct.safe_name("%E4%B8%AD.jpg"), "中.jpg")

    def test_name_from_url(self):
        self.assertEqual(ct.name_from_url("https://x.com/a/b.jpg?x=1"), "b.jpg")
        self.assertEqual(ct.name_from_url("https://x.com/"), "download")

    def test_human_size(self):
        self.assertEqual(ct.human_size(0), "0.0 B")
        self.assertEqual(ct.human_size(1536), "1.5 KB")
        self.assertEqual(ct.human_size(3 * 1024 ** 2), "3.0 MB")

    def test_parse_rate(self):
        self.assertEqual(ct.parse_rate(None), 0)
        self.assertEqual(ct.parse_rate("0"), 0)
        self.assertEqual(ct.parse_rate("500K"), 500 * 1024)
        self.assertEqual(ct.parse_rate("2M"), 2 * 1024 ** 2)
        self.assertEqual(ct.parse_rate("1.5MB"), int(1.5 * 1024 ** 2))
        with self.assertRaises(argparse.ArgumentTypeError):
            ct.parse_rate("abc")

    def test_rate_text(self):
        self.assertEqual(ct._rate_text(0), "0")
        self.assertEqual(ct._rate_text(500 * 1024), "500K")
        self.assertEqual(ct._rate_text(2 * 1024 ** 2), "2M")
        self.assertEqual(ct._rate_text(1536), "1.5K")

    @unittest.skipUnless(os.name == "nt", "Windows 路径格式")
    def test_local_path_from_url_windows(self):
        target = Path(tempfile.gettempdir()) / "a b.jpg"
        self.assertEqual(ct.local_path_from_url(target.resolve().as_uri()), target.resolve())

    def test_choose_chunk_size(self):
        total = 10 * 1024 ** 2
        size = ct._choose_chunk_size(total, 8)
        self.assertGreater(size, 0)
        self.assertLessEqual(size, total)
        self.assertEqual(size % 65536, 0)

    def test_choose_chunk_size_never_exceeds_max(self):
        size = ct._choose_chunk_size(10 * 1024 ** 4, 8)
        self.assertLessEqual(size, dl_mod._CHUNK_MAX)
        self.assertGreater(size, 0)
        self.assertEqual(size % 65536, 0)

    def test_chunk_len(self):
        self.assertEqual(ct._chunk_len(0, 100, 250), 100)
        self.assertEqual(ct._chunk_len(2, 100, 250), 50)

    def test_state_matches(self):
        state = {"url": "u", "total": 100, "etag": "e1", "last_modified": "m1"}
        full = {"total": 100, "etag": "e1", "last_modified": "m1"}
        self.assertTrue(ct._state_matches(state, "u", full))
        self.assertFalse(ct._state_matches(state, "other", full))
        self.assertFalse(ct._state_matches(state, "u", {"total": 200}))
        self.assertFalse(ct._state_matches(state, "u", {**full, "etag": "e2"}))
        self.assertFalse(ct._state_matches(state, "u", {**full, "last_modified": "m2"}))
        # 服务器不再返回校验头时无法确认内容是否变化, 必须重下而不是误续传
        self.assertFalse(ct._state_matches(state, "u", {"total": 100}))
        self.assertFalse(ct._state_matches(state, "u", {}))
        # 双方都没有校验头 (探测时就没拿到) 时按 URL/total 判断
        self.assertTrue(ct._state_matches({"url": "u", "total": 100}, "u", {"total": 100}))


# ============================ 站点识别 ============================
class TestSiteDetection(unittest.TestCase):
    def test_music_sites(self):
        for url in (
            "https://music.youtube.com/watch?v=x",
            "https://soundcloud.com/a/b",
            "https://artist.bandcamp.com/track/x",
            "https://music.163.com/song?id=1",
            "https://y.qq.com/n/ryqq/songDetail/001yS0N33yPm1B",
        ):
            self.assertTrue(ct._is_music_site(url), url)
        self.assertFalse(ct._is_music_site("https://example.com/a.mp3"))

    def test_drm_sites(self):
        for url in (
            "https://open.spotify.com/track/x",
            "https://music.apple.com/us/album/x",
            "https://tidal.com/browse/track/1",
        ):
            self.assertTrue(ct._is_drm_music_site(url), url)
        self.assertFalse(ct._is_drm_music_site("https://soundcloud.com/a/b"))


# ============================ 图片: 地址解析 ============================
class TestExtractImageUrls(unittest.TestCase):
    EXTS = {"jpg", "jpeg", "png", "gif", "webp", "bmp"}

    def test_relative_and_absolute(self):
        html = """
        <img src="a.jpg">
        <img src="/b.png">
        <img data-src="lazy.webp">
        <img srcset="s1.jpg 1x, s2.jpg 2x">
        <img src="data:image/png;base64,xx">
        <img src="javascript:void(0)">
        <img src="skip.txt">
        """
        urls = ct.extract_image_urls(html, "https://x.com/dir/page.html", self.EXTS)
        self.assertIn("https://x.com/dir/a.jpg", urls)
        self.assertIn("https://x.com/b.png", urls)
        self.assertIn("https://x.com/dir/lazy.webp", urls)
        self.assertIn("https://x.com/dir/s2.jpg", urls)
        self.assertNotIn("https://x.com/dir/skip.txt", urls)
        self.assertEqual(len(urls), len(set(urls)))

    def test_ext_filter(self):
        html = '<img src="a.jpg"><img src="b.png">'
        self.assertEqual(
            ct.extract_image_urls(html, "https://x.com/", {"png"}),
            ["https://x.com/b.png"],
        )

    def test_local_file_urls(self):
        base = Path(tempfile.gettempdir()).resolve().as_uri() + "/"
        html = '<img src="img/a.jpg"><img src="/b.png">'
        local = ct.extract_image_urls(html, base, self.EXTS, allow_file=True)
        self.assertEqual(len(local), 2)
        self.assertTrue(all(u.startswith("file://") for u in local))
        # /b.png 应落到 base 目录, 而不是磁盘根目录
        self.assertEqual(local[1], base + "b.png")
        # 默认不允许 file:// (网页不能引用本地文件)
        self.assertEqual(ct.extract_image_urls(html, base, self.EXTS), [])


# ============================ 图片: 并发下载 / 命名 ============================
class TestDownloadImageList(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.src = self.root / "src"
        self.src.mkdir()
        (self.src / "a.jpg").write_bytes(b"a" * 10)
        (self.src / "b.png").write_bytes(b"b" * 10)

    def tearDown(self):
        self.tmp.cleanup()

    def _download(self, urls, **kwargs):
        opts = ct.DownloadOptions(out_dir=self.root / "out", **kwargs)
        with mock.patch.object(img_mod, "tqdm", DummyBar), mock.patch.object(img_mod, "log"):
            return ct.download_image_list(urls, opts)

    def test_copy_and_rename(self):
        a = (self.src / "a.jpg").as_uri()
        b = (self.src / "b.png").as_uri()
        res = self._download([a, a, b], workers=4)
        self.assertEqual((res.succeeded, res.failed), (3, 0))
        names = sorted(p.name for p in (self.root / "out").iterdir())
        self.assertEqual(len(names), 3)
        self.assertEqual(len(set(names)), 3, names)
        self.assertIn("a.jpg", names)

    def test_concurrent_same_name(self):
        url = (self.src / "a.jpg").as_uri()
        res = self._download([url] * 12, workers=8)
        self.assertEqual((res.succeeded, res.failed), (12, 0))
        names = [p.name for p in (self.root / "out").iterdir()]
        self.assertEqual(len(names), 12)
        self.assertEqual(len(set(names)), 12, names)

    def test_duplicate_explicit_names_are_reserved(self):
        a = (self.src / "a.jpg").as_uri()
        b = (self.src / "b.png").as_uri()
        opts = ct.DownloadOptions(out_dir=self.root / "dup")
        with mock.patch.object(img_mod, "tqdm", DummyBar), mock.patch.object(img_mod, "log"):
            res = ct.download_image_list([a, b], opts, names=["001.jpg", "001.jpg"])
        self.assertEqual((res.succeeded, res.failed), (2, 0))
        names = sorted(p.name for p in (self.root / "dup").iterdir())
        self.assertEqual(len(names), 2, names)
        self.assertEqual(names[0], "001.jpg")

    def test_min_kb_skip(self):
        url = (self.src / "a.jpg").as_uri()
        res = self._download([url], min_kb=1)
        self.assertEqual((res.succeeded, res.failed), (0, 1))
        self.assertEqual(list((self.root / "out").iterdir()), [])

    def test_missing_local_file(self):
        url = (self.src / "nope.jpg").as_uri()
        res = self._download([url])
        self.assertEqual((res.succeeded, res.failed), (0, 1))

    def test_convert_formats_default_jpg_and_custom(self):
        from PIL import Image

        png = self.src / "rgba.png"
        Image.new("RGBA", (4, 4), (255, 0, 0, 128)).save(png)
        webp = self.src / "pic.webp"
        Image.new("RGB", (4, 4), (0, 128, 255)).save(webp, format="WEBP")
        opts = ct.DownloadOptions(out_dir=self.root / "conv")
        with mock.patch.object(img_mod, "tqdm", DummyBar), mock.patch.object(img_mod, "log"):
            res = ct.download_image_list(
                [png.as_uri(), webp.as_uri()],
                opts,
                names=["001.png", "002.webp"],
                convert_format="jpg",
            )
        self.assertEqual((res.succeeded, res.failed), (2, 0))
        out = self.root / "conv"
        self.assertEqual(sorted(p.name for p in out.iterdir()), ["001.jpg", "002.jpg"])
        for path in out.iterdir():
            with Image.open(path) as img:
                self.assertEqual(img.format, "JPEG")
                self.assertEqual(img.mode, "RGB")

        jpg = self.src / "real.jpg"
        Image.new("RGB", (4, 4), (10, 20, 30)).save(jpg, format="JPEG")
        opts_png = ct.DownloadOptions(out_dir=self.root / "conv_png")
        with mock.patch.object(img_mod, "tqdm", DummyBar), mock.patch.object(img_mod, "log"):
            res = ct.download_image_list(
                [jpg.as_uri()],
                opts_png,
                convert_format="png",
            )
        self.assertTrue(res.succeeded)
        png_out = list((self.root / "conv_png").iterdir())[0]
        self.assertEqual(png_out.suffix, ".png")
        with Image.open(png_out) as img:
            self.assertEqual(img.format, "PNG")

        with self.assertRaises(ValueError):
            ct.download_image_list([], opts, convert_format="tiff")

    def test_explicit_names_use_native_safe_names_batch(self):
        import crawler.native as native_mod

        urls = [(self.src / "a.jpg").as_uri(), (self.src / "b.png").as_uri()]
        opts = ct.DownloadOptions(out_dir=self.root / "native_names")
        with mock.patch.object(native_mod, "safe_names", return_value=["x:/a.jpg", "y*.png"]) as safe, \
                mock.patch.object(img_mod, "tqdm", DummyBar), \
                mock.patch.object(img_mod, "log"):
            res = ct.download_image_list(urls, opts, names=["a.jpg", "b.png"])
        self.assertEqual((res.succeeded, res.failed), (2, 0))
        safe.assert_called_once_with(["a.jpg", "b.png"], "")
        names = sorted(p.name for p in (self.root / "native_names").iterdir())
        self.assertIn("x_a.jpg", names)
        self.assertIn("y_.png", names)

    def test_stealth_non_image_content_type_rejected_even_with_jpg_url(self):
        url = "https://example.com/page.jpg"
        out = self.root / "ctype_stealth"
        opts = ct.DownloadOptions(out_dir=out)

        def fake_download(u, dest, **kwargs):
            Path(dest).write_bytes(b"<html>login</html>")
            return type("Resp", (), {"status": 200, "content_type": "text/html"})()

        with mock.patch.object(img_mod.stealth_bridge, "download", fake_download), \
                mock.patch.object(img_mod, "tqdm", DummyBar), \
                mock.patch.object(img_mod, "log") as fake_log:
            res = ct.download_image_list([url], opts)
        self.assertEqual((res.succeeded, res.failed), (0, 1))
        self.assertEqual(list(out.iterdir()), [])
        self.assertTrue(any("非图片内容" in str(c.args[0]) for c in fake_log.call_args_list))

    def test_requests_fallback_rejects_non_image_and_closes_resources(self):
        url = "https://example.com/page.jpg"
        out = self.root / "ctype_req"
        opts = ct.DownloadOptions(out_dir=out)

        class Resp:
            headers = {"Content-Type": "text/html; charset=utf-8"}
            closed = False

            def raise_for_status(self):
                pass

            def iter_content(self, size):
                yield b"<html>login</html>"

            def close(self):
                self.closed = True

        class Sess:
            closed = False

            def __init__(self):
                self.resp = Resp()

            def get(self, *a, **kw):
                return self.resp

            def close(self):
                self.closed = True

        sess = Sess()
        opts.session = lambda **kw: sess
        with mock.patch.object(img_mod.stealth_bridge, "download", return_value=None), \
                mock.patch.object(img_mod, "tqdm", DummyBar), \
                mock.patch.object(img_mod, "log"):
            res = ct.download_image_list([url], opts)
        self.assertEqual((res.succeeded, res.failed), (0, 1))
        self.assertEqual(list(out.iterdir()), [])
        self.assertTrue(sess.closed)
        self.assertTrue(sess.resp.closed)

    def test_stealth_success_applies_rate_limit(self):
        url = "https://example.com/pic.jpg"
        out = self.root / "rate"
        opts = ct.DownloadOptions(out_dir=out)
        consumed = []

        class Limiter:
            def __init__(self, rate):
                pass

            def consume(self, amount):
                consumed.append(amount)

        def fake_download(u, dest, **kwargs):
            Path(dest).write_bytes(b"123456")
            return type("Resp", (), {"status": 200, "content_type": "image/jpeg"})()

        with mock.patch.object(img_mod.stealth_bridge, "download", fake_download), \
                mock.patch.object(img_mod, "RateLimiter", Limiter), \
                mock.patch.object(img_mod, "tqdm", DummyBar), \
                mock.patch.object(img_mod, "log"):
            res = ct.download_image_list([url], opts)
        self.assertEqual((res.succeeded, res.failed), (1, 0))
        self.assertEqual(consumed, [6])


# ============================ 图片: cmd_images 本地 HTML ============================
class TestCmdImagesLocalHtml(unittest.TestCase):
    def test_relative_paths_are_resolved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "img").mkdir()
            (root / "img" / "a.jpg").write_bytes(b"x")
            (root / "b.png").write_bytes(b"y")
            html = root / "index.html"
            html.write_text(
                '<img src="img/a.jpg"><img src="/b.png"><img src="c.webp">',
                encoding="utf-8",
            )
            parser = ct.build_parser()
            args = parser.parse_args(["images", str(html), "-o", str(root / "out")])
            captured = {}

            def fake_download(urls, opts, **kwargs):
                captured["urls"] = list(urls)
                captured["out"] = opts.out_dir
                return ct.DownloadResult(True)

            with mock.patch.object(img_mod, "download_image_list", fake_download):
                ct.cmd_images(args)

            self.assertEqual(len(captured["urls"]), 3)
            self.assertTrue(all(u.startswith("file://") for u in captured["urls"]))
            self.assertTrue(any(u.endswith("/img/a.jpg") for u in captured["urls"]))
            self.assertTrue(any(u.endswith("/b.png") for u in captured["urls"]))

    def test_format_flags_parse_and_propagate(self):
        parser = ct.build_parser()
        auto = parser.parse_args(
            ["auto", "https://x/v", "--image-format", "png", "--video-format", "webm"]
        )
        self.assertEqual(auto.image_format, "png")
        self.assertEqual(auto.video_format, "webm")
        img = parser.parse_args(["images", "https://x", "--image-format", "webp"])
        self.assertEqual(img.image_format, "webp")
        vd = parser.parse_args(["video", "download", "https://x", "--video-format", "mkv"])
        self.assertEqual(vd.container, "mkv")

        with tempfile.TemporaryDirectory() as tmp:
            video_args = parser.parse_args([
                "auto", "https://example.com/v.mp4",
                "--video-format", "webm", "-o", tmp,
            ])
            info = {
                "kind": "video", "final_url": "https://example.com/v.mp4",
                "size": 100, "content_type": "video/mp4", "filename": "v.mp4",
            }
            seen = {}

            def fake_video(urls, opts, **kwargs):
                seen.update(kwargs)
                return ct.DownloadResult(True, 1, 0)

            with mock.patch.object(cli_mod, "analyze_url", return_value=info), \
                    mock.patch.object(cli_mod, "video_download_urls", fake_video), \
                    mock.patch.object(core_mod, "log", lambda msg: None):
                ct.cmd_auto(video_args)
            self.assertEqual(seen["container"], "webm")

            image_args = parser.parse_args([
                "auto", "https://example.com/a.webp",
                "--image-format", "jpg", "-o", tmp,
            ])
            image_info = {
                "kind": "image", "final_url": "https://example.com/a.webp",
                "size": 100, "content_type": "image/webp", "filename": "a.webp",
            }
            img_seen = {}

            def fake_download(kind, urls, opts, **kwargs):
                img_seen.update(kwargs)
                return ct.DownloadResult(True, 1, 0)

            with mock.patch.object(cli_mod, "analyze_url", return_value=image_info), \
                    mock.patch.object(cli_mod, "download", fake_download), \
                    mock.patch.object(core_mod, "log", lambda msg: None):
                ct.cmd_auto(image_args)
            self.assertEqual(img_seen["convert_format"], "jpg")

    def test_txt_list_relative_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "p.jpg").write_bytes(b"x")
            listing = root / "list.txt"
            listing.write_text("# 注释\np.jpg\nhttps://x.com/q.png\n", encoding="utf-8")
            parser = ct.build_parser()
            args = parser.parse_args(["images", str(listing), "-o", str(root / "out")])
            captured = {}

            def fake_download(urls, opts, **kwargs):
                captured["urls"] = list(urls)
                return ct.DownloadResult(True)

            with mock.patch.object(img_mod, "download_image_list", fake_download):
                ct.cmd_images(args)

            self.assertEqual(len(captured["urls"]), 2)
            self.assertTrue(captured["urls"][0].startswith("file://"))
            self.assertEqual(captured["urls"][1], "https://x.com/q.png")

    def test_page_fallback_closes_response_and_session(self):
        class Resp:
            status_code = 200
            headers = {}
            url = "https://example.com/page"
            text = '<img src="https://example.com/a.jpg">'
            encoding = "utf-8"
            apparent_encoding = "utf-8"
            closed = False

            def raise_for_status(self):
                pass

            def close(self):
                self.closed = True

        class Sess:
            closed = False

            def __init__(self):
                self.resp = Resp()

            def get(self, *a, **kw):
                return self.resp

            def close(self):
                self.closed = True

        sess = Sess()
        parser = ct.build_parser()
        args = parser.parse_args(["images", "https://example.com/page", "-o", str(self.tmp_dir())])
        opts = ct.DownloadOptions(out_dir=Path(args.output))
        opts.session = lambda **kw: sess
        with mock.patch.object(img_mod.DownloadOptions, "from_args", return_value=opts), \
                mock.patch.object(img_mod.stealth_bridge, "get", return_value=None), \
                mock.patch.object(img_mod, "download_image_list", return_value=ct.DownloadResult(True)), \
                mock.patch.object(img_mod, "log"):
            ct.cmd_images(args)
        self.assertTrue(sess.closed)
        self.assertTrue(sess.resp.closed)

    @staticmethod
    def tmp_dir() -> str:
        return tempfile.mkdtemp()


# ============================ 视频下载: 命令与返回值 ============================
class TestVideoDownloadUrls(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name)
        self.cmds: list[list[str]] = []

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, urls, results, **kwargs):
        def fake_run(cmd, capture=False):
            self.cmds.append(list(cmd))
            rc = results[len(self.cmds) - 1] if len(self.cmds) <= len(results) else 0
            return subprocess.CompletedProcess(cmd, rc)

        with mock.patch.object(media_mod, "run_command", fake_run), \
                mock.patch.object(media_mod, "require_bin", lambda name: "ffmpeg"), \
                mock.patch.object(media_mod, "_fetch_media_to_temp", lambda *a, **k: None), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            return ct.video_download_urls(urls, ct.DownloadOptions(out_dir=self.out), **kwargs)

    def test_multi_url_accumulates_failure(self):
        ok = self._run(
            ["https://x/good.mp4", "https://x/bad.mp4"],
            [0, 1],
            method="ffmpeg",
        )
        self.assertFalse(ok)

    def test_multi_url_all_success(self):
        ok = self._run(["https://x/a.mp4", "https://x/b.mp4"], [0, 0], method="ffmpeg")
        self.assertTrue(ok)

    def test_per_url_cookie_profiles(self):
        opts = ct.DownloadOptions(
            out_dir=self.out,
            cookie_profiles={
                "douyin": {"cookie": "dy=1"},
                "qq": {"cookie": "qq=1"},
            },
        )
        with mock.patch.object(
                    media_mod,
                    "run_command",
                    lambda cmd, capture=False: (
                        self.cmds.append(list(cmd))
                        or subprocess.CompletedProcess(cmd, 0)
                    ),
                ), \
                mock.patch.object(media_mod, "require_bin", lambda name: "ffmpeg"), \
                mock.patch.object(media_mod, "_fetch_media_to_temp", lambda *a, **k: None), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            ok = ct.video_download_urls(
                ["https://www.douyin.com/video/1", "https://y.qq.com/a"],
                opts,
                method="ffmpeg",
            )
        self.assertTrue(ok)
        self.assertEqual(len(self.cmds), 2)
        self.assertIn("Cookie: dy=1", self.cmds[0][self.cmds[0].index("-headers") + 1])
        self.assertIn("Cookie: qq=1", self.cmds[1][self.cmds[1].index("-headers") + 1])

    def test_missing_ffmpeg_does_not_abort_batch(self):
        calls: list[list[str]] = []
        attempts = {"n": 0}

        def fake_run(cmd, capture=False):
            calls.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0)

        def fake_require(name):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RuntimeError("未找到 ffmpeg")
            return "ffmpeg"

        with mock.patch.object(media_mod, "run_command", fake_run), \
                mock.patch.object(media_mod, "require_bin", fake_require), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            res = ct.video_download_urls(
                ["https://x/a.mp4", "https://x/b.mp4"],
                ct.DownloadOptions(out_dir=self.out),
                method="ffmpeg",
            )
        self.assertEqual((res.succeeded, res.failed), (1, 1))
        self.assertEqual(len(calls), 1)
        self.assertEqual(attempts["n"], 2)

    def test_ffmpeg_audio_only_command(self):
        self._run(["https://x/a.m4a"], [0], method="ffmpeg", audio_only=True, audio_format="mp3")
        cmd = self.cmds[0]
        self.assertIn("-vn", cmd)
        self.assertIn("libmp3lame", cmd)
        self.assertTrue(cmd[-1].endswith("a.mp3"))

    def test_ffmpeg_default_mp4_copy_and_custom_containers(self):
        self._run(["https://x/a.mp4"], [0], method="ffmpeg")
        cmd = self.cmds[0]
        self.assertEqual(cmd[cmd.index("-c") + 1], "copy")
        self.assertIn("-movflags", cmd)
        self.assertTrue(cmd[-1].endswith("a.mp4"))

        self._run(["https://x/a.mp4"], [0], method="ffmpeg", container="webm")
        cmd = self.cmds[1]
        self.assertEqual(cmd[cmd.index("-c:v") + 1], "libvpx-vp9")
        self.assertIn("libopus", cmd)
        self.assertNotIn("-movflags", cmd)
        self.assertNotIn("copy", cmd)
        self.assertTrue(cmd[-1].endswith("a.webm"))

        self._run(["https://x/a.mp4"], [0], method="ffmpeg", container="mkv")
        cmd = self.cmds[2]
        self.assertEqual(cmd[cmd.index("-c:v") + 1], "libx264")
        self.assertNotIn("-movflags", cmd)
        self.assertTrue(cmd[-1].endswith("a.mkv"))

    def test_ytdlp_custom_container_options(self):
        self._run(["https://x/v"], [0], method="yt-dlp", container="mkv")
        cmd = self.cmds[0]
        self.assertEqual(cmd[cmd.index("--merge-output-format") + 1], "mkv")
        self.assertEqual(cmd[cmd.index("--remux-video") + 1], "mkv")
        self._run(["https://x/v"], [0], method="yt-dlp", container="webm")
        cmd = self.cmds[1]
        self.assertEqual(cmd[cmd.index("--merge-output-format") + 1], "webm")
        self.assertEqual(cmd[cmd.index("--recode-video") + 1], "webm")

    def test_ffmpeg_dns_failure_falls_back_to_http(self):
        tmp_media = self.out / "part.bin"
        tmp_media.write_bytes(b"x")
        calls: list[list[str]] = []

        def fake_run(cmd, capture=False):
            calls.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 1 if len(calls) == 1 else 0)

        with mock.patch.object(media_mod, "run_command", fake_run), \
                mock.patch.object(media_mod, "require_bin", lambda name: "ffmpeg"), \
                mock.patch.object(media_mod, "_fetch_media_to_temp", lambda *a, **k: tmp_media), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            ok = ct.video_download_urls(
                ["https://x/a.mp4"],
                ct.DownloadOptions(out_dir=self.out, headers={"Referer": "https://x/"}),
            )
        self.assertTrue(ok)
        self.assertEqual(len(calls), 2)
        self.assertIn("https://x/a.mp4", calls[0])
        self.assertIn("-headers", calls[0])
        self.assertIn(str(tmp_media), calls[1])
        self.assertNotIn("-headers", calls[1])
        self.assertFalse(tmp_media.exists())

    def test_ytdlp_cookie_retry_rebuilds_command(self):
        with mock.patch.object(media_mod, "_browser_available", lambda b: True), \
                mock.patch.object(media_mod, "_browser_running", lambda b: False):
            ok = self._run(["https://x/v"], [1, 0], method="yt-dlp")
        self.assertTrue(ok)
        self.assertEqual(len(self.cmds), 2)
        first, second = self.cmds
        self.assertIn("--concurrent-fragments", first)
        self.assertEqual(
            first[first.index("--concurrent-fragments") + 1], "32"
        )
        # 重试命令 = 原命令去掉 URL + cookie 参数 + 原 URL, 不靠切片猜位置
        self.assertEqual(second, first[:-1] + ["--cookies-from-browser", "edge", "https://x/v"])

    def test_iqiyi_inline_m3u8_forced_ffmpeg_temp_cleanup(self):
        observed = {}

        def fake_run(cmd, capture=False):
            observed["cmd"] = list(cmd)
            input_arg = cmd[cmd.index("-i") + 1]
            observed["input"] = input_arg
            observed["exists"] = Path(input_arg).is_file()
            observed["content"] = Path(input_arg).read_text(encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0)

        resolved = {
            "provider": "iqiyi",
            "tvid": "123",
            "title": "测试视频",
            "vid": "vid123",
            "m3u8": "#EXTM3U\n#EXTINF:3,\nhttps://cdn/seg.ts\n",
            "m3u8_url": "",
        }
        with mock.patch.object(iqiyi_mod, "resolve_iqiyi", return_value=resolved) as resolve, \
                mock.patch.object(media_mod, "run_command", fake_run), \
                mock.patch.object(media_mod, "require_bin", lambda name: "ffmpeg"), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            ok = ct.video_download_urls(
                ["https://www.iqiyi.com/playShare.html?tvid=123"],
                ct.DownloadOptions(out_dir=self.out),
                method="yt-dlp",
            )
        self.assertTrue(ok)
        resolve.assert_called_once()
        self.assertEqual(Path(observed["input"]).suffix, ".m3u8")
        self.assertTrue(observed["exists"])
        self.assertIn("#EXTM3U", observed["content"])
        self.assertNotIn("yt-dlp", observed["cmd"])
        self.assertIn("-protocol_whitelist", observed["cmd"])
        self.assertIn("file,http,https,tcp,tls,crypto,data", observed["cmd"])
        self.assertTrue(observed["cmd"][-1].endswith("测试视频.mp4"))
        self.assertFalse(Path(observed["input"]).exists())

    def test_iqiyi_m3u8_url_and_fallback_to_ffmpeg(self):
        resolved = {
            "provider": "iqiyi",
            "tvid": "456",
            "title": "",
            "vid": "v",
            "m3u8": None,
            "m3u8_url": "https://cdn.example/playlist.m3u8",
        }
        seen: list[list[str]] = []

        def fake_run(cmd, capture=False):
            seen.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0)

        with mock.patch.object(iqiyi_mod, "resolve_iqiyi", return_value=resolved), \
                mock.patch.object(media_mod, "run_command", fake_run), \
                mock.patch.object(media_mod, "require_bin", lambda name: "ffmpeg"), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            ok = ct.video_download_urls(
                ["https://www.iqiyi.com/v_x.html?tvid=456"],
                ct.DownloadOptions(out_dir=self.out),
                method="yt-dlp",
            )
        self.assertTrue(ok)
        self.assertIn("https://cdn.example/playlist.m3u8", seen[0])
        self.assertTrue(seen[0][-1].endswith("iqiyi_456.mp4"))

        seen.clear()
        with mock.patch.object(
            iqiyi_mod, "resolve_iqiyi", side_effect=iqiyi_mod.IqiyiError("接口失败")
        ), mock.patch.object(media_mod, "run_command", fake_run), \
                mock.patch.object(media_mod, "require_bin", lambda name: "ffmpeg"), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            ok = ct.video_download_urls(
                ["https://www.iqiyi.com/playShare.html?tvid=789"],
                ct.DownloadOptions(out_dir=self.out),
                method="ffmpeg",
            )
        self.assertTrue(ok)
        self.assertIn("https://www.iqiyi.com/playShare.html?tvid=789", seen[0])

    def test_ffmpeg_progress_runner_parses_timestamps_and_skips_noise(self):
        class FakeStderr:
            def __init__(self, lines):
                self.lines = iter(lines)
                self.closed = False

            def __iter__(self):
                return self

            def __next__(self):
                return next(self.lines)

            def close(self):
                self.closed = True

        class FakeProc:
            def __init__(self, lines):
                self.stderr = FakeStderr(lines)
                self.waited = False

            def wait(self):
                self.waited = True
                return 0

        lines = [
            "ffmpeg version 9.0\n",
            "  Duration: 00:00:10.00, start: 0.000000, bitrate: 100 kb/s\n",
            "frame= 10 fps=0.0 q=0.0\n",
            "out_time=00:00:05.000000\n",
            "out_time_us=5000000\n",
            "progress=continue\n",
            "out_time=00:00:09.000000\n",
            "progress=end\n",
        ]
        proc = FakeProc(lines)
        values = []
        logs = []
        with mock.patch.object(media_mod.subprocess, "Popen", return_value=proc), \
                mock.patch.object(core_mod, "log", logs.append):
            result = media_mod._run_ffmpeg_with_progress(
                ["ffmpeg", "-i", "in.mp4", "out.mp4"], values.append
            )
        self.assertEqual(result.returncode, 0)
        self.assertTrue(proc.waited)
        self.assertTrue(proc.stderr.closed)
        self.assertIn(50, values)
        self.assertIn(99, values)
        self.assertEqual(values[-1], 100)
        self.assertTrue(all(b >= a for a, b in zip(values, values[1:])))
        joined = "\n".join(logs)
        self.assertIn("ffmpeg version 9.0", joined)
        self.assertIn("Duration:", joined)
        self.assertNotIn("progress=", joined)
        self.assertNotIn("out_time", joined)
        self.assertNotIn("frame=", joined)

    def test_ffmpeg_command_includes_progress_pipe_only_with_callback(self):
        captured = []

        def fake_progress_run(cmd, callback):
            captured.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0)

        with mock.patch.object(
            media_mod, "_run_ffmpeg_with_progress", fake_progress_run
        ), mock.patch.object(media_mod, "require_bin", lambda name: "ffmpeg"), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            ok = ct.video_download_urls(
                ["https://x/a.mp4"],
                ct.DownloadOptions(out_dir=self.out, progress=lambda p: None),
                method="ffmpeg",
            )
        self.assertTrue(ok)
        cmd = captured[0]
        self.assertIn("-progress", cmd)
        self.assertEqual(cmd[cmd.index("-progress") + 1], "pipe:2")

    def test_video_audio_unknown_format_does_not_raise(self):
        messages: list[str] = []
        args = argparse.Namespace(
            input="in.mp4", output=str(self.out / "out.ogg"), format="ogg", bitrate="192k"
        )
        with mock.patch.object(media_mod, "require_bin", lambda name: "ffmpeg"), \
                mock.patch.object(
                    media_mod, "run_command", side_effect=AssertionError("不应调用 ffmpeg")
                ), mock.patch.object(core_mod, "log", messages.append):
            media_mod.video_audio(args)
        self.assertTrue(any("不支持" in m for m in messages), messages)

    def test_video_info_handles_null_fields(self):
        messages: list[str] = []
        payload = '{"format":{"duration":null,"size":null,"bit_rate":null},"streams":[]}'
        result = subprocess.CompletedProcess(["ffprobe"], 0, stdout=payload, stderr="")
        args = argparse.Namespace(input="x.mp4")
        with mock.patch.object(media_mod, "require_bin", lambda name: "ffprobe"), \
                mock.patch.object(media_mod, "run_command", return_value=result), \
                mock.patch.object(core_mod, "log", messages.append):
            media_mod.video_info(args)
        self.assertTrue(any("0.0 秒" in m for m in messages), messages)


def _iqiyi_ev(payload: dict) -> str:
    text = json.dumps(payload, ensure_ascii=False)
    return "".join(chr(ord(ch) ^ 90) for ch in text)


class _FakeIqiyiResponse:
    def __init__(self, *, status_code=200, payload=None, text="", url=""):
        self.status_code = status_code
        self.payload = payload
        self.text = text
        self.url = url

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class _FakeIqiyiSession:
    def __init__(self, routes, headers=None):
        self.routes = routes
        self.headers = headers or {}
        self.calls = []

    def get(self, url, params=None, headers=None, timeout=None, allow_redirects=True):
        self.calls.append(
            {"url": url, "params": params, "headers": headers, "timeout": timeout}
        )
        for key, value in self.routes.items():
            if url == key or url.startswith(key):
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError(f"unexpected GET {url}")

    def close(self):
        pass


class TestIqiyi(unittest.TestCase):
    def test_is_iqiyi_url(self):
        for url in (
            "https://qy.net/06KpGnu-37?vfrm=pcw_album_auto",
            "https://m.iqiyi.com/mp/sharePlay.html?tvid=5385440692978500",
            "https://www.iqiyi.com/playShare.html?tvid=5385440692978500",
            "https://www.iqiyi.com/v_1hlt1pm6aeg.html",
        ):
            self.assertTrue(iqiyi_mod.is_iqiyi_url(url), url)
        for url in (
            None,
            "",
            "https://example.com/?tvid=1",
            "https://pcw-data.video.iqiyi.com/x/seg.ts",
            "https://pcw-api.iqiyi.com/video/video/playervideoinfo?tvid=1",
            "https://mesh.if.iqiyi.com/player/lw/lwplay/accelerator.js",
            "https://www.iqiyi.com/video.m3u8",
            "https://www.iqiyi.com/a.mp4",
        ):
            self.assertFalse(iqiyi_mod.is_iqiyi_url(url), url)

    def test_extract_tvid(self):
        self.assertEqual(
            iqiyi_mod.extract_tvid(
                "https://www.iqiyi.com/playShare.html?tvid=5385440692978500&a=1"
            ),
            "5385440692978500",
        )
        self.assertEqual(
            iqiyi_mod.extract_tvid("https://x/?foo=1&tvId=12345"),
            "12345",
        )
        self.assertEqual(
            iqiyi_mod.extract_tvid('<div data-player-tvid="789"></div>'), "789"
        )
        self.assertEqual(
            iqiyi_mod.extract_tvid("<div data-shareplattrigger-tvid='321'></div>"),
            "321",
        )
        self.assertEqual(
            iqiyi_mod.extract_tvid('{"tvId": 999, "x": 1}'), "999"
        )
        self.assertEqual(
            iqiyi_mod.extract_tvid('{"tvid":"456"}'), "456"
        )
        # 新版规范页 /v_<slug>.html: tvid 由页面 qysdk decodeTvId(base36 XOR) 编码
        self.assertEqual(
            iqiyi_mod.extract_tvid(
                "https://www.iqiyi.com/v_uxxkjll7a8.html?vfrm=pcw_album_auto"
            ),
            "3201143089831500",
        )
        self.assertEqual(
            iqiyi_mod.extract_tvid("https://www.iqiyi.com/v_1hlt1pm6aeg.html"),
            "5385440692978500",
        )
        self.assertEqual(
            iqiyi_mod.extract_tvid("https://www.iqiyi.com/adv/w_1hlt1pm6aeg.html"),
            "5385440692978500",
        )
        self.assertEqual(
            iqiyi_mod.extract_tvid("https://www.iqiyi.com/p_uxxkjll7a8.html?x=1"),
            "3201143089831500",
        )
        self.assertEqual(
            iqiyi_mod.decode_path_tvid("UXxKJLL7A8"), "3201143089831500"
        )
        self.assertIsNone(iqiyi_mod.decode_path_tvid(""))
        self.assertIsNone(iqiyi_mod.decode_path_tvid("bad slug"))
        self.assertIsNone(iqiyi_mod.extract_tvid('<a href="/v_uxxkjll7a8.html">x</a>'))
        self.assertIsNone(iqiyi_mod.extract_tvid("no id here"))
        self.assertIsNone(iqiyi_mod.extract_tvid(""))

    def test_decode_ev_and_select_variant(self):
        decoded = {
            "data": {"program": {"video": [{"vid": "x"}]}},
            "code": "A00000",
        }
        self.assertEqual(iqiyi_mod.decode_ev(_iqiyi_ev(decoded)), decoded)
        with self.assertRaises(iqiyi_mod.IqiyiError):
            iqiyi_mod.decode_ev("")
        with self.assertRaises(iqiyi_mod.IqiyiError):
            iqiyi_mod.decode_ev(_iqiyi_ev({"a": 1})[:2] + "!!")

        videos = [
            "bad",
            {"vid": "empty", "m3u8": "", "m3u8Url": "", "_selected": "False"},
            {
                "vid": "unselected",
                "m3u8": "#EXTM3U\n#EXTINF:1,\nhttps://x/1.ts\n",
                "br": "2000",
                "_selected": "False",
            },
            {
                "vid": "selected",
                "m3u8": "#EXTM3U\n#EXTINF:1,\nhttps://x/2.ts\n",
                "br": "500",
                "_selected": "True",
            },
        ]
        chosen = iqiyi_mod.select_variant(videos)
        self.assertEqual(chosen["vid"], "selected")
        self.assertIn("https://x/2.ts", chosen["m3u8"])
        self.assertEqual(chosen["m3u8_url"], "")

        url_only = iqiyi_mod.select_variant(
            [
                {"vid": "a", "m3u8": "", "m3u8Url": "https://x/a.m3u8"},
                {"vid": "b", "m3u8": "https://x/b.m3u8", "_selected": "True"},
            ]
        )
        self.assertEqual(url_only["vid"], "b")
        self.assertIsNone(url_only["m3u8"])
        self.assertEqual(url_only["m3u8_url"], "https://x/b.m3u8")
        self.assertIsNone(iqiyi_mod.select_variant([{"vid": "x"}, "bad"]))
        self.assertIsNone(iqiyi_mod.select_variant(None))

    def test_fetch_video_info_accepts_numeric_zero_code(self):
        for code in (0, "0", None, "A00000"):
            session = _FakeIqiyiSession(
                {
                    iqiyi_mod._VIDEO_INFO_URL: _FakeIqiyiResponse(
                        payload={
                            "code": code,
                            "data": {
                                "vn": "标题",
                                "vu": "http://www.iqiyi.com/v_1hlt1pm6aeg.html",
                            },
                        }
                    )
                }
            )
            title, vu = iqiyi_mod._fetch_video_info(session, "123", "ua", 5)
            self.assertEqual(title, "标题", code)
            self.assertEqual(vu, "https://www.iqiyi.com/v_1hlt1pm6aeg.html", code)

    def test_fetch_video_info_rejects_error_code(self):
        session = _FakeIqiyiSession(
            {
                iqiyi_mod._VIDEO_INFO_URL: _FakeIqiyiResponse(
                    payload={"code": "Q00001", "data": {"vn": "标题"}}
                )
            }
        )
        self.assertEqual(
            iqiyi_mod._fetch_video_info(session, "123", "ua", 5), (None, None)
        )

    def test_resolve_iqiyi_success_and_headers(self):
        playlist = "#EXTM3U\n#EXTINF:6,\nhttps://cdn/seg.ts\n"
        ev = _iqiyi_ev(
            {
                "data": {
                    "program": {
                        "video": [
                            {"vid": "v0", "m3u8": "", "_selected": "False"},
                            {
                                "vid": "v1",
                                "m3u8": playlist,
                                "br": "500",
                                "_selected": "True",
                            },
                        ]
                    }
                }
            }
        )
        routes = {
            iqiyi_mod._VIDEO_INFO_URL: _FakeIqiyiResponse(
                payload={
                    "code": "A00000",
                    "data": {
                        "vn": "信息标题",
                        "vu": "http://www.iqiyi.com/v_1hlt1pm6aeg.html",
                    },
                }
            ),
            iqiyi_mod._ACCELERATOR_URL: _FakeIqiyiResponse(
                payload={"ev": ev, "videoInfo": {"title": "接口标题"}}
            ),
        }
        session = _FakeIqiyiSession(routes, headers={"User-Agent": "SessionUA"})
        result = iqiyi_mod.resolve_iqiyi(
            "https://www.iqiyi.com/playShare.html?tvid=5385440692978500",
            session,
            timeout=7,
        )
        self.assertEqual(result["provider"], "iqiyi")
        self.assertEqual(result["tvid"], "5385440692978500")
        self.assertEqual(result["title"], "接口标题")
        self.assertEqual(result["vid"], "v1")
        self.assertEqual(result["m3u8"].strip(), playlist.strip())
        self.assertEqual(result["m3u8_url"], "")
        self.assertEqual(
            result["canonical_url"], "https://www.iqiyi.com/v_1hlt1pm6aeg.html"
        )
        self.assertEqual(len(session.calls), 2)
        info_call, api_call = session.calls
        self.assertEqual(info_call["params"], {"tvid": "5385440692978500"})
        self.assertEqual(info_call["headers"]["User-Agent"], "SessionUA")
        params = api_call["params"]
        self.assertEqual(params["tvid"], "5385440692978500")
        self.assertEqual(params["ad_cid"], "")
        self.assertEqual(params["disableDRM"], "false")
        self.assertEqual(params["cpt"], 0)
        self.assertEqual(params["apiVer"], 3)
        self.assertEqual(params["format"], "json")
        self.assertIsInstance(params["timestamp"], int)
        self.assertEqual(api_call["headers"]["Cookie"], "")
        self.assertEqual(api_call["headers"]["User-Agent"], "SessionUA")
        self.assertEqual(
            api_call["headers"]["Referer"], "https://www.iqiyi.com/v_1hlt1pm6aeg.html"
        )
        self.assertEqual(api_call["timeout"], 7)

    def test_resolve_iqiyi_extracts_tvid_from_redirect_and_clears_cookies(self):
        ev = _iqiyi_ev(
            {
                "data": {
                    "program": {
                        "video": [
                            {
                                "vid": "v",
                                "m3u8": "#EXTM3U\n#EXTINF:3,\nhttps://cdn/s.ts\n",
                                "_selected": "True",
                            }
                        ]
                    }
                }
            }
        )
        page_url = "https://qy.net/06KpGnu-37?vfrm=pcw_album_auto"
        routes = {
            page_url: _FakeIqiyiResponse(
                url="https://m.iqiyi.com/mp/sharePlay.html?tvid=5385440692978500",
                text="<html></html>",
            ),
            iqiyi_mod._VIDEO_INFO_URL: _FakeIqiyiResponse(
                status_code=404, payload={}
            ),
            iqiyi_mod._ACCELERATOR_URL: _FakeIqiyiResponse(
                payload={"ev": ev, "videoInfo": {"title": "短链视频"}}
            ),
        }

        class _Jar:
            def __init__(self):
                self.cleared = False
                self.restored = None

            def clear(self):
                self.cleared = True

            def copy(self):
                return {"sid": "1"}

            def update(self, other):
                self.restored = other

        session = _FakeIqiyiSession(routes)
        session.cookies = _Jar()
        result = iqiyi_mod.resolve_iqiyi(page_url, session, timeout=5)
        self.assertEqual(result["tvid"], "5385440692978500")
        self.assertEqual(result["title"], "短链视频")
        self.assertEqual(result["canonical_url"], None)
        self.assertTrue(session.cookies.cleared)
        self.assertEqual(session.cookies.restored, {"sid": "1"})
        api_call = session.calls[-1]
        self.assertEqual(api_call["headers"]["Cookie"], "")
        self.assertEqual(api_call["headers"]["Referer"], page_url)

    def test_resolve_iqiyi_does_not_clear_uncopyable_jar(self):
        page_url = "https://m.iqiyi.com/playShare.html?tvid=5385440692978500"
        session = _FakeIqiyiSession({
            iqiyi_mod._VIDEO_INFO_URL: _FakeIqiyiResponse(status_code=404, payload={}),
            iqiyi_mod._ACCELERATOR_URL: _FakeIqiyiResponse(
                payload={"ev": _iqiyi_ev({})}
            ),
        })

        class _NoCopyJar:
            cleared = False

            def clear(self):
                self.cleared = True

        session.cookies = _NoCopyJar()
        with self.assertRaises(iqiyi_mod.IqiyiError):
            iqiyi_mod.resolve_iqiyi(page_url, session, timeout=5)
        self.assertFalse(session.cookies.cleared)

    def test_resolve_iqiyi_does_not_clear_jar_when_copy_returns_none(self):
        page_url = "https://m.iqiyi.com/playShare.html?tvid=5385440692978500"
        session = _FakeIqiyiSession({
            iqiyi_mod._VIDEO_INFO_URL: _FakeIqiyiResponse(status_code=404, payload={}),
            iqiyi_mod._ACCELERATOR_URL: _FakeIqiyiResponse(
                payload={"ev": _iqiyi_ev({})}
            ),
        })

        class _NoneCopyJar:
            cleared = False
            updated = False

            def copy(self):
                return None

            def clear(self):
                self.cleared = True

            def update(self, values):
                self.updated = True

        session.cookies = _NoneCopyJar()
        with self.assertRaises(iqiyi_mod.IqiyiError):
            iqiyi_mod.resolve_iqiyi(page_url, session, timeout=5)
        self.assertFalse(session.cookies.cleared)
        self.assertFalse(session.cookies.updated)

    def test_resolve_iqiyi_errors(self):
        page_url = "https://www.iqiyi.com/playShare.html?tvid=123"
        base_ev = _iqiyi_ev({"data": {"program": {"video": []}}})
        empty_routes = {
            iqiyi_mod._VIDEO_INFO_URL: _FakeIqiyiResponse(status_code=404, payload={}),
            iqiyi_mod._ACCELERATOR_URL: _FakeIqiyiResponse(payload={"ev": base_ev}),
        }
        with self.assertRaises(iqiyi_mod.IqiyiError):
            iqiyi_mod.resolve_iqiyi(
                page_url, _FakeIqiyiSession(empty_routes), timeout=5
            )

        missing_ev_routes = {
            iqiyi_mod._VIDEO_INFO_URL: _FakeIqiyiResponse(status_code=404, payload={}),
            iqiyi_mod._ACCELERATOR_URL: _FakeIqiyiResponse(payload={"code": "A00111"}),
        }
        with self.assertRaises(iqiyi_mod.IqiyiError):
            iqiyi_mod.resolve_iqiyi(
                page_url, _FakeIqiyiSession(missing_ev_routes), timeout=5
            )

        status_routes = {
            iqiyi_mod._VIDEO_INFO_URL: _FakeIqiyiResponse(status_code=404, payload={}),
            iqiyi_mod._ACCELERATOR_URL: _FakeIqiyiResponse(status_code=500, payload={}),
        }
        with self.assertRaises(iqiyi_mod.IqiyiError):
            iqiyi_mod.resolve_iqiyi(
                page_url, _FakeIqiyiSession(status_routes), timeout=5
            )

        no_tvid = "https://qy.net/nope"
        no_tvid_routes = {
            no_tvid: _FakeIqiyiResponse(url=no_tvid, text="<html>no id</html>"),
        }
        with self.assertRaises(iqiyi_mod.IqiyiError):
            iqiyi_mod.resolve_iqiyi(
                no_tvid, _FakeIqiyiSession(no_tvid_routes), timeout=5
            )

    def test_cmd_auto_iqiyi_page_uses_playback_resolver(self):
        args = cli_mod.build_parser().parse_args(
            [
                "auto",
                "https://qy.net/06KpGnu-37?vfrm=pcw_album_auto",
                "--method",
                "yt-dlp",
            ]
        )
        info = {
            "kind": "page",
            "final_url": "https://www.iqiyi.com/playShare.html?tvid=5385440692978500",
            "size": 0,
            "content_type": "text/html",
            "filename": "playShare.html",
        }
        calls = []

        def fake_download(urls, opts, **kwargs):
            calls.append((list(urls), kwargs))
            return core_mod.DownloadResult(True, 1, 0)

        with mock.patch.object(cli_mod, "analyze_url", return_value=info), \
                mock.patch.object(cli_mod, "video_download_urls", fake_download), \
                mock.patch.object(
                    cli_mod,
                    "ensure_ytdlp",
                    side_effect=AssertionError("不应调用 yt-dlp"),
                ), \
                mock.patch.object(cli_mod, "scrape_page_media") as scrape, \
                mock.patch.object(core_mod, "log", lambda msg: None):
            cli_mod.cmd_auto(args)
        self.assertEqual(len(calls), 1)
        urls, kwargs = calls[0]
        self.assertEqual(urls, [info["final_url"]])
        self.assertEqual(kwargs["method"], "ffmpeg")
        scrape.assert_not_called()


# ============================ 通用扫描与站点配方 ============================
class _RouteResponse:
    def __init__(
        self,
        *,
        status_code=200,
        headers=None,
        url="",
        body=None,
        text=None,
        payload=None,
    ):
        self.status_code = status_code
        self.headers = headers or {}
        self.url = url
        if body is not None:
            self.body = bytes(body)
        else:
            self.body = (text or "").encode("utf-8")
        if text is None:
            self.text = self.body.decode("utf-8", "replace")
        else:
            self.text = text
        self.payload = payload
        self.closed = False

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        if self.payload is not None:
            return self.payload
        return json.loads(self.text)

    def iter_content(self, chunk_size=8192):
        for index in range(0, len(self.body), chunk_size):
            yield self.body[index:index + chunk_size]

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class _RouteSession:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []
        self.headers = {}
        self.closed = False

    def get(self, url, **kwargs):
        self.calls.append((url, dict(kwargs)))
        for key, value in self.routes.items():
            if url == key or url.startswith(key):
                if callable(value):
                    return value(url, kwargs)
                if isinstance(value, list):
                    return value.pop(0)
                if isinstance(value, Exception):
                    raise value
                return value
        raise AssertionError(f"unexpected GET {url}")

    def close(self):
        self.closed = True


class TestRecipesAndScanner(unittest.TestCase):
    def test_classify_media_by_header_extension_and_magic(self):
        self.assertEqual(
            scanner_mod.classify_media(
                "https://x/a", "video/mp4", b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 20
            ),
            ("video", "mp4"),
        )
        self.assertEqual(
            scanner_mod.classify_media(
                "https://x/a.ts", "", b"\x47" + b"\x00" * 187 + b"\x47" + b"\x00" * 20
            ),
            ("video", "ts"),
        )
        self.assertEqual(
            scanner_mod.classify_media("https://x/a", "", b"\x1aE\xdf\xa3" + b"\x00" * 10),
            ("video", "mp4"),
        )
        self.assertEqual(
            scanner_mod.classify_media(
                "https://x/live", "application/vnd.apple.mpegurl", b"#EXTM3U\n#EXTINF:1,\n"
            ),
            ("stream", "m3u8"),
        )
        self.assertEqual(
            scanner_mod.classify_media(
                "https://x/a", "application/dash+xml", b"<MPD></MPD>"
            ),
            ("stream", "mpd"),
        )
        self.assertEqual(
            scanner_mod.classify_media("https://x/song", "", b"ID3" + b"\x00" * 20),
            ("audio", "mp3"),
        )
        self.assertEqual(
            scanner_mod.classify_media(
                "https://x/get", "application/octet-stream", b"PK\x03\x04" + b"\x00" * 20
            ),
            ("file", "bin"),
        )
        self.assertEqual(
            scanner_mod.classify_media(
                "https://x/get",
                "application/octet-stream",
                b"PK\x03\x04",
                'attachment; filename="pack.zip"',
            ),
            ("file", "zip"),
        )
        self.assertIsNone(
            scanner_mod.classify_media("https://x/page", "text/html", b"<html>hi</html>")
        )
        self.assertIsNone(
            scanner_mod.classify_media("https://x/api", "application/json", b'{"a":1}')
        )
        self.assertIsNone(scanner_mod.classify_media("https://x/none", "text/plain", b"hi"))

    def test_discover_endpoints_scripts_and_json_media(self):
        page = "https://example.com/watch/123"
        html_text = (
            '<script src="/app.js"></script>'
            '<script src="https://cdn.other.com/lib.js"></script>'
            '<script src="/app.js"></script>'
        )
        self.assertEqual(
            scanner_mod.discover_script_urls(html_text, page, max_scripts=5),
            ["https://example.com/app.js"],
        )
        text = (
            '<a href="https://cdn.other.com/v.mp4">x</a>'
            ' fetch("/api/play?id=123", {x: 1});'
            ' const a = "https://example.com/a.m3u8?token=x";'
            ' const b = "https://example.com/static/app.js";'
            ' const c = "/track/event";'
            ' const d = "/get/file.zip";'
            ' const e = "video/rel.mp4";'
            ' const f = "api/relative?id=7";'
            ' const mime = "application/json";'
            ' // https://example.com/bare.mp4'
        )
        found = scanner_mod.discover_endpoints(text, page)
        self.assertIn("https://example.com/api/play?id=123", found)
        self.assertIn("https://example.com/a.m3u8?token=x", found)
        self.assertIn("https://example.com/get/file.zip", found)
        self.assertIn("https://example.com/watch/video/rel.mp4", found)
        self.assertIn("https://example.com/watch/api/relative?id=7", found)
        self.assertFalse([u for u in found if "other.com" in u])
        self.assertFalse([u for u in found if "app.js" in u or "track/event" in u])
        self.assertFalse([u for u in found if "application/json" in u])
        self.assertEqual(found[0], "https://example.com/a.m3u8?token=x")

        media = scanner_mod.find_json_media(
            {
                "data": {
                    "title": "示例",
                    "list": [
                        {"video": "/media/v.mp4",
                         "hls": "#EXTM3U\n#EXTINF:1,\nhttps://x/1.ts\n"}
                    ],
                    "urls": [
                        "//cdn.example.com/a.mp4",
                        "relative/clip.mp4",
                        "javascript:void(0)",
                        123,
                    ],
                }
            },
            "https://example.com/api/play",
        )
        paths = {tuple(item["path"]): item for item in media}
        self.assertEqual(
            paths[("data", "list", 0, "video")]["value"],
            "https://example.com/media/v.mp4",
        )
        self.assertEqual(paths[("data", "list", 0, "video")]["type"], "url")
        self.assertEqual(paths[("data", "list", 0, "hls")]["type"], "m3u8")
        self.assertEqual(
            paths[("data", "urls", 0)]["value"],
            "https://cdn.example.com/a.mp4",
        )
        self.assertEqual(
            paths[("data", "urls", 1)]["value"],
            "https://example.com/api/relative/clip.mp4",
        )
        self.assertNotIn(("data", "title"), {tuple(i["path"]) for i in media})

    def test_discover_limits_scheme_relative_and_json_dedup(self):
        html_text = '<script src="/a.js"></script><script src="/b.js"></script>'
        self.assertEqual(
            scanner_mod.discover_script_urls(html_text, "https://example.com/", max_scripts=0),
            [],
        )
        self.assertEqual(
            scanner_mod.discover_script_urls(html_text, "https://example.com/", max_scripts=1),
            ["https://example.com/a.js"],
        )
        text = 'const a = "//example.com/a.mp4"; const b = "//example.com/b.mp4";'
        found = scanner_mod.discover_endpoints(text, "http://example.com/page")
        self.assertIn("http://example.com/a.mp4", found)
        self.assertFalse([url for url in found if url.startswith("https://example.com/")])
        self.assertEqual(
            scanner_mod.discover_endpoints(text, "http://example.com/page", max_candidates=0),
            [],
        )
        media = scanner_mod.find_json_media(
            {
                "a": {"u": "/v.mp4"},
                "b": {"u": "/v.mp4"},
                "bad": "#EXTM3U\n",
            },
            "https://example.com/api",
        )
        self.assertEqual(len(media), 1)
        self.assertEqual(media[0]["path"], ["a", "u"])
        self.assertEqual(media[0]["value"], "https://example.com/v.mp4")

    def test_dynamic_segment_heuristics_and_port_matching(self):
        for static in (
            "watch",
            "how-to-install-windows",
            "user_profile",
            "html5",
            "video1",
            "deadbeef",
            "index.html",
        ):
            self.assertFalse(recipes_mod._is_dynamic_segment(static), static)
        for dynamic in (
            "12345",
            "550e8400-e29b-41d4-a716-446655440000",
            "a1b2c3d4",
            "abc123",
            "video_2024",
        ):
            self.assertTrue(recipes_mod._is_dynamic_segment(dynamic), dynamic)

        explicit = "https://example.com:443/watch/123"
        recipe = {
            "host": "example.com",
            "sample_url": explicit,
            "url_pattern": recipes_mod.build_url_pattern(explicit),
        }
        self.assertIn(":443", recipe["url_pattern"])
        self.assertTrue(recipes_mod.url_matches(recipe, "https://example.com:443/watch/456"))
        self.assertFalse(recipes_mod.url_matches(recipe, "https://example.com/watch/456"))
        self.assertFalse(recipes_mod.url_matches(recipe, "https://example.com:8443/watch/456"))

        nonstd = "https://example.com:8443/w/1"
        recipe2 = {
            "host": "example.com",
            "sample_url": nonstd,
            "url_pattern": recipes_mod.build_url_pattern(nonstd),
        }
        self.assertTrue(recipes_mod.url_matches(recipe2, "https://example.com:8443/w/2"))
        self.assertFalse(recipes_mod.url_matches(recipe2, "https://example.com/w/2"))

    def test_make_endpoint_template_quotes_literal_parts(self):
        page = "https://example.com/watch/a%20b?q=a%20b%26c&name=caf%C3%A9"
        endpoint = (
            "https://example.com/api/a%20b"
            "?q=prefix%20a%20b%26c&name=prefix%20caf%C3%A9"
        )
        template = recipes_mod.make_endpoint_template(endpoint, [page])
        self.assertEqual(
            template,
            "https://example.com/api/{seg:2}"
            "?q=prefix%20{query:q}&name=prefix%20{query:name}",
        )
        rendered = recipes_mod.render_template(
            template,
            "https://example.com/watch/x%20y?q=1%262&name=%E4%B8%AD",
        )
        self.assertEqual(
            rendered,
            "https://example.com/api/x%20y"
            "?q=prefix%201%262&name=prefix%20%E4%B8%AD",
        )

    def test_resolve_recipe_uses_core_make_session(self):
        page_url = "https://example.com/watch/77"
        api_url = "https://example.com/api?id=77"
        recipe = {
            "host": "example.com",
            "source": "api",
            "media_kind": "video",
            "url_pattern": ".*",
            "api_url_template": "https://example.com/api?id={seg:2}",
            "extract": {"type": "json_url", "path": ["data", "url"]},
        }
        fake = _RouteSession(
            {
                api_url: _RouteResponse(
                    headers={"Content-Type": "application/json"},
                    url=api_url,
                    text=json.dumps({"data": {"url": "/media/v.mp4"}}),
                )
            }
        )
        with mock.patch.object(
            recipes_mod.core, "make_session", return_value=fake
        ) as make_session:
            resolved = recipes_mod.resolve_recipe(page_url, recipe=recipe)
        make_session.assert_called_once()
        self.assertEqual(resolved["media_url"], "https://example.com/media/v.mp4")
        self.assertTrue(fake.closed)

    def test_scan_page_api_and_save_recipe_then_replay(self):
        page_url = "https://example.com/watch/12345"
        api_url = "https://example.com/api/play?id=12345"
        media_url = "https://example.com/media/video.mp4"
        api_body = json.dumps(
            {
                "code": 0,
                "data": {"title": "测试视频", "playUrl": "/media/video.mp4"},
            },
            ensure_ascii=False,
        )
        routes = {
            page_url: _RouteResponse(
                headers={"Content-Type": "text/html; charset=utf-8"},
                url=page_url,
                text=(
                    "<html><head><title>页面标题</title>"
                    '<script src="/app.js"></script></head>'
                    '<body><a href="https://other.com/x.mp4">x</a></body></html>'
                ),
            ),
            "https://example.com/app.js": _RouteResponse(
                headers={"Content-Type": "application/javascript"},
                url="https://example.com/app.js",
                text='fetch("/api/play?id=12345");',
            ),
            api_url: _RouteResponse(
                headers={"Content-Type": "application/json"},
                url=api_url,
                text=api_body,
            ),
            media_url: _RouteResponse(
                headers={"Content-Type": "video/mp4", "Content-Length": "620"},
                url=media_url,
                body=b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 600,
            ),
        }
        session = _RouteSession(routes)
        with tempfile.TemporaryDirectory() as tmp:
            report = scanner_mod.scan_url(
                page_url, session, timeout=5, recipe_dir=tmp
            )
            recipe = report["recipe"]
            self.assertIsNotNone(recipe)
            self.assertEqual(recipe["host"], "example.com")
            self.assertEqual(recipe["source"], "api")
            self.assertEqual(recipe["media_kind"], "video")
            self.assertEqual(recipe["title"], "测试视频")
            self.assertEqual(recipe["title_path"], ["data", "title"])
            self.assertEqual(recipe["extract"]["type"], "json_url")
            self.assertEqual(recipe["extract"]["path"], ["data", "playUrl"])
            self.assertIn("{seg:2}", recipe["api_url_template"])
            saved = Path(tmp) / "example.com" / "recipe.json"
            self.assertEqual(Path(report["recipe_path"]), saved)
            self.assertTrue(saved.is_file())
            saved_data = json.loads(saved.read_text(encoding="utf-8"))
            self.assertNotIn("Cookie", json.dumps(saved_data))
            self.assertNotIn("Authorization", json.dumps(saved_data))
            self.assertTrue(scanner_mod.same_site(page_url, page_url))
            self.assertTrue(recipes_mod.url_matches(recipe, page_url))
            self.assertTrue(
                recipes_mod.url_matches(recipe, "https://example.com/watch/99999?x=1")
            )
            self.assertFalse(
                recipes_mod.url_matches(recipe, "https://example.com/other/12345")
            )
            self.assertEqual(
                recipes_mod.render_template(recipe["api_url_template"], page_url),
                api_url,
            )
            loaded = recipes_mod.load_recipe_for_url(page_url, recipes_dir=tmp)
            self.assertEqual(loaded["api_url_template"], recipe["api_url_template"])
            self.assertTrue(
                recipes_mod.has_recipe_for_url(
                    "https://example.com/watch/54321", recipes_dir=tmp
                )
            )
            self.assertEqual(recipes_mod.list_recipes(tmp)[0]["host"], "example.com")

            new_page = "https://example.com/watch/54321"
            new_api = "https://example.com/api/play?id=54321"
            replay_session = _RouteSession(
                {
                    new_api: _RouteResponse(
                        headers={"Content-Type": "application/json"},
                        url=new_api,
                        text=json.dumps(
                            {
                                "data": {
                                    "title": "新视频",
                                    "playUrl": "https://cdn.example.com/new.mp4",
                                }
                            },
                            ensure_ascii=False,
                        ),
                    )
                }
            )
            resolved = recipes_mod.resolve_recipe(
                new_page,
                replay_session,
                recipe=loaded,
                timeout=7,
                headers={"X-Test": "1"},
            )
            self.assertEqual(resolved["media_url"], "https://cdn.example.com/new.mp4")
            self.assertEqual(resolved["m3u8_url"], "https://cdn.example.com/new.mp4")
            self.assertEqual(resolved["title"], "新视频")
            self.assertEqual(resolved["kind"], "video")
            called_url, called_kwargs = replay_session.calls[0]
            self.assertEqual(called_url, new_api)
            self.assertEqual(called_kwargs["timeout"], 7)
            sent_headers = called_kwargs["headers"]
            self.assertEqual(sent_headers["X-Test"], "1")
            self.assertEqual(sent_headers["Referer"], new_page)
            self.assertIn("Accept", sent_headers)

    def test_scan_direct_media_no_media_and_sanitize_recipe(self):
        direct_url = "https://example.com/video.mp4"
        session = _RouteSession(
            {
                direct_url: _RouteResponse(
                    headers={"Content-Type": "video/mp4"},
                    url=direct_url,
                    body=b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 10,
                )
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            report = scanner_mod.scan_url(direct_url, session, recipe_dir=tmp)
            self.assertEqual(report["recipe"]["source"], "direct")
            self.assertEqual(report["recipe"]["media_kind"], "video")
            self.assertEqual(report["recipe"]["extract"]["type"], "page_direct")
            resolved = recipes_mod.resolve_recipe(direct_url, recipe=report["recipe"])
            self.assertEqual(resolved["media_url"], direct_url)
            self.assertIsNone(resolved["m3u8"])

        page_url = "https://example.com/empty"
        no_media_session = _RouteSession(
            {
                page_url: _RouteResponse(
                    headers={"Content-Type": "text/html"},
                    url=page_url,
                    text="<html><body>nothing here</body></html>",
                )
            }
        )
        with tempfile.TemporaryDirectory() as tmp:
            report = scanner_mod.scan_url(page_url, no_media_session, recipe_dir=tmp)
            self.assertIsNone(report["recipe"])
            self.assertIsNone(report["recipe_path"])
            self.assertFalse((Path(tmp) / "example.com").exists())

        with tempfile.TemporaryDirectory() as tmp:
            path = recipes_mod.save_recipe(
                {
                    "host": "example.com",
                    "url_pattern": recipes_mod.build_url_pattern(
                        "https://example.com/v/1"
                    ),
                    "Cookie": "secret=1",
                    "nested": {
                        "Authorization": "Bearer x",
                        "cookies": [1],
                        "safe": "ok",
                    },
                },
                tmp,
            )
            saved = json.loads(path.read_text(encoding="utf-8"))
            self.assertNotIn("Cookie", saved)
            self.assertNotIn("Authorization", saved["nested"])
            self.assertNotIn("cookies", saved["nested"])
            self.assertEqual(saved["nested"]["safe"], "ok")
            self.assertEqual(saved["version"], recipes_mod.RECIPE_VERSION)
            self.assertEqual(path, Path(tmp) / "example.com" / "recipe.json")

    def test_resolve_recipe_variants_and_errors(self):
        recipe = {
            "host": "example.com",
            "source": "api",
            "media_kind": "stream",
            "url_pattern": recipes_mod.build_url_pattern(
                "https://example.com/watch/1"
            ),
            "api_url_template": "https://example.com/api?id={seg:2}",
            "extract": {"type": "json_m3u8", "path": ["data", "hls"]},
        }
        page_url = "https://example.com/watch/77"
        api_url = "https://example.com/api?id=77"
        playlist = "#EXTM3U\n#EXTINF:1,\nhttps://cdn/1.ts\n"
        session = _RouteSession(
            {
                api_url: _RouteResponse(
                    headers={"Content-Type": "application/json"},
                    url=api_url,
                    text=json.dumps({"data": {"hls": playlist, "title": "HLS"}}),
                )
            }
        )
        resolved = recipes_mod.resolve_recipe(page_url, session, recipe=recipe)
        self.assertEqual(resolved["m3u8"], playlist)
        self.assertIsNone(resolved["media_url"])
        self.assertEqual(resolved["title"], "HLS")

        m3u8_url_recipe = dict(recipe)
        m3u8_url_recipe["extract"] = {"type": "json_m3u8", "path": ["data", "hls"]}
        session = _RouteSession(
            {
                api_url: _RouteResponse(
                    headers={"Content-Type": "application/json"},
                    url=api_url,
                    text=json.dumps({"data": {"hls": "/live/a.m3u8"}}),
                )
            }
        )
        resolved = recipes_mod.resolve_recipe(page_url, session, recipe=m3u8_url_recipe)
        self.assertEqual(resolved["m3u8_url"], "https://example.com/live/a.m3u8")
        self.assertIsNone(resolved["m3u8"])

        direct_recipe = {
            "host": "example.com",
            "source": "direct",
            "media_kind": "video",
            "url_pattern": recipes_mod.build_url_pattern(
                "https://example.com/watch/1"
            ),
            "title": "直链",
        }
        resolved = recipes_mod.resolve_recipe(
            "https://example.com/watch/88", recipe=direct_recipe
        )
        self.assertEqual(resolved["media_url"], "https://example.com/watch/88")
        self.assertEqual(resolved["title"], "直链")

        with self.assertRaises(recipes_mod.RecipeError):
            recipes_mod.resolve_recipe(page_url, recipe=None, recipes_dir="/nonexistent")
        with self.assertRaises(recipes_mod.RecipeError):
            recipes_mod.render_template(
                "https://example.com/api/{seg:9}", page_url
            )
        bad_session = _RouteSession(
            {api_url: _RouteResponse(status_code=500, url=api_url)}
        )
        with self.assertRaises(recipes_mod.RecipeError):
            recipes_mod.resolve_recipe(page_url, bad_session, recipe=recipe)

    def test_video_download_reuses_saved_recipe(self):
        observed = {}

        def fake_run(cmd, capture=False):
            observed["cmd"] = list(cmd)
            input_arg = cmd[cmd.index("-i") + 1]
            observed["input"] = input_arg
            observed["exists"] = Path(input_arg).is_file()
            observed["content"] = Path(input_arg).read_text(encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0)

        recipe = {
            "host": "example.com",
            "source": "api",
            "media_kind": "stream",
            "url_pattern": ".*",
            "api_url_template": "https://example.com/api?id={seg:2}",
            "extract": {"type": "json_m3u8", "path": ["data", "hls"]},
        }
        resolved = {
            "provider": "recipe",
            "kind": "stream",
            "title": "配方视频",
            "m3u8": "#EXTM3U\n#EXTINF:3,\nhttps://cdn/seg.ts\n",
            "m3u8_url": None,
            "media_url": None,
        }
        with tempfile.TemporaryDirectory() as out:
            with mock.patch.object(
                media_mod.recipes_mod, "load_recipe_for_url", return_value=recipe
            ) as load, mock.patch.object(
                media_mod.recipes_mod, "resolve_recipe", return_value=resolved
            ) as resolve, mock.patch.object(
                media_mod, "run_command", fake_run
            ), mock.patch.object(
                media_mod, "require_bin", lambda name: "ffmpeg"
            ), mock.patch.object(
                core_mod, "log", lambda msg: None
            ):
                ok = ct.video_download_urls(
                    ["https://example.com/watch/999"],
                    ct.DownloadOptions(out_dir=out),
                    method="yt-dlp",
                )
            self.assertTrue(ok)
            load.assert_called_once()
            resolve.assert_called_once()
            self.assertEqual(Path(observed["input"]).suffix, ".m3u8")
            self.assertTrue(observed["exists"])
            self.assertIn("#EXTM3U", observed["content"])
            self.assertIn("-protocol_whitelist", observed["cmd"])
            self.assertNotIn("yt-dlp", observed["cmd"])
            self.assertTrue(observed["cmd"][-1].endswith("配方视频.mp4"))
            self.assertFalse(Path(observed["input"]).exists())

    def test_scan_cli_and_auto_recipe_reuse(self):
        with tempfile.TemporaryDirectory() as tmp:
            url = "https://example.com/watch/2468"
            args = cli_mod.build_parser().parse_args(
                [
                    "scan",
                    url,
                    "--recipe-dir",
                    tmp,
                    "--no-save",
                    "--no-scripts",
                    "--max-scripts",
                    "3",
                    "--max-candidates",
                    "5",
                ]
            )
            self.assertIs(args.func, cli_mod.cmd_scan)
            self.assertEqual(args.recipe_dir, tmp)
            self.assertTrue(args.no_save)
            self.assertTrue(args.no_scripts)
            self.assertEqual(args.max_scripts, 3)
            self.assertEqual(args.max_candidates, 5)

            logs = LogCapture()
            fake_report = {
                "endpoints": [{"kind": "video"}],
                "found_results": [
                    {"kind": "video", "url": "https://example.com/v.mp4", "source": "api"}
                ],
                "recipe": {
                    "host": "example.com",
                    "media_kind": "video",
                    "source": "api",
                    "api_url_template": "https://example.com/api?id={seg:2}",
                    "extract": {"path": ["data", "url"]},
                },
                "recipe_path": None,
            }
            with mock.patch.object(
                cli_mod.scanner_mod, "scan_url", return_value=fake_report
            ) as scan, mock.patch.object(cli_mod, "log", logs):
                args.func(args)
            scan.assert_called_once()
            call_kwargs = scan.call_args.kwargs
            self.assertEqual(scan.call_args.args[0], url)
            self.assertEqual(call_kwargs["recipe_dir"], tmp)
            self.assertFalse(call_kwargs["save"])
            self.assertFalse(call_kwargs["fetch_scripts"])
            self.assertEqual(call_kwargs["max_scripts"], 3)
            self.assertEqual(call_kwargs["max_candidates"], 5)
            self.assertIn("未写入文件", logs.text)
            self.assertIn("https://example.com/v.mp4", logs.text)

            recipe = {
                "host": "example.com",
                "source": "api",
                "media_kind": "video",
                "url_pattern": recipes_mod.build_url_pattern(url),
                "api_url_template": "https://example.com/api?id={seg:2}",
                "extract": {"type": "json_url", "path": ["data", "url"]},
            }
            recipes_mod.save_recipe(recipe, tmp)
            info = {
                "kind": "page",
                "final_url": url,
                "size": 0,
                "content_type": "text/html",
                "filename": "watch.html",
            }
            calls = []

            def fake_download(urls, opts, **kwargs):
                calls.append((list(urls), kwargs))
                return core_mod.DownloadResult(True, 1, 0)

            auto_args = cli_mod.build_parser().parse_args(["auto", url])
            with mock.patch.dict(
                os.environ, {"CRAWLER_RECIPES_DIR": tmp}
            ), mock.patch.object(
                cli_mod, "analyze_url", return_value=info
            ), mock.patch.object(
                cli_mod, "video_download_urls", fake_download
            ), mock.patch.object(
                cli_mod,
                "ensure_ytdlp",
                side_effect=AssertionError("不应调用 yt-dlp"),
            ), mock.patch.object(
                cli_mod, "scrape_page_media"
            ) as scrape, mock.patch.object(
                core_mod, "log", lambda msg: None
            ):
                cli_mod.cmd_auto(auto_args)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], [url])
            self.assertEqual(calls[0][1]["method"], "ffmpeg")
            scrape.assert_not_called()


# ============================ DNS over HTTPS 回退 ============================
class TestDnsFallback(unittest.TestCase):
    def test_is_direct_http_media(self):
        self.assertTrue(media_mod._is_direct_http_media("https://x/a.mp4"))
        self.assertFalse(media_mod._is_direct_http_media("https://x/a.m3u8"))
        self.assertFalse(media_mod._is_direct_http_media("https://x/a.mpd"))
        self.assertFalse(media_mod._is_direct_http_media("ftp://x/a.mp4"))

    def test_resolve_uses_doh_and_cache(self):
        dns_mod._cache.clear()
        calls: list[str] = []

        class Resp:
            status_code = 200

            def json(self):
                return {"Answer": [{"type": 5, "data": "cdn.example."}, {"type": 1, "data": "1.2.3.4"}]}

        def fake_get(url, **kwargs):
            calls.append(url)
            return Resp()

        with mock.patch.object(dns_mod.requests, "get", fake_get):
            self.assertEqual(dns_mod.resolve("doh-test.example"), "1.2.3.4")
            self.assertEqual(dns_mod.resolve("doh-test.example"), "1.2.3.4")
        self.assertEqual(len(calls), 1)

    def test_doh_getaddrinfo_restores_socket(self):
        before = socket.getaddrinfo
        with dns_mod.doh_getaddrinfo():
            self.assertIsNot(socket.getaddrinfo, before)
        self.assertIs(socket.getaddrinfo, before)

    def test_fetch_media_rejects_html_and_cleans_temp(self):
        class Resp:
            status_code = 200
            headers = {"content-type": "text/html; charset=utf-8"}

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def iter_content(self, chunk_size):
                return iter([b"<html></html>"])

        class Sess:
            headers: dict[str, str] = {}

            def get(self, *args, **kwargs):
                return Resp()

            def close(self):
                pass

        opts = mock.Mock(cookie_file=None, timeout=10)
        opts.session.return_value = Sess()
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(
                media_mod._fetch_media_to_temp("https://x/a.mp4", Path(tmp), opts)
            )
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_fetch_media_catches_non_requests_errors(self):
        class Sess:
            headers: dict[str, str] = {}

            def close(self):
                pass

        opts = mock.Mock(cookie_file=None, timeout=10, stealth="auto")
        opts.session.return_value = Sess()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(
                    media_mod.stealth_bridge, "download",
                    side_effect=RuntimeError("stealth boom"),
                ), mock.patch.object(media_mod, "log"):
            self.assertIsNone(
                media_mod._fetch_media_to_temp("https://x/a.mp4", Path(tmp), opts)
            )
            self.assertEqual(list(Path(tmp).iterdir()), [])


# ============================ 音乐下载 ============================
class TestMusicDownload(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name)
        self.cmds: list[list[str]] = []
        self.log = LogCapture()

    def tearDown(self):
        self.tmp.cleanup()

    def _run(self, urls=None, results=None, ffprobe=True, opts=None, **kwargs):
        urls = urls or ["https://music.163.com/song?id=1"]
        results = results if results is not None else [0]

        def fake_run(cmd, capture=False):
            self.cmds.append(list(cmd))
            return subprocess.CompletedProcess(cmd, results[min(len(self.cmds) - 1, len(results) - 1)])

        def fake_resolve(name, cfg=None):
            if name == "ffmpeg":
                return "ffmpeg"
            if name == "ffprobe":
                return "ffprobe" if ffprobe else None
            return None

        with mock.patch.object(media_mod, "ensure_ytdlp", lambda: True), \
                mock.patch.object(media_mod, "resolve_bin", fake_resolve), \
                mock.patch.object(dl_mod, "resolve_bin", fake_resolve), \
                mock.patch.object(media_mod, "run_command", fake_run), \
                mock.patch.object(core_mod, "log", self.log):
            ok = ct.music_download(
                urls, opts or ct.DownloadOptions(out_dir=self.out), **kwargs
            )
        return ok

    def test_default_command(self):
        self.assertTrue(self._run(ffprobe=False))
        cmd = self.cmds[0]
        self.assertIn("--no-playlist", cmd)
        self.assertEqual(cmd[-1], "https://music.163.com/song?id=1")
        self.assertIn("--embed-metadata", cmd)
        self.assertIn("--embed-thumbnail", cmd)
        self.assertIn("mp3", cmd)
        outtmpl = cmd[cmd.index("-o") + 1]
        self.assertIn("%(artist,uploader,channel)s - %(title)s.%(ext)s", outtmpl)
        # 始终记录实际落盘文件, 用于统计成功数量与试听检测
        self.assertIn("--print-to-file", cmd)

    def test_normalizes_qq_ryqq_v2_url(self):
        self.assertTrue(
            self._run(
                urls=[
                    "https://y.qq.com/n/ryqq_v2/songDetail/000IiOz230VY2Z?from=1"
                ],
                ffprobe=False,
            )
        )
        self.assertEqual(
            self.cmds[0][-1],
            "https://y.qq.com/n/ryqq/songDetail/000IiOz230VY2Z?from=1",
        )
        self.cmds.clear()
        self.assertTrue(self._run(urls=["https://example.com/a.mp3"], ffprobe=False))
        self.assertEqual(self.cmds[0][-1], "https://example.com/a.mp3")

    def test_playlist_and_name_templates(self):
        self.assertTrue(self._run(ffprobe=False, playlist=True))
        self.assertIn("--yes-playlist", self.cmds[0])
        self.assertIn("%(playlist_index)02d - %(title)s.%(ext)s", self.cmds[0][self.cmds[0].index("-o") + 1])

        self.cmds.clear()
        self.assertTrue(self._run(ffprobe=False, name="我的歌"))
        self.assertTrue(self.cmds[0][self.cmds[0].index("-o") + 1].endswith("我的歌.%(ext)s"))

    def test_flags(self):
        self.assertTrue(self._run(ffprobe=False, audio_format="wav", embed_metadata=False, embed_thumbnail=True))
        cmd = self.cmds[0]
        self.assertNotIn("--embed-metadata", cmd)
        self.assertNotIn("--embed-thumbnail", cmd)  # wav 不嵌封面
        self.assertIn("wav", cmd)

    def test_preview_detection(self):
        target = self.out / "x.mp3"
        target.write_bytes(b"x")

        def fake_run(cmd, capture=False):
            self.cmds.append(list(cmd))
            info = Path(cmd[cmd.index("--print-to-file") + 2])
            info.write_text(f"187.0\x1f{target}\x1ftitle | pipe\n", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0)

        def fake_resolve(name, cfg=None):
            return {"ffmpeg": "ffmpeg", "ffprobe": "ffprobe"}.get(name)

        with mock.patch.object(media_mod, "ensure_ytdlp", lambda: True), \
                mock.patch.object(media_mod, "resolve_bin", fake_resolve), \
                mock.patch.object(media_mod, "run_command", fake_run), \
                mock.patch.object(dl_mod, "_probe_duration", lambda p, probe=None: 30.0), \
                mock.patch.object(core_mod, "log", self.log):
            ok = ct.music_download(
                ["https://music.163.com/song?id=1"], ct.DownloadOptions(out_dir=self.out)
            )

        self.assertTrue(ok)
        template = self.cmds[0][self.cmds[0].index("--print-to-file") + 1]
        self.assertIn("\x1f", template)
        self.assertIn("试听片段", self.log.text)
        self.assertIn("title | pipe", self.log.text)
        info_files = list(Path(tempfile.gettempdir()).glob("crawler_music_*.txt"))
        self.assertFalse(any("187.0" in p.read_text(encoding="utf-8", errors="ignore") for p in info_files))

    def test_failure_cleans_temp_and_returns_false(self):
        self.assertFalse(self._run(results=[1], ffprobe=True))
        self.assertIn("音乐下载失败", self.log.text)

    def test_cookie_retry_keeps_urls_at_end(self):
        with mock.patch.object(media_mod, "_browser_available", lambda b: True), \
                mock.patch.object(media_mod, "_browser_running", lambda b: False):
            ok = self._run(urls=["https://x/a", "https://x/b"], results=[1, 0], ffprobe=False)
        self.assertTrue(ok)
        self.assertEqual(len(self.cmds), 2)
        first, second = self.cmds
        self.assertEqual(
            second,
            first[:-2] + ["--cookies-from-browser", "edge", "https://x/a", "https://x/b"],
        )

    def test_per_url_cookie_profiles_split_downloads(self):
        netease = self.out / "netease.txt"
        qq = self.out / "qq.txt"
        netease.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        qq.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
        opts = ct.DownloadOptions(
            out_dir=self.out,
            cookie_profiles={
                "netease": {"cookie_file": str(netease)},
                "qq": {"cookie_file": str(qq)},
            },
        )
        urls = [
            "https://music.163.com/song?id=1",
            "https://y.qq.com/n/ryqq/songDetail/000IiOz230VY2Z",
        ]
        self.assertTrue(self._run(urls=urls, opts=opts, ffprobe=False))
        self.assertEqual(len(self.cmds), 2)
        self.assertEqual(self.cmds[0][-1], urls[0])
        self.assertEqual(self.cmds[1][-1], urls[1])
        self.assertEqual(self.cmds[0][self.cmds[0].index("--cookies") + 1], str(netease))
        self.assertEqual(self.cmds[1][self.cmds[1].index("--cookies") + 1], str(qq))

    def test_qq_music_missing_cookie_domain_retries_browser(self):
        cookie = self.out / "cookies.txt"
        cookie.write_text(
            "# Netscape HTTP Cookie File\n.douyin.com\tTRUE\t/\tFALSE\t0\tx\ty\n",
            encoding="utf-8",
        )
        opts = ct.DownloadOptions(out_dir=self.out, cookie_file=str(cookie))
        with mock.patch.object(media_mod, "_browser_available", lambda b: b == "edge"), \
                mock.patch.object(media_mod, "_browser_running", lambda b: False):
            ok = self._run(
                urls=["https://y.qq.com/n/ryqq/songDetail/000IiOz230VY2Z"],
                results=[1, 0],
                ffprobe=False,
                opts=opts,
            )
        self.assertTrue(ok)
        self.assertEqual(len(self.cmds), 2)
        self.assertIn("--cookies", self.cmds[0])
        self.assertEqual(
            self.cmds[1][self.cmds[1].index("--cookies-from-browser") + 1],
            "edge",
        )
        self.assertEqual(
            self.cmds[1][-1],
            "https://y.qq.com/n/ryqq/songDetail/000IiOz230VY2Z",
        )

    def test_qq_music_cookie_diagnostics(self):
        url = ["https://y.qq.com/n/ryqq/songDetail/000IiOz230VY2Z"]
        only_douyin = self.out / "douyin.json"
        only_douyin.write_text(
            json.dumps([
                {"name": "sessionid", "value": "x", "domain": ".douyin.com", "path": "/"}
            ]),
            encoding="utf-8",
        )
        opts = ct.DownloadOptions(out_dir=self.out, cookie_file=str(only_douyin))
        with mock.patch.object(media_mod, "_browser_available", lambda b: False):
            self.assertFalse(
                self._run(urls=url, results=[1], ffprobe=False, opts=opts)
            )
        self.assertIn("不包含 qq.com 域", self.log.text)
        self.assertIn("douyin.com", self.log.text)
        self.assertIn("登录 https://y.qq.com", self.log.text)
        self.cmds.clear()
        self.log.lines.clear()

        incomplete = self.out / "qq.txt"
        incomplete.write_text(
            "# Netscape HTTP Cookie File\n"
            ".qq.com\tTRUE\t/\tFALSE\t0\tuin\t123\n",
            encoding="utf-8",
        )
        opts = ct.DownloadOptions(out_dir=self.out, cookie_file=str(incomplete))
        with mock.patch.object(media_mod, "_browser_available", lambda b: False):
            self.assertFalse(
                self._run(urls=url, results=[1], ffprobe=False, opts=opts)
            )
        self.assertIn("缺少 QQ 音乐登录字段: fqm_pvqid", self.log.text)
        self.cmds.clear()
        self.log.lines.clear()

        complete = self.out / "qq_login.txt"
        complete.write_text(
            "# Netscape HTTP Cookie File\n"
            ".qq.com\tTRUE\t/\tFALSE\t0\tuin\t123\n"
            ".qq.com\tTRUE\t/\tFALSE\t0\tfqm_pvqid\tpv\n",
            encoding="utf-8",
        )
        opts = ct.DownloadOptions(out_dir=self.out, cookie_file=str(complete))
        self.assertFalse(self._run(urls=url, results=[1], ffprobe=False, opts=opts))
        self.assertEqual(len(self.cmds), 1)
        self.assertIn("VIP/付费单曲", self.log.text)
        self.assertIn("相应权限", self.log.text)
        self.assertIn("Cookie 已过期", self.log.text)

    def test_success_count_uses_actual_printed_files(self):
        def fake_run(cmd, capture=False):
            self.cmds.append(list(cmd))
            info = Path(cmd[cmd.index("--print-to-file") + 2])
            info.write_text(
                "180.0\x1f/a.mp3\x1fa\n200.0\x1f/b.mp3\x1fb\n", encoding="utf-8"
            )
            return subprocess.CompletedProcess(cmd, 0)

        with mock.patch.object(media_mod, "ensure_ytdlp", lambda: True), \
                mock.patch.object(media_mod, "resolve_bin", lambda name, cfg=None: name), \
                mock.patch.object(media_mod, "run_command", fake_run), \
                mock.patch.object(core_mod, "log", self.log):
            res = ct.music_download(
                ["https://music.163.com/playlist?id=1"],
                ct.DownloadOptions(out_dir=self.out),
                detect_preview=False,
            )
        self.assertTrue(res.ok)
        self.assertEqual((res.succeeded, res.failed), (2, 0))


# ============================ 试听片段提示 ============================
class TestWarnPreviewClips(unittest.TestCase):
    def _warn(self, line, duration):
        log = LogCapture()
        with tempfile.TemporaryDirectory() as tmp:
            info = Path(tmp) / "info.txt"
            info.write_text(line + "\n", encoding="utf-8")
            with mock.patch.object(dl_mod, "resolve_bin", lambda n, cfg=None: "ffprobe"), \
                    mock.patch.object(dl_mod, "_probe_duration", lambda p, probe=None: duration), \
                    mock.patch.object(core_mod, "log", log):
                ct._warn_preview_clips(info)
        return log.text

    def test_short_clip_warned(self):
        text = self._warn("187.0\x1fC:/m/a.mp3\x1f歌名 | 带竖线", 30.0)
        self.assertIn("试听片段", text)
        self.assertIn("实际 30.0s / 完整 187.0s", text)
        self.assertIn("歌名 | 带竖线", text)

    def test_full_length_silent(self):
        self.assertEqual(self._warn("187.0\x1fC:/m/a.mp3\x1ft", 187.0), "")

    def test_na_duration_ignored(self):
        self.assertEqual(self._warn("NA\x1fC:/m/a.mp3\x1ft", 30.0), "")


# ============================ Cookie 文件 ============================
class TestCookieFile(unittest.TestCase):
    def test_json_to_netscape_creates_unique_temp(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "cookies.json"
            src.write_text(
                json.dumps([
                    {"name": "MUSIC_U", "value": "abc", "domain": ".music.163.com",
                     "path": "/", "secure": True, "hostOnly": False,
                     "expirationDate": 1900000000},
                    {"name": "", "value": "skip", "domain": ".x.com"},
                ]),
                encoding="utf-8",
            )
            first = ct.normalize_cookie_file(str(src))
            second = ct.normalize_cookie_file(str(src))
            try:
                self.assertNotEqual(first, second)
                text = Path(first).read_text(encoding="utf-8")
                self.assertTrue(text.startswith("# Netscape HTTP Cookie File"))
                self.assertIn("MUSIC_U", text)
                self.assertIn(".music.163.com", text)
                self.assertNotIn("skip", text)
                self.assertEqual(len([ln for ln in text.splitlines() if ln and not ln.startswith("#")]), 1)
                self.assertEqual(text, Path(second).read_text(encoding="utf-8"))
            finally:
                Path(first).unlink(missing_ok=True)
                Path(second).unlink(missing_ok=True)

    def test_json_to_netscape_string_host_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "cookies.json"
            src.write_text(
                json.dumps([
                    {"name": "HOSTONLY", "value": "1", "domain": ".example.com",
                     "hostOnly": "true"},
                    {"name": "DOMAIN", "value": "2", "domain": ".example.com",
                     "hostOnly": "false"},
                    {"name": "DEFAULT", "value": "3", "domain": ".example.com"},
                ]),
                encoding="utf-8",
            )
            out = ct.normalize_cookie_file(str(src))
            try:
                rows = {
                    parts[5]: parts for parts in (
                        ln.split("\t") for ln in Path(out).read_text(encoding="utf-8").splitlines()
                        if ln and not ln.startswith("#")
                    )
                }
                self.assertEqual(rows["HOSTONLY"][1], "FALSE")
                self.assertEqual(rows["DOMAIN"][1], "TRUE")
                self.assertEqual(rows["DEFAULT"][1], "TRUE")
            finally:
                Path(out).unlink(missing_ok=True)

    def test_load_cookie_dict_domain_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "cookies.json"
            src.write_text(
                json.dumps([
                    {"name": "a", "value": "1", "domain": ".douyin.com"},
                    {"name": "b", "value": "2", "domain": "live.douyin.com"},
                    {"name": "c", "value": "3", "domain": "notdouyin.com"},
                    {"name": "d", "value": "4", "domain": "douyin.com.evil.com"},
                ]),
                encoding="utf-8",
            )
            self.assertEqual(
                ct.load_cookie_dict(str(src), domains=("douyin",)),
                {"a": "1", "b": "2"},
            )
            self.assertEqual(ct.load_cookie_dict(str(src)), {
                "a": "1", "b": "2", "c": "3", "d": "4",
            })

    def test_netscape_passthrough(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "cookies.txt"
            src.write_text("# Netscape HTTP Cookie File\n", encoding="utf-8")
            self.assertEqual(ct.normalize_cookie_file(str(src)), str(src))

    def test_cookie_domains_json_and_netscape(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "cookies.json"
            src.write_text(
                json.dumps([
                    {"name": "a", "value": "1", "domain": ".y.qq.com"},
                    {"name": "b", "value": "2", "domain": ".douyin.com"},
                    {"name": "", "domain": ".skip.com"},
                ]),
                encoding="utf-8",
            )
            self.assertEqual(
                ct.cookie_domains(str(src)), ["douyin.com", "y.qq.com"]
            )
            txt = Path(tmp) / "cookies.txt"
            txt.write_text(
                "# Netscape HTTP Cookie File\n"
                "#HttpOnly_.y.qq.com\tTRUE\t/\tFALSE\t0\tuin\t1\n"
                ".qq.com\tTRUE\t/\tFALSE\t0\tx\t2\n",
                encoding="utf-8",
            )
            self.assertEqual(
                ct.cookie_domains(str(txt)), ["qq.com", "y.qq.com"]
            )
            self.assertEqual(
                ct.cookie_domains(str(Path(tmp) / "missing.txt")), []
            )

    def test_cookie_site_mapping_and_detection(self):
        self.assertEqual(ct.cookie_site_options()[0], ("通用", "general"))
        self.assertIn(("抖音", "douyin"), ct.cookie_site_options())
        self.assertEqual(ct.normalize_cookie_site("b站"), "bilibili")
        self.assertEqual(ct.normalize_cookie_site("unknown"), "general")
        self.assertEqual(ct.cookie_site_label("qq"), "QQ 音乐")
        self.assertEqual(
            ct.cookie_site_for_url("https://www.douyin.com/video/1"), "douyin"
        )
        self.assertEqual(
            ct.cookie_site_for_url("https://y.qq.com/n/ryqq/songDetail/1"), "qq"
        )
        self.assertEqual(ct.cookie_site_for_url("https://example.com/x"), "")
        self.assertEqual(ct.cookie_site_for_source("bilibili"), "bilibili")
        self.assertEqual(ct.cookie_site_for_source("all"), "")
        self.assertEqual(ct.cookie_site_for_source("github"), "")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dy = root / "cookies_douyin.json"
            dy.write_text(
                json.dumps([{"name": "sid", "value": "1", "domain": ".douyin.com"}]),
                encoding="utf-8",
            )
            bili = root / "cookies.txt"
            bili.write_text(
                "# Netscape HTTP Cookie File\n"
                ".bilibili.com\tTRUE\t/\tFALSE\t0\tSESSDATA\tabc\n",
                encoding="utf-8",
            )
            by_name = root / "qq_music.json"
            by_name.write_text("[]", encoding="utf-8")
            self.assertEqual(ct.detect_cookie_site(str(dy)), "douyin")
            self.assertEqual(ct.detect_cookie_site(str(bili)), "bilibili")
            self.assertEqual(ct.detect_cookie_site(str(by_name)), "qq")
            self.assertEqual(ct.detect_cookie_site(text="kugou"), "kugou")
            self.assertEqual(
                ct.detect_cookie_site(str(root / "unknown.txt")), "general"
            )

    def test_merge_cookie_profiles_and_download_options_site_resolution(self):
        profiles = ct.merge_cookie_profiles(
            ["douyin=a=1; b=2"],
            ["bilibili=c:\\bili.txt"],
            ["qq=edge"],
            base={"netease": {"cookie": "MUSIC_U=x"}, "empty": {"cookie": ""}},
        )
        self.assertEqual(profiles["douyin"]["cookie"], "a=1; b=2")
        self.assertEqual(profiles["bilibili"]["cookie_file"], "c:\\bili.txt")
        self.assertEqual(profiles["qq"]["cookies_from_browser"], "edge")
        self.assertEqual(profiles["netease"]["cookie"], "MUSIC_U=x")
        self.assertNotIn("empty", profiles)
        parser = cli_mod.build_parser()
        args = parser.parse_args([
            "auto",
            "https://www.douyin.com/video/1",
            "--cookie-profile",
            "douyin=sid=1",
            "--cookie-profile-file",
            "bilibili=C:/bili.txt",
            "--cookie-profile-browser",
            "qq=edge",
        ])
        opts = core_mod.DownloadOptions.from_args(args)
        self.assertEqual(opts.cookie_profiles["douyin"]["cookie"], "sid=1")
        dy = opts.for_url("https://www.douyin.com/video/1")
        self.assertEqual(dy.cookie, "sid=1")
        self.assertEqual(dy.cookie_profiles, {})
        bili = opts.for_site("bilibili")
        self.assertEqual(bili.cookie_file, "C:/bili.txt")
        self.assertIsNone(bili.cookie)
        unknown = opts.for_url("https://example.com/a")
        self.assertIs(unknown, opts)
        general_opts = core_mod.DownloadOptions.from_args(parser.parse_args([
            "auto", "https://example.com/a", "--cookie-profile", "general=g=1",
        ]))
        self.assertEqual(general_opts.for_url("https://example.com/a").cookie, "g=1")
        fallback = core_mod.DownloadOptions(
            cookie="legacy=1",
            cookie_profiles={"netease": {"cookie": "MUSIC_U=x"}},
        )
        self.assertEqual(fallback.for_url("https://y.qq.com/").cookie, "legacy=1")
        self.assertEqual(fallback.for_site("netease").cookie, "MUSIC_U=x")

    def test_missing_file(self):
        missing = str(Path(tempfile.gettempdir()) / "definitely-not-here-cookies.json")
        self.assertEqual(ct.normalize_cookie_file(missing), missing)


# ============================ 探测函数 ============================
class TestProbeDownload(unittest.TestCase):
    def test_range_206(self):
        resp = FakeResponse(206, {"Content-Range": "bytes 0-0/1000", "ETag": "e"})
        info = ct.probe_download(FakeSession(get=resp), "https://x/f", 5)
        self.assertEqual(info["total"], 1000)
        self.assertTrue(info["range"])
        self.assertEqual(info["etag"], "e")

    def test_range_416(self):
        resp = FakeResponse(416, {"Content-Range": "bytes */500"})
        info = ct.probe_download(FakeSession(get=resp), "https://x/f", 5)
        self.assertEqual(info["total"], 500)
        self.assertTrue(info["range"])

    def test_no_range_200(self):
        resp = FakeResponse(200, {"Content-Length": "1234"})
        info = ct.probe_download(FakeSession(get=resp), "https://x/f", 5)
        self.assertEqual(info["total"], 1234)
        self.assertFalse(info["range"])

    def test_get_fails_falls_back_to_head(self):
        head = FakeResponse(200, {"Content-Length": "42", "Accept-Ranges": "bytes"})
        info = ct.probe_download(
            FakeSession(get_exc=RuntimeError("boom"), head=head), "https://x/f", 5
        )
        self.assertEqual(info["total"], 42)
        self.assertTrue(info["range"])

    def test_head_error_status_not_trusted(self):
        head = FakeResponse(404, {"Content-Length": "99", "Accept-Ranges": "bytes"})
        info = ct.probe_download(
            FakeSession(get_exc=RuntimeError("boom"), head=head), "https://x/f", 5
        )
        self.assertEqual(info["total"], 0)
        self.assertFalse(info["range"])


class TestDownloaderResume(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def _ctx(self, total=0, keep_parts=False, content=b"0123456789"):
        out = self.dir / "f.bin"
        if content is not None:
            out.write_bytes(content)
        return dl_mod._DownloadCtx(
            url="https://x/f", output=out, total=total, range_ok=True,
            etag=None, last_modified=None, headers=None, cookie=None,
            proxy=None, timeout=5.0, retries=0, ua=None, parts=1,
            keep_parts=keep_parts, limiter=dl_mod.RateLimiter(0),
            state_path=Path(str(out) + dl_mod._STATE_SUFFIX),
        )

    def _run_single(self, ctx, responses):
        class SeqSession:
            def get(self, url, **kw):
                return responses.pop(0)

            def close(self):
                pass

        with mock.patch.object(dl_mod, "make_session", lambda *a, **k: SeqSession()), \
                mock.patch.object(dl_mod, "tqdm", lambda *a, **k: DummyBar()), \
                mock.patch.object(core_mod, "log", lambda m: None):
            return dl_mod._download_single(ctx)

    def test_fail_state_removes_state_without_keep_parts(self):
        ctx = self._ctx()
        dl_mod._save_state(ctx.state_path, {"url": "x"})
        dl_mod._fail_state(ctx, "single")
        self.assertFalse(ctx.state_path.exists())
        # 单线程残片保留, 下次可按文件大小续传
        self.assertTrue(ctx.output.exists())

    def test_fail_state_keeps_state_with_keep_parts(self):
        ctx = self._ctx(keep_parts=True)
        dl_mod._fail_state(ctx, "single")
        self.assertTrue(ctx.state_path.exists())

    def test_fail_state_multi_drops_preallocated_file(self):
        ctx = self._ctx(total=10, content=b"\0" * 10)
        dl_mod._save_state(ctx.state_path, {"url": "x"})
        dl_mod._fail_state(ctx, "multi", 10, {0})
        self.assertFalse(ctx.state_path.exists())
        # 预分配文件大小等于总长, 没有状态会被误判为已完成, 必须删除
        self.assertFalse(ctx.output.exists())

    def test_single_416_larger_local_restarts(self):
        ctx = self._ctx(total=0, content=b"x" * 100)
        ok = self._run_single(ctx, [
            FakeResponse(416, {"Content-Range": "bytes */50"}),
            FakeResponse(200, {}, text="abc"),
        ])
        self.assertTrue(ok)
        self.assertEqual(ctx.output.read_bytes(), b"abc")

    def test_single_416_equal_size_marks_complete(self):
        ctx = self._ctx(total=0, content=b"x" * 50)
        ok = self._run_single(ctx, [FakeResponse(416, {"Content-Range": "bytes */50"})])
        self.assertTrue(ok)
        self.assertEqual(ctx.output.read_bytes(), b"x" * 50)

    def test_multi_preallocation_error_returns_false(self):
        ctx = self._ctx(total=100, content=b"x" * 10)
        messages: list[str] = []
        with mock.patch("builtins.open", side_effect=OSError("disk full")), \
                mock.patch.object(dl_mod, "log", messages.append):
            ok = dl_mod._download_multi(ctx, None)
        self.assertFalse(ok)
        self.assertFalse(ctx.output.exists())
        self.assertFalse(ctx.state_path.exists())
        self.assertTrue(any("disk full" in m for m in messages), messages)


class TestAnalyzeUrl(unittest.TestCase):
    def _analyze(self, head=None, get=None, head_exc=None):
        return ct.analyze_url("https://x.com/a", FakeSession(head=head, get=get, head_exc=head_exc), 5)

    def test_image(self):
        info = self._analyze(head=FakeResponse(200, {"Content-Type": "image/jpeg"}))
        self.assertEqual(info["kind"], "image")

    def test_video(self):
        info = self._analyze(head=FakeResponse(200, {"Content-Type": "video/mp4"}))
        self.assertEqual(info["kind"], "video")

    def test_page(self):
        info = self._analyze(head=FakeResponse(200, {"Content-Type": "text/html; charset=utf-8"}))
        self.assertEqual(info["kind"], "page")

    def test_file(self):
        info = self._analyze(head=FakeResponse(200, {"Content-Type": "application/zip"}))
        self.assertEqual(info["kind"], "file")

    def test_stream(self):
        info = self._analyze(
            head=FakeResponse(200, {"Content-Type": "application/vnd.apple.mpegurl"})
        )
        self.assertEqual(info["kind"], "stream")

    def test_head_rejected_falls_back_to_get(self):
        get = FakeResponse(200, {"Content-Type": "video/mp4"})
        info = self._analyze(head=FakeResponse(405, {}), get=get)
        self.assertEqual(info["kind"], "video")

    def test_attachment_html_is_file(self):
        info = self._analyze(
            head=FakeResponse(
                200,
                {
                    "Content-Type": "text/html",
                    "Content-Disposition": 'attachment; filename="page.html"',
                },
            )
        )
        self.assertEqual(info["kind"], "file")
        self.assertEqual(info["filename"], "page.html")


# ============================ 配置 ============================
class TestConfig(unittest.TestCase):
    def test_save_and_autodetect(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "cfg.json"
            parser = ct.build_parser()
            args = parser.parse_args(["config", "--ffmpeg", "C:/ff/ffmpeg.exe"])
            with mock.patch.object(core_mod, "CONFIG_FILE", cfg_file), \
                    mock.patch.object(cli_mod, "resolve_bin", lambda n, cfg=None: f"C:/ff/{n}.exe"), \
                    mock.patch.object(core_mod, "log"):
                ct.cmd_config(args)
            self.assertEqual(json.loads(cfg_file.read_text(encoding="utf-8"))["ffmpeg"], "C:/ff/ffmpeg.exe")

            args = parser.parse_args(["config", "--autodetect"])
            with mock.patch.object(core_mod, "CONFIG_FILE", cfg_file), \
                    mock.patch.object(cli_mod, "resolve_bin", lambda n, cfg=None: f"C:/auto/{n}.exe"), \
                    mock.patch.object(core_mod, "log"):
                ct.cmd_config(args)
            data = json.loads(cfg_file.read_text(encoding="utf-8"))
            self.assertEqual(data["ffprobe"], "C:/auto/ffprobe.exe")

    def test_ensure_data_dir_creates_version_and_migrates_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "CrawlerTool_Data"
            legacy = root / "crawler_tool_config.json"
            cfg_file = data_dir / "crawler_tool_config.json"
            version_file = data_dir / "version.json"
            cookie_dir = data_dir / "cookies"
            legacy.write_text(
                json.dumps({"ffmpeg": "old/ffmpeg.exe"}), encoding="utf-8"
            )
            with mock.patch.object(core_mod, "DATA_DIR", data_dir), \
                    mock.patch.object(core_mod, "COOKIE_DIR", cookie_dir), \
                    mock.patch.object(core_mod, "CONFIG_FILE", cfg_file), \
                    mock.patch.object(core_mod, "LEGACY_CONFIG_FILE", legacy), \
                    mock.patch.object(core_mod, "VERSION_FILE", version_file):
                result = core_mod.ensure_data_dir()
                again = core_mod.ensure_data_dir()
            self.assertEqual(result, data_dir)
            self.assertEqual(again, data_dir)
            self.assertTrue(data_dir.is_dir())
            self.assertTrue(cookie_dir.is_dir())
            self.assertTrue((data_dir / "bin").is_dir())
            self.assertEqual(
                json.loads(cfg_file.read_text(encoding="utf-8"))["ffmpeg"],
                "old/ffmpeg.exe",
            )
            info = json.loads(version_file.read_text(encoding="utf-8"))
            self.assertEqual(info["name"], "CrawlerTool")
            self.assertEqual(info["version"], core_mod.__version__)
            self.assertIn("python", info)
            self.assertIn("platform", info)

    def test_ensure_data_dir_creates_default_config_and_save_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "CrawlerTool_Data"
            legacy = root / "missing.json"
            cfg_file = data_dir / "crawler_tool_config.json"
            version_file = data_dir / "version.json"
            cookie_dir = data_dir / "cookies"
            with mock.patch.object(core_mod, "DATA_DIR", data_dir), \
                    mock.patch.object(core_mod, "COOKIE_DIR", cookie_dir), \
                    mock.patch.object(core_mod, "CONFIG_FILE", cfg_file), \
                    mock.patch.object(core_mod, "LEGACY_CONFIG_FILE", legacy), \
                    mock.patch.object(core_mod, "VERSION_FILE", version_file):
                core_mod.ensure_data_dir()
            self.assertTrue(cookie_dir.is_dir())
            self.assertEqual(
                json.loads(cfg_file.read_text(encoding="utf-8")),
                core_mod.DEFAULT_CONFIG,
            )
            nested = root / "nested" / "cfg.json"
            with mock.patch.object(core_mod, "CONFIG_FILE", nested):
                core_mod.save_config({"ffmpeg": "ffmpeg.exe"})
            self.assertEqual(
                json.loads(nested.read_text(encoding="utf-8"))["ffmpeg"],
                "ffmpeg.exe",
            )


# ============================ 打包 (PyInstaller) ============================
class TestPackaging(unittest.TestCase):
    def test_app_dir_and_bundle_dir_when_frozen(self):
        with mock.patch.object(ct.sys, "frozen", True, create=True), \
                mock.patch.object(ct.sys, "executable", r"C:\apps\CrawlerTool.exe"), \
                mock.patch.object(ct.sys, "_MEIPASS", r"C:\apps\_internal", create=True):
            self.assertEqual(ct._app_dir(), Path(r"C:\apps"))
            self.assertEqual(ct._bundle_dir(), Path(r"C:\apps\_internal"))

        with mock.patch.object(ct.sys, "frozen", False, create=True):
            self.assertEqual(ct._app_dir(), Path(ct.__file__).resolve().parent)
            self.assertEqual(ct._bundle_dir(), ct._app_dir())

    def test_resolve_bin_prefers_program_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
            exe.write_text("x", encoding="utf-8")
            with mock.patch.object(core_mod, "APP_DIR", root), \
                    mock.patch.object(core_mod, "DATA_DIR", root / "data"), \
                    mock.patch.object(core_mod, "BUNDLE_DIR", root / "bundle"), \
                    mock.patch.object(ct.shutil, "which", lambda name: None):
                self.assertEqual(ct.resolve_bin("ffmpeg", {}), str(exe))

    def test_resolve_bin_prefers_data_bin_updates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_exe = root / ("ffmpeg.exe" if os.name == "nt" else "ffmpeg")
            data_exe = root / "data" / "bin" / app_exe.name
            app_exe.write_text("old", encoding="utf-8")
            data_exe.parent.mkdir(parents=True)
            data_exe.write_text("new", encoding="utf-8")
            with mock.patch.object(core_mod, "APP_DIR", root), \
                    mock.patch.object(core_mod, "DATA_DIR", root / "data"), \
                    mock.patch.object(core_mod, "BUNDLE_DIR", root / "bundle"), \
                    mock.patch.object(ct.shutil, "which", lambda name: None):
                self.assertEqual(ct.resolve_bin("ffmpeg", {}), str(data_exe))

    def test_ytdlp_command_frozen_uses_external_exe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / "yt-dlp.exe"
            exe.write_text("x", encoding="utf-8")
            with mock.patch.object(media_mod, "APP_DIR", root), \
                    mock.patch.object(media_mod, "BUNDLE_DIR", root), \
                    mock.patch.object(media_mod, "DATA_DIR", root / "data"), \
                    mock.patch.object(ct.sys, "frozen", True, create=True):
                self.assertEqual(ct.ytdlp_command(), [str(exe)])
                # 找不到外部 yt-dlp 时不能回退到 sys.executable (否则会重新启动自身)
                with mock.patch.object(media_mod, "_ytdlp_candidates", lambda: []), \
                        mock.patch.object(ct.shutil, "which", lambda name: None):
                    self.assertEqual(ct.ytdlp_command(), ["yt-dlp"])

    def test_ytdlp_command_unfrozen_uses_module(self):
        with mock.patch.object(ct.sys, "frozen", False, create=True):
            self.assertEqual(ct.ytdlp_command(), [ct.sys.executable, "-m", "yt_dlp"])

    def test_ytdlp_command_unfrozen_prefers_program_dir_exe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / ("yt-dlp.exe" if os.name == "nt" else "yt-dlp")
            exe.write_text("x", encoding="utf-8")
            with mock.patch.object(media_mod, "APP_DIR", root), \
                    mock.patch.object(media_mod, "BUNDLE_DIR", root), \
                    mock.patch.object(media_mod, "DATA_DIR", root / "data"), \
                    mock.patch.object(ct.sys, "frozen", False, create=True):
                self.assertEqual(ct.ytdlp_command(), [str(exe)])

    def test_ytdlp_command_prefers_data_bin_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_exe = root / ("yt-dlp.exe" if os.name == "nt" else "yt-dlp")
            data_exe = root / "data" / "bin" / app_exe.name
            app_exe.write_text("old", encoding="utf-8")
            data_exe.parent.mkdir(parents=True)
            data_exe.write_text("new", encoding="utf-8")
            with mock.patch.object(media_mod, "APP_DIR", root), \
                    mock.patch.object(media_mod, "BUNDLE_DIR", root), \
                    mock.patch.object(media_mod, "DATA_DIR", root / "data"), \
                    mock.patch.object(ct.sys, "frozen", False, create=True):
                self.assertEqual(ct.ytdlp_command(), [str(data_exe)])


class TestUpdates(unittest.TestCase):
    def test_version_parsing_and_ordering(self):
        self.assertEqual(updater_mod.parse_ytdlp_version("2026.12.12"), "2026.12.12")
        self.assertEqual(
            updater_mod.parse_ytdlp_version("yt-dlp 2026.12.06"), "2026.12.06"
        )
        self.assertEqual(updater_mod.parse_ytdlp_version("no version"), "")
        self.assertEqual(
            updater_mod.parse_ffprobe_version("ffprobe version 9.0.2 Copyright"),
            "9.0.2",
        )
        self.assertEqual(
            updater_mod.parse_ffprobe_version(
                "ffprobe version N-129876-gaf226e2171-20261211 Copyright"
            ),
            "N-129876-gaf226e2171-20261211",
        )
        self.assertEqual(
            updater_mod.parse_ffprobe_version("ffprobe version 9.1-full_build"),
            "9.1",
        )
        self.assertEqual(updater_mod.parse_ffprobe_version("no version"), "")
        self.assertLess(
            updater_mod.version_key("9.0.2"), updater_mod.version_key("9.1")
        )
        self.assertEqual(
            updater_mod.version_key("9.1.0"), updater_mod.version_key("9.1")
        )
        self.assertEqual(updater_mod.version_key(""), ())

    def test_latest_release_selection(self):
        session = object()
        calls = []

        def fake_fetch(owner, repo, **kwargs):
            calls.append((owner, repo, kwargs))
            if repo == "yt-dlp":
                return {
                    "tag_name": "v2026.12.12",
                    "published_at": "2026-12-13T00:00:00Z",
                    "assets": [
                        {
                            "name": "yt-dlp",
                            "browser_download_url": "https://x/yt-dlp",
                            "size": 5,
                        },
                        {
                            "name": "yt-dlp.exe",
                            "browser_download_url": "https://x/yt-dlp.exe",
                            "size": 10,
                        },
                    ],
                }
            return {
                "tag_name": "9.1",
                "published_at": "2026-11-20T06:57:57Z",
                "assets": [
                    {
                        "name": "ffmpeg-9.1-full_build.zip",
                        "browser_download_url": "https://x/full.zip",
                        "size": 100,
                    },
                    {
                        "name": "ffmpeg-9.1-essentials_build.zip",
                        "browser_download_url": "https://x/essentials.zip",
                        "size": 50,
                    },
                    {
                        "name": "ffmpeg-9.1-essentials_build.7z",
                        "browser_download_url": "https://x/essentials.7z",
                        "size": 40,
                    },
                ],
            }

        with mock.patch.object(
            updater_mod.github_mod, "fetch_release", side_effect=fake_fetch
        ):
            yt = updater_mod.latest_ytdlp_release(session=session, timeout=5)
            ff = updater_mod.latest_ffprobe_release(session=session, timeout=5)
        expected_yt = "yt-dlp.exe" if os.name == "nt" else "yt-dlp"
        self.assertEqual(yt["name"], "yt-dlp")
        self.assertEqual(yt["latest"], "2026.12.12")
        self.assertEqual(yt["asset_name"], expected_yt)
        self.assertEqual(yt["url"], f"https://x/{expected_yt}")
        self.assertEqual(yt["size"], 10 if os.name == "nt" else 5)
        self.assertEqual(ff["name"], "ffprobe")
        self.assertEqual(ff["latest"], "9.1")
        self.assertEqual(
            ff["asset_name"], "ffmpeg-9.1-essentials_build.zip"
        )
        self.assertEqual(ff["url"], "https://x/essentials.zip")
        self.assertEqual(calls[0][0:2], ("yt-dlp", "yt-dlp"))
        self.assertEqual(calls[1][0:2], ("GyanD", "codexffmpeg"))
        self.assertEqual(calls[0][2], {"session": session, "timeout": 5})
        self.assertEqual(calls[1][2], {"session": session, "timeout": 5})
        with mock.patch.object(
            updater_mod.github_mod,
            "fetch_release",
            return_value={"tag_name": "1.0", "assets": []},
        ):
            with self.assertRaises(updater_mod.UpdateError):
                updater_mod.latest_ytdlp_release(session=session)
        with mock.patch.object(
            updater_mod.github_mod,
            "fetch_release",
            return_value={"tag_name": "9.1", "assets": []},
        ):
            with self.assertRaises(updater_mod.UpdateError):
                updater_mod.latest_ffprobe_release(session=session)

    def test_check_updates_reports_and_handles_failures(self):
        class FakeSession:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

        yt_info = {
            "name": "yt-dlp",
            "latest": "2026.12.12",
            "asset_name": "yt-dlp.exe",
            "url": "https://x/yt",
            "size": 10,
            "published_at": "2026-12-13T00:00:00Z",
        }
        ff_info = {
            "name": "ffprobe",
            "latest": "9.1",
            "asset_name": "ffmpeg-9.1-essentials_build.zip",
            "url": "https://x/ff",
            "size": 20,
            "published_at": "2026-11-20T06:57:57Z",
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ytdlp_target = root / "bin" / ("yt-dlp.exe" if os.name == "nt" else "yt-dlp")
            ffprobe_target = root / "bin" / (
                "ffprobe.exe" if os.name == "nt" else "ffprobe"
            )
            session = FakeSession()
            with mock.patch.object(core_mod, "DATA_DIR", root), \
                    mock.patch.object(
                        updater_mod, "local_ytdlp_version", return_value="2026.12.06"
                    ), \
                    mock.patch.object(
                        updater_mod, "local_ffprobe_version", return_value="9.0.2"
                    ), \
                    mock.patch.object(
                        updater_mod, "latest_ytdlp_release", return_value=yt_info
                    ) as yt_latest, \
                    mock.patch.object(
                        updater_mod, "latest_ffprobe_release", return_value=ff_info
                    ) as ff_latest:
                updates = updater_mod.check_updates(session=session, timeout=2)
            self.assertEqual([item["name"] for item in updates], ["yt-dlp", "ffprobe"])
            self.assertEqual(updates[0]["current"], "2026.12.06")
            self.assertEqual(updates[0]["latest"], "2026.12.12")
            self.assertEqual(updates[0]["target"], str(ytdlp_target))
            self.assertEqual(updates[1]["current"], "9.0.2")
            self.assertEqual(updates[1]["latest"], "9.1")
            self.assertEqual(updates[1]["target"], str(ffprobe_target))
            self.assertEqual(updates[1]["url"], "https://x/ff")
            self.assertTrue(yt_latest.called)
            self.assertTrue(ff_latest.called)
            self.assertFalse(session.closed)

            with mock.patch.object(core_mod, "DATA_DIR", root), \
                    mock.patch.object(
                        updater_mod, "local_ytdlp_version", return_value="2026.12.12"
                    ), \
                    mock.patch.object(
                        updater_mod,
                        "local_ffprobe_version",
                        return_value="N-129876-gaf226e2171-20261211",
                    ), \
                    mock.patch.object(
                        updater_mod, "latest_ytdlp_release", return_value=yt_info
                    ), \
                    mock.patch.object(
                        updater_mod, "latest_ffprobe_release", return_value=ff_info
                    ):
                self.assertEqual(updater_mod.check_updates(session=session), [])

            with mock.patch.object(core_mod, "DATA_DIR", root), \
                    mock.patch.object(
                        updater_mod,
                        "local_ytdlp_version",
                        return_value="2026.12.12",
                    ), \
                    mock.patch.object(
                        updater_mod,
                        "local_ffprobe_version",
                        return_value="N-129876-gaf226e2171-20260101",
                    ), \
                    mock.patch.object(
                        updater_mod, "latest_ytdlp_release", return_value=yt_info
                    ), \
                    mock.patch.object(
                        updater_mod, "latest_ffprobe_release", return_value=ff_info
                    ):
                updates = updater_mod.check_updates(session=session)
            self.assertEqual([item["name"] for item in updates], ["ffprobe"])

            with mock.patch.object(core_mod, "DATA_DIR", root), \
                    mock.patch.object(
                        updater_mod, "local_ytdlp_version", return_value="2026.12.06"
                    ), \
                    mock.patch.object(
                        updater_mod, "local_ffprobe_version", return_value="9.0.2"
                    ), \
                    mock.patch.object(
                        updater_mod, "latest_ytdlp_release", return_value=yt_info
                    ), \
                    mock.patch.object(
                        updater_mod,
                        "latest_ffprobe_release",
                        side_effect=updater_mod.UpdateError("offline"),
                    ):
                updates = updater_mod.check_updates(session=session)
            self.assertEqual([item["name"] for item in updates], ["yt-dlp"])

            owned = FakeSession()
            with mock.patch.object(
                core_mod, "make_session", return_value=owned
            ) as make_session, \
                    mock.patch.object(
                        updater_mod, "local_ytdlp_version", return_value="2026.12.06"
                    ), \
                    mock.patch.object(
                        updater_mod, "local_ffprobe_version", return_value="9.0.2"
                    ), \
                    mock.patch.object(
                        updater_mod, "latest_ytdlp_release", return_value=yt_info
                    ), \
                    mock.patch.object(
                        updater_mod, "latest_ffprobe_release", return_value=ff_info
                    ):
                updater_mod.check_updates(timeout=4)
            make_session.assert_called_once_with(retries=0, timeout=4)
            self.assertTrue(owned.closed)

        with mock.patch.object(
            core_mod, "make_session", side_effect=RuntimeError("no net")
        ):
            self.assertEqual(updater_mod.check_updates(), [])

    def test_download_update_downloads_ytdlp_atomically(self):
        class Response:
            status_code = 200
            headers = {"Content-Length": "10"}

            def __init__(self):
                self.closed = False

            def iter_content(self, size):
                yield b"hello"
                yield b"world"

            def close(self):
                self.closed = True

        class Session:
            def __init__(self):
                self.response = Response()
                self.calls = []
                self.closed = False

            def get(self, url, stream=True, timeout=None):
                self.calls.append((url, stream, timeout))
                return self.response

            def close(self):
                self.closed = True

        session = Session()
        progress = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(core_mod, "DATA_DIR", root):
                result = updater_mod.download_update(
                    {
                        "name": "yt-dlp",
                        "latest": "2026.12.12",
                        "url": "https://x/yt-dlp.exe",
                        "size": 10,
                    },
                    session=session,
                    timeout=3,
                    progress=lambda done, total: progress.append((done, total)),
                )
            target = root / "bin" / ("yt-dlp.exe" if os.name == "nt" else "yt-dlp")
            self.assertTrue(result["ok"])
            self.assertEqual(result["path"], str(target))
            self.assertIn("2026.12.12", result["message"])
            self.assertEqual(target.read_bytes(), b"helloworld")
            self.assertEqual(progress, [(5, 10), (10, 10)])
            self.assertTrue(session.response.closed)
            self.assertEqual(
                session.calls, [("https://x/yt-dlp.exe", True, 3)]
            )
            self.assertFalse(session.closed)
            self.assertEqual(
                [path.name for path in target.parent.iterdir() if path.name.endswith(".part")],
                [],
            )

    def test_download_update_reports_http_error_and_cleans_temp(self):
        class Response:
            status_code = 500
            headers = {}

            def __init__(self):
                self.closed = False

            def iter_content(self, size):
                yield from ()

            def close(self):
                self.closed = True

        class Session:
            def __init__(self):
                self.response = Response()

            def get(self, url, stream=True, timeout=None):
                return self.response

        session = Session()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(core_mod, "DATA_DIR", root):
                result = updater_mod.download_update(
                    {
                        "name": "yt-dlp",
                        "latest": "2026.12.12",
                        "url": "https://x/yt-dlp.exe",
                    },
                    session=session,
                )
            self.assertFalse(result["ok"])
            self.assertIn("HTTP 500", result["message"])
            self.assertTrue(session.response.closed)
            self.assertEqual(list((root / "bin").iterdir()), [])

    def test_download_update_extracts_ffprobe_zip_and_activates_config(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(
                "ffmpeg-9.1-essentials_build/bin/ffprobe.exe", b"new-probe"
            )
            archive.writestr(
                "ffmpeg-9.1-essentials_build/README.txt", b"documentation"
            )
        payload = buffer.getvalue()

        class Response:
            status_code = 200
            headers = {"Content-Length": str(len(payload))}

            def __init__(self):
                self.closed = False

            def iter_content(self, size):
                yield payload[:7]
                yield payload[7:]

            def close(self):
                self.closed = True

        class Session:
            def __init__(self):
                self.response = Response()

            def get(self, url, stream=True, timeout=None):
                return self.response

        session = Session()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config_file = root / "CrawlerTool_Data" / "crawler_tool_config.json"
            config_file.parent.mkdir(parents=True)
            old_probe = str(root / "old-ffprobe.exe")
            config_file.write_text(
                json.dumps(
                    {
                        "ffmpeg": "",
                        "ffprobe": old_probe,
                        "ffplay": "",
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.object(core_mod, "DATA_DIR", root), \
                    mock.patch.object(core_mod, "CONFIG_FILE", config_file):
                result = updater_mod.download_update(
                    {
                        "name": "ffprobe",
                        "latest": "9.1",
                        "url": "https://x/ffmpeg.zip",
                        "size": len(payload),
                    },
                    session=session,
                )
            target = root / "bin" / ("ffprobe.exe" if os.name == "nt" else "ffprobe")
            self.assertTrue(result["ok"])
            self.assertEqual(result["path"], str(target))
            self.assertIn("9.1", result["message"])
            self.assertEqual(target.read_bytes(), b"new-probe")
            config = json.loads(config_file.read_text(encoding="utf-8"))
            self.assertEqual(config["ffprobe"], str(target))
            self.assertEqual(config["ffmpeg"], "")
            self.assertTrue(session.response.closed)
            self.assertEqual(
                [path.name for path in target.parent.iterdir() if path.name.endswith(".part")],
                [],
            )

    def test_startup_check_helpers_format_text(self):
        update = {
            "name": "yt-dlp",
            "current": "",
            "latest": "2026.12.12",
        }
        self.assertIn("未安装", updater_mod.format_update_line(update))
        prompt = updater_mod.format_update_prompt([update])
        self.assertIn("发现新版本", prompt)
        self.assertIn("2026.12.12", prompt)
        self.assertEqual(
            updater_mod.format_download_result({"ok": False, "message": "失败"}),
            "[更新] 失败",
        )

    def test_cli_startup_update_check_prompts_and_downloads(self):
        updates = [
            {
                "name": "yt-dlp",
                "current": "2026.12.06",
                "latest": "2026.12.12",
                "url": "https://x/y",
            },
            {
                "name": "ffprobe",
                "current": "9.0.2",
                "latest": "9.1",
                "url": "https://x/f",
            },
        ]
        logs = []
        fake_stdin = mock.Mock()
        fake_stdin.isatty.return_value = True
        download_result = {
            "ok": True,
            "name": "yt-dlp",
            "path": "C:/yt-dlp.exe",
            "message": "已更新 yt-dlp 到 2026.12.12: C:/yt-dlp.exe",
        }
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CRAWLER_NO_UPDATE_CHECK", None)
            with mock.patch.object(sys, "stdin", fake_stdin), \
                    mock.patch.object(
                        updater_mod, "check_updates", return_value=updates
                    ), \
                    mock.patch.object(
                        updater_mod,
                        "download_update",
                        return_value=download_result,
                    ) as download, \
                    mock.patch("builtins.input", side_effect=["y", "n"]), \
                    mock.patch.object(cli_mod, "log", side_effect=logs.append):
                cli_mod._check_startup_updates()
        download.assert_called_once_with(updates[0])
        self.assertTrue(
            any("当前 2026.12.06 -> 最新 2026.12.12" in line for line in logs)
        )
        self.assertTrue(
            any("正在下载 yt-dlp 2026.12.12" in line for line in logs)
        )
        self.assertTrue(any("已更新 yt-dlp" in line for line in logs))
        self.assertFalse(any("正在下载 ffprobe" in line for line in logs))

    def test_cli_startup_update_check_skips_env_non_tty_and_errors(self):
        with mock.patch.dict(
            os.environ, {"CRAWLER_NO_UPDATE_CHECK": "1"}
        ), mock.patch.object(updater_mod, "check_updates") as check:
            cli_mod._check_startup_updates()
        check.assert_not_called()

        fake_stdin = mock.Mock()
        fake_stdin.isatty.return_value = False
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CRAWLER_NO_UPDATE_CHECK", None)
            with mock.patch.object(sys, "stdin", fake_stdin), \
                    mock.patch.object(updater_mod, "check_updates") as check:
                cli_mod._check_startup_updates()
        check.assert_not_called()

        fake_stdin = mock.Mock()
        fake_stdin.isatty.return_value = True
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CRAWLER_NO_UPDATE_CHECK", None)
            with mock.patch.object(sys, "stdin", fake_stdin), \
                    mock.patch.object(
                        updater_mod,
                        "check_updates",
                        side_effect=RuntimeError("offline"),
                    ):
                cli_mod._check_startup_updates()

    def test_cli_main_runs_startup_check_for_commands_only(self):
        parser = mock.Mock()
        parser.parse_args.return_value = argparse.Namespace(
            func=lambda args: 0, debug=False
        )
        with mock.patch.object(core_mod, "ensure_data_dir"), \
                mock.patch.object(cli_mod, "build_parser", return_value=parser), \
                mock.patch.object(cli_mod, "_check_startup_updates") as check, \
                mock.patch.object(cli_mod, "_launch_gui") as launch, \
                mock.patch.object(sys, "argv", ["CrawlerTool.py", "deps"]):
            self.assertEqual(cli_mod.main(), 0)
        check.assert_called_once_with()
        launch.assert_not_called()

        with mock.patch.object(core_mod, "ensure_data_dir"), \
                mock.patch.object(cli_mod, "build_parser", return_value=parser), \
                mock.patch.object(cli_mod, "_check_startup_updates") as check, \
                mock.patch.object(sys, "argv", ["CrawlerTool.py", "--version"]):
            self.assertEqual(cli_mod.main(), 0)
        check.assert_not_called()

        with mock.patch.object(core_mod, "ensure_data_dir"), \
                mock.patch.object(cli_mod, "_check_startup_updates") as check, \
                mock.patch.object(cli_mod, "_launch_gui", return_value=3) as launch, \
                mock.patch.object(sys, "argv", ["CrawlerTool.py"]):
            self.assertIsNone(cli_mod.main())
        check.assert_not_called()
        launch.assert_called_once_with()


# ============================ 命令行解析 ============================
class TestParser(unittest.TestCase):
    def setUp(self):
        self.parser = ct.build_parser()

    def test_subcommands_parse(self):
        cases = [
            ["auto", "https://x/a.mp4"],
            ["file", "https://x/a.zip"],
            ["images", "https://x/album"],
            ["video", "download", "https://x/a.m3u8"],
            ["video", "info", "a.mp4"],
            ["music", "https://x/a"],
            ["config"],
            ["deps"],
        ]
        for argv in cases:
            args = self.parser.parse_args(argv)
            self.assertTrue(callable(args.func), argv)

    def test_music_defaults_and_flags(self):
        args = self.parser.parse_args(["music", "https://x/a"])
        self.assertEqual(args.output, "music")
        self.assertEqual(args.audio_format, "mp3")
        self.assertEqual(args.quality, "0")
        self.assertFalse(args.playlist)
        self.assertFalse(args.no_preview_check)

        args = self.parser.parse_args([
            "music", "https://x/a", "--playlist", "--quality", "128K",
            "--audio-format", "flac", "--no-metadata", "--no-cover",
            "--write-cover", "--no-preview-check", "-o", "D:/m",
        ])
        self.assertTrue(args.playlist)
        self.assertTrue(args.no_preview_check)
        self.assertEqual(args.audio_format, "flac")
        self.assertEqual(args.output, "D:/m")

    def test_auto_defaults(self):
        args = self.parser.parse_args(["auto", "https://x/a"])
        self.assertEqual(args.method, "auto")
        self.assertEqual(args.audio_quality, "0")
        self.assertFalse(args.playlist)
        self.assertEqual(args.workers, 12)

    def test_common_speed_limit(self):
        args = self.parser.parse_args(["music", "https://x/a", "--speed-limit", "2M"])
        self.assertEqual(args.speed_limit, 2 * 1024 ** 2)

    def test_debug_flag_propagates_to_core(self):
        class FakeParser:
            def parse_args(self, argv):
                return argparse.Namespace(debug=True, func=lambda a: None)

            def print_help(self):
                pass

        old_core = getattr(core_mod, "DEBUG", False)
        old_cli = getattr(cli_mod, "DEBUG", False)
        try:
            with mock.patch.object(cli_mod, "build_parser", lambda: FakeParser()), \
                    mock.patch.object(sys, "argv", ["CrawlerTool.py", "--debug", "config"]):
                cli_mod.main()
            self.assertTrue(core_mod.DEBUG)
            self.assertTrue(cli_mod.DEBUG)
        finally:
            core_mod.DEBUG = old_core
            cli_mod.DEBUG = old_cli


# ============================ 统一下载接口 ============================
class TestUnifiedDownload(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name)
        self.parser = ct.build_parser()

    def tearDown(self):
        self.tmp.cleanup()

    def test_options_from_args(self):
        args = self.parser.parse_args([
            "file", "https://x/a.zip", "-o", str(self.out), "-n", "4",
            "-H", "Referer: https://x", "--cookie", "a=1", "--proxy", "http://p:1",
            "--timeout", "9", "--retries", "5", "--ua", "UA/1",
            "--speed-limit", "2M", "--keep-parts",
        ])
        opts = ct.DownloadOptions.from_args(args)
        self.assertEqual(opts.out_dir, self.out)
        self.assertEqual(opts.parts, 4)
        self.assertEqual(opts.headers, {"Referer": "https://x"})
        self.assertEqual(opts.cookie, "a=1")
        self.assertEqual(opts.proxy, "http://p:1")
        self.assertEqual(opts.timeout, 9.0)
        self.assertEqual(opts.retries, 5)
        self.assertEqual(opts.ua, "UA/1")
        self.assertEqual(opts.speed_limit, 2 * 1024 ** 2)
        self.assertTrue(opts.keep_parts)

    def test_options_defaults_for_music(self):
        args = self.parser.parse_args(["music", "https://x/a"])
        opts = ct.DownloadOptions.from_args(args)
        self.assertEqual(opts.out_dir, Path("music"))
        self.assertEqual(opts.timeout, 30.0)
        self.assertEqual(opts.parts, 8)
        self.assertEqual(opts.workers, 12)

    def test_dispatch_file(self):
        calls = []

        def fake_one(url, output, opts):
            calls.append((url, output, opts))
            return "bad" not in url

        with mock.patch.object(dl_mod, "download_one", fake_one), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            res = ct.download("file", ["https://x/a.bin", "https://x/bad.bin"], ct.DownloadOptions(out_dir=self.out))
            self.assertFalse(res)
            self.assertEqual((res.succeeded, res.failed), (1, 1))
            self.assertEqual([c[1].name for c in calls], ["a.bin", "bad.bin"])

            calls.clear()
            res = ct.download("file", ["https://x/a.bin"], ct.DownloadOptions(out_dir=self.out / "one.bin"))
            self.assertTrue(res)
            self.assertEqual(calls[0][1], self.out / "one.bin")

    def test_dispatch_others(self):
        opts = ct.DownloadOptions(out_dir=self.out)
        for kind, module, name in (
            ("images", img_mod, "download_image_list"),
            ("media", media_mod, "video_download_urls"),
            ("music", media_mod, "music_download"),
        ):
            fake = mock.MagicMock(return_value=ct.DownloadResult(True))
            with mock.patch.object(module, name, fake):
                res = ct.download(kind, ["https://x/a"], opts)
            self.assertTrue(res, kind)
            fake.assert_called_once()
            self.assertIs(fake.call_args[0][1], opts)

    def test_unknown_kind(self):
        with self.assertRaises(ValueError):
            ct.download("nope", ["https://x/a"], ct.DownloadOptions())

    def test_video_forwards_network_options(self):
        cmds = []

        def fake_run(cmd, capture=False):
            cmds.append(list(cmd))
            return subprocess.CompletedProcess(cmd, 0)

        opts = ct.DownloadOptions(
            out_dir=self.out, proxy="http://p:1", timeout=7, retries=2,
            ua="UA/9", speed_limit=1024 * 1024, cookie="c=1",
            headers={"Referer": "https://r"},
        )
        with mock.patch.object(media_mod, "run_command", fake_run), \
                mock.patch.object(media_mod, "resolve_bin", lambda n, cfg=None: "ffmpeg"), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            res = ct.video_download_urls(["https://x/v"], opts, method="yt-dlp")
        self.assertTrue(res)
        cmd = cmds[0]
        for flag, value in (
            ("--proxy", "http://p:1"),
            ("--socket-timeout", "7"),
            ("--retries", "2"),
            ("--fragment-retries", "2"),
            ("--concurrent-fragments", "32"),
            ("--user-agent", "UA/9"),
            ("--limit-rate", "1M"),
        ):
            self.assertIn(flag, cmd, flag)
            self.assertEqual(cmd[cmd.index(flag) + 1], value)
        hdrs = [cmd[i + 1] for i, flag in enumerate(cmd) if flag == "--add-headers"]
        self.assertIn("Referer: https://r", hdrs)
        self.assertIn("Cookie: c=1", hdrs)
        # yt-dlp 的 --add-headers 每次只接受一条 FIELD:VALUE, 不能是 CRLF 拼接的多行串
        for hdr in hdrs:
            self.assertNotIn("\r", hdr)
            self.assertNotIn("\n", hdr)

    def test_cmd_auto_exit_code_reflects_download_failure(self):
        info = {
            "kind": "video",
            "final_url": "https://example.com/v.mp4",
            "size": 10,
            "content_type": "video/mp4",
            "filename": "v.mp4",
        }
        logs = []
        args = cli_mod.build_parser().parse_args(
            ["auto", "https://example.com/v.mp4"]
        )
        with mock.patch.object(cli_mod, "analyze_url", side_effect=OSError("boom")), \
                mock.patch.object(core_mod, "log", lambda msg: logs.append(msg)):
            self.assertEqual(cli_mod.cmd_auto(args), 1)
        with mock.patch.object(cli_mod, "analyze_url", return_value=info), \
                mock.patch.object(
                    cli_mod,
                    "video_download_urls",
                    return_value=core_mod.DownloadResult(False, 0, 1),
                ), \
                mock.patch.object(core_mod, "log", lambda msg: logs.append(msg)):
            self.assertEqual(cli_mod.cmd_auto(args), 1)
        with mock.patch.object(cli_mod, "analyze_url", return_value=info), \
                mock.patch.object(
                    cli_mod,
                    "video_download_urls",
                    return_value=core_mod.DownloadResult(True, 1, 0),
                ), \
                mock.patch.object(core_mod, "log", lambda msg: logs.append(msg)):
            self.assertEqual(cli_mod.cmd_auto(args), 0)

    def test_cmd_auto_normalizes_qq_ryqq_v2_music_url(self):
        info = {
            "kind": "page",
            "final_url": "https://y.qq.com/n/ryqq_v2/songDetail/000IiOz230VY2Z",
            "size": 0,
            "content_type": "text/html",
            "filename": "000IiOz230VY2Z",
        }
        args = cli_mod.build_parser().parse_args(
            ["auto", "https://y.qq.com/n/ryqq/songDetail/000IiOz230VY2Z"]
        )
        with mock.patch.object(cli_mod, "analyze_url", return_value=info), \
                mock.patch.object(
                    cli_mod,
                    "download",
                    return_value=core_mod.DownloadResult(True, 1, 0),
                ) as download_mock, \
                mock.patch.object(core_mod, "log", lambda msg: None):
            self.assertEqual(cli_mod.cmd_auto(args), 0)
        download_mock.assert_called_once()
        self.assertEqual(download_mock.call_args[0][0], "music")
        self.assertEqual(
            download_mock.call_args[0][1],
            ["https://y.qq.com/n/ryqq/songDetail/000IiOz230VY2Z"],
        )

    def test_cmd_auto_treats_audio_response_as_music(self):
        info = {
            "kind": "video",
            "final_url": "https://cdn.example/a.mp3",
            "size": 10,
            "content_type": "audio/mpeg",
            "filename": "a.mp3",
        }
        args = cli_mod.build_parser().parse_args(
            ["auto", "https://cdn.example/a.mp3"]
        )
        with mock.patch.object(cli_mod, "analyze_url", return_value=info), \
                mock.patch.object(
                    cli_mod,
                    "download",
                    return_value=core_mod.DownloadResult(True, 1, 0),
                ) as download_mock, \
                mock.patch.object(core_mod, "log", lambda msg: None):
            self.assertEqual(cli_mod.cmd_auto(args), 0)
        download_mock.assert_called_once()
        self.assertEqual(download_mock.call_args[0][0], "music")
        self.assertEqual(
            download_mock.call_args[0][1], ["https://cdn.example/a.mp3"]
        )


class _JsonResp:
    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


class _SeqSession:
    """按顺序返回预设响应(或抛异常), 记录调用参数。"""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return _JsonResp(item)


class _GitHubResp:
    def __init__(self, data, status_code=200):
        self._data = data
        self.status_code = status_code

    def json(self):
        return self._data


class _GitHubSession:
    def __init__(self, *responses):
        self._responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        if isinstance(item, _GitHubResp):
            return item
        return _GitHubResp(item)


def _gh_asset(name, size=1234, asset_id=1, tag="v1.2.3"):
    return {
        "name": name,
        "size": size,
        "browser_download_url": f"https://github.com/acme/tool/releases/download/{tag}/{name}",
        "url": f"https://api.github.com/repos/acme/tool/releases/assets/{asset_id}",
        "content_type": "application/octet-stream",
        "id": asset_id,
    }


def _gh_release(
    tag="v1.2.3",
    *,
    name="Tool 1.2.3",
    assets=None,
    draft=False,
    prerelease=False,
):
    return {
        "owner": "acme",
        "repo": "tool",
        "tag_name": tag,
        "name": name,
        "html_url": f"https://github.com/acme/tool/releases/tag/{tag}",
        "published_at": "2026-12-24T00:00:00Z",
        "prerelease": prerelease,
        "draft": draft,
        "assets": list(assets if assets is not None else [_gh_asset("Tool-Setup.exe")]),
    }


class TestGitHubReleases(unittest.TestCase):
    def test_parse_release_url_variants(self):
        repo = github_mod.parse_release_url("https://github.com/acme/tool.git")
        self.assertEqual(repo["owner"], "acme")
        self.assertEqual(repo["repo"], "tool")
        self.assertEqual(repo["kind"], "repo")
        self.assertIsNone(repo["tag"])
        self.assertIsNone(repo["asset"])
        self.assertEqual(repo["url"], "https://github.com/acme/tool")

        listing = github_mod.parse_release_url("https://www.github.com/acme/tool/releases/")
        self.assertEqual(listing["kind"], "releases")
        self.assertEqual(listing["url"], "https://github.com/acme/tool/releases")

        latest = github_mod.parse_release_url("https://github.com/acme/tool/releases/latest")
        self.assertEqual(latest["kind"], "release")
        self.assertIsNone(latest["tag"])
        self.assertEqual(latest["url"], "https://github.com/acme/tool/releases/latest")

        tagged = github_mod.parse_release_url("https://github.com/acme/tool/releases/tag/v1.2.3?x=1")
        self.assertEqual(tagged["kind"], "release")
        self.assertEqual(tagged["tag"], "v1.2.3")
        self.assertEqual(tagged["url"], "https://github.com/acme/tool/releases/tag/v1.2.3")

        nested = github_mod.parse_release_url(
            "https://github.com/acme/tool/releases/tag/release%2F2026"
        )
        self.assertEqual(nested["tag"], "release/2026")
        self.assertEqual(nested["url"], "https://github.com/acme/tool/releases/tag/release%2F2026")

        asset = github_mod.parse_release_url(
            "https://github.com/acme/tool/releases/download/v1.2.3/My%20Setup.exe"
        )
        self.assertEqual(asset["kind"], "asset")
        self.assertEqual(asset["tag"], "v1.2.3")
        self.assertEqual(asset["asset"], "My Setup.exe")
        self.assertIn("My%20Setup.exe", asset["url"])

    def test_parse_release_url_rejects_other_targets(self):
        cases = [
            "",
            None,
            "https://gitlab.com/acme/tool",
            "https://github.com/acme",
            "https://github.com/acme/tool/issues/1",
            "https://github.com/acme/tool/releases/download/v1.2.3",
            "https://github.com/acme/tool/actions",
            "https://github.com/-bad/tool",
        ]
        for value in cases:
            self.assertIsNone(github_mod.parse_release_url(value), value)

    def test_parse_target_forms(self):
        self.assertEqual(github_mod.parse_target("acme/tool")["url"], "https://github.com/acme/tool")
        self.assertEqual(github_mod.parse_target("acme/tool.git")["repo"], "tool")
        self.assertEqual(
            github_mod.parse_target("github.com/acme/tool/releases/latest")["kind"],
            "release",
        )
        self.assertEqual(
            github_mod.parse_target("https://github.com/acme/tool/releases")["kind"],
            "releases",
        )
        for value in ("", None, "acme", "acme/tool/extra", "bad repo/tool", "https://x/acme/tool"):
            self.assertIsNone(github_mod.parse_target(value), value)

    def test_resolve_token_precedence(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(github_mod.resolve_token())
            self.assertEqual(github_mod.resolve_token(" explicit "), "explicit")
        with mock.patch.dict(os.environ, {"GH_TOKEN": "gh"}, clear=True):
            self.assertEqual(github_mod.resolve_token(), "gh")
        with mock.patch.dict(os.environ, {"GH_TOKEN": "gh", "GITHUB_TOKEN": "github"}, clear=True):
            self.assertEqual(github_mod.resolve_token(), "github")
            self.assertEqual(github_mod.resolve_token("explicit"), "explicit")

    def test_fetch_release_latest_and_headers(self):
        payload = _gh_release(
            assets=[
                {
                    "name": "",
                    "size": "bad",
                    "browser_download_url": "https://github.com/acme/tool/releases/download/v1.2.3/Fallback.exe",
                    "url": "https://api.github.com/repos/acme/tool/releases/assets/9",
                    "id": 9,
                },
                {
                    "name": "Ignored.exe",
                    "browser_download_url": "",
                },
            ]
        )
        session = _GitHubSession(payload)
        release = github_mod.fetch_release(
            "acme", "tool", token="secret", session=session, timeout=12
        )
        url, kwargs = session.calls[0]
        self.assertEqual(url, "https://api.github.com/repos/acme/tool/releases/latest")
        self.assertEqual(kwargs["timeout"], 12)
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer secret")
        self.assertEqual(kwargs["headers"]["Accept"], "application/vnd.github+json")
        self.assertEqual(kwargs["headers"]["X-GitHub-Api-Version"], "2022-11-28")
        self.assertEqual(release["tag_name"], "v1.2.3")
        self.assertEqual(release["name"], "Tool 1.2.3")
        self.assertFalse(release["prerelease"])
        self.assertEqual(len(release["assets"]), 1)
        asset = release["assets"][0]
        self.assertEqual(asset["name"], "Fallback.exe")
        self.assertEqual(asset["size"], 0)
        self.assertEqual(asset["id"], 9)
        self.assertEqual(
            asset["url"],
            "https://api.github.com/repos/acme/tool/releases/assets/9",
        )

    def test_fetch_release_tag_encoding_and_prerelease_selection(self):
        session = _GitHubSession(_gh_release(tag="v1.2.3"))
        release = github_mod.fetch_release(
            "acme", "tool", tag="release/2026", session=session
        )
        self.assertEqual(
            session.calls[0][0],
            "https://api.github.com/repos/acme/tool/releases/tags/release%2F2026",
        )
        self.assertEqual(release["tag_name"], "v1.2.3")
        self.assertNotIn("Authorization", session.calls[0][1]["headers"])

        draft = _gh_release(tag="v2.0-draft", draft=True)
        pre = _gh_release(tag="v2.0-beta", prerelease=True)
        stable = _gh_release(tag="v1.9.0")
        session = _GitHubSession([draft, pre, stable])
        release = github_mod.fetch_release(
            "acme", "tool", include_prerelease=True, session=session
        )
        self.assertEqual(
            session.calls[0][0],
            "https://api.github.com/repos/acme/tool/releases?per_page=30",
        )
        self.assertEqual(release["tag_name"], "v2.0-beta")
        self.assertTrue(release["prerelease"])

        session = _GitHubSession([draft])
        with self.assertRaises(github_mod.GitHubReleaseError) as ctx:
            github_mod.fetch_release(
                "acme", "tool", include_prerelease=True, session=session
            )
        self.assertIn("没有可用的 Release", str(ctx.exception))

    def test_fetch_release_rejects_invalid_payloads(self):
        session = _GitHubSession(_gh_release(draft=True))
        with self.assertRaises(github_mod.GitHubReleaseError) as ctx:
            github_mod.fetch_release("acme", "tool", session=session)
        self.assertIn("草稿", str(ctx.exception))

        session = _GitHubSession([_gh_release()])
        with self.assertRaises(github_mod.GitHubReleaseError) as ctx:
            github_mod.fetch_release("acme", "tool", session=session)
        self.assertIn("格式异常", str(ctx.exception))

        session = _GitHubSession(_gh_release())
        with self.assertRaises(github_mod.GitHubReleaseError) as ctx:
            github_mod.fetch_release(
                "acme", "tool", include_prerelease=True, session=session
            )
        self.assertIn("格式异常", str(ctx.exception))

        session = _GitHubSession(_GitHubResp(None, 500))
        with self.assertRaises(github_mod.GitHubReleaseError) as ctx:
            github_mod.fetch_release("acme", "tool", session=session)
        self.assertIn("HTTP 500", str(ctx.exception))

    def test_fetch_release_http_errors(self):
        cases = [
            (404, {}, "acme/tool", "--pre"),
            (403, {"message": "API rate limit exceeded"}, "速率限制", "GITHUB_TOKEN / GH_TOKEN"),
            (429, {"message": "rate limit"}, "速率限制", "GITHUB_TOKEN"),
            (403, {"message": "Forbidden"}, "拒绝访问", "Forbidden"),
            (500, {"message": "boom"}, "HTTP 500", "boom"),
        ]
        for status, data, first, second in cases:
            with self.subTest(status=status, first=first):
                session = _GitHubSession(_GitHubResp(data, status))
                with self.assertRaises(github_mod.GitHubReleaseError) as ctx:
                    github_mod.fetch_release("acme", "tool", session=session)
                self.assertIn(first, str(ctx.exception))
                self.assertIn(second, str(ctx.exception))

        session = _GitHubSession(_GitHubResp({"message": "Not Found"}, 404))
        with self.assertRaises(github_mod.GitHubReleaseError) as ctx:
            github_mod.fetch_release("acme", "tool", tag="v9", session=session)
        self.assertIn("tag", str(ctx.exception))

        session = _GitHubSession(OSError("offline"))
        with self.assertRaises(github_mod.GitHubReleaseError) as ctx:
            github_mod.fetch_release("acme", "tool", session=session)
        self.assertIn("请求 GitHub API 失败", str(ctx.exception))

    def test_asset_platform_detection(self):
        cases = {
            "Tool-Setup.exe": "windows",
            "Tool.msi": "windows",
            "Tool-x64.msix": "windows",
            "Tool-win64.zip": "windows",
            "Tool-windows-x64.tar.gz": "windows",
            "Tool-win32.zip": "windows",
            "Tool.dmg": "macos",
            "Tool.pkg": "macos",
            "Tool-mac.zip": "macos",
            "Tool-macos-arm64.zip": "macos",
            "Tool-darwin-amd64.tar.gz": "macos",
            "Tool-osx.zip": "macos",
            "Tool.AppImage": "linux",
            "Tool.deb": "linux",
            "Tool.rpm": "linux",
            "Tool-linux-x64.tar.gz": "linux",
            "Tool-musl.tar.gz": "linux",
            "Tool.apk": "android",
            "Tool.aab": "android",
            "Tool-android.apk": "android",
            "Tool.ipa": "ios",
            "Tool-ios.zip": "ios",
            "Tool.zip": None,
            "Tool-source.tar.gz": None,
        }
        for name, expected in cases.items():
            self.assertEqual(github_mod.asset_platform(name), expected, name)

    def test_asset_arch_detection(self):
        cases = {
            "Tool-x64.exe": "x64",
            "Tool-amd64.deb": "x64",
            "Tool-x86_64.tar.gz": "x64",
            "Tool-win64.zip": "x64",
            "Tool-arm64.dmg": "arm64",
            "Tool-aarch64.rpm": "arm64",
            "Tool-apple-silicon.dmg": "arm64",
            "Tool-universal2.dmg": "universal",
            "Tool-x86.exe": "x86",
            "Tool-i686.rpm": "x86",
            "Tool-win32.zip": "x86",
            "Tool-armhf.deb": "arm32",
            "Tool.zip": None,
            "Tool-linux.tar.gz": None,
        }
        for name, expected in cases.items():
            self.assertEqual(github_mod.asset_arch(name), expected, name)

    def test_select_release_assets_platform_and_arch(self):
        assets = [
            _gh_asset("Tool-Setup.exe", 1, 1),
            _gh_asset("Tool-Setup-arm64.exe", 2, 2),
            _gh_asset("Tool-1.0-mac.zip", 3, 3),
            _gh_asset("Tool-1.0-linux.tar.gz", 4, 4),
            _gh_asset("Tool-1.0.apk", 5, 5),
            _gh_asset("SHA256SUMS.txt", 6, 6),
            _gh_asset("Tool-Setup.exe.asc", 7, 7),
            _gh_asset("source_code.zip", 8, 8),
        ]
        cases = [
            ("windows", "x64", "Tool-Setup.exe"),
            ("windows", "arm64", "Tool-Setup-arm64.exe"),
            ("macos", "x64", "Tool-1.0-mac.zip"),
            ("macos", "arm64", "Tool-1.0-mac.zip"),
            ("linux", "x64", "Tool-1.0-linux.tar.gz"),
            ("android", "x64", "Tool-1.0.apk"),
            ("windows", "any", "Tool-Setup.exe"),
        ]
        for platform, arch, expected in cases:
            chosen = github_mod.select_release_assets(
                assets, platform=platform, arch=arch
            )
            self.assertEqual([item["name"] for item in chosen], [expected], (platform, arch))
        with mock.patch.object(github_mod, "current_platform", return_value="windows"), \
                mock.patch.object(github_mod, "current_arch", return_value="x64"):
            chosen = github_mod.select_release_assets(assets)
        self.assertEqual([item["name"] for item in chosen], ["Tool-Setup.exe"])

    def test_select_release_assets_errors_and_fallback(self):
        with self.assertRaises(github_mod.GitHubReleaseError) as ctx:
            github_mod.select_release_assets([])
        self.assertIn("没有可下载的资产", str(ctx.exception))

        with self.assertRaises(github_mod.GitHubReleaseError) as ctx:
            github_mod.select_release_assets(
                [_gh_asset("SHA256SUMS.txt"), _gh_asset("source_code.zip")]
            )
        self.assertIn("未找到安装包", str(ctx.exception))

        with self.assertRaises(github_mod.GitHubReleaseError) as ctx:
            github_mod.select_release_assets(
                [_gh_asset("Tool-linux.tar.gz")], platform="windows", arch="x64"
            )
        self.assertIn("没有适用于 windows 的安装包", str(ctx.exception))

        with self.assertRaises(github_mod.GitHubReleaseError) as ctx:
            github_mod.select_release_assets(
                [_gh_asset("Tool-Setup-arm64.exe")], platform="windows", arch="x64"
            )
        self.assertIn("windows/x64", str(ctx.exception))

        chosen = github_mod.select_release_assets(
            [_gh_asset("Tool.zip")], platform="macos", arch="x64"
        )
        self.assertEqual(chosen[0]["name"], "Tool.zip")

        with self.assertRaises(github_mod.GitHubReleaseError) as ctx:
            github_mod.select_release_assets([_gh_asset("Tool-Setup.exe")], pattern="[")
        self.assertIn("正则无效", str(ctx.exception))

        with self.assertRaises(github_mod.GitHubReleaseError) as ctx:
            github_mod.select_release_assets([_gh_asset("Tool-Setup.exe")], pattern="arm64")
        self.assertIn("没有匹配", str(ctx.exception))

    def test_select_release_assets_pattern_and_all_assets(self):
        assets = [
            _gh_asset("Tool-Setup.exe", 1, 1),
            _gh_asset("Tool-Setup-portable.exe", 2, 2),
            _gh_asset("Tool-Setup-arm64.exe", 3, 3),
            _gh_asset("Tool-1.0-linux.tar.gz", 4, 4),
        ]
        self.assertEqual(
            github_mod.select_release_assets(
                assets, platform="windows", arch="x64", pattern="arm64"
            )[0]["name"],
            "Tool-Setup-arm64.exe",
        )
        self.assertEqual(
            github_mod.select_release_assets(
                assets, platform="linux", arch="x64", pattern="SETUP", all_assets=True
            ),
            assets[:3],
        )
        compatible = github_mod.select_release_assets(
            assets,
            platform="windows",
            arch="x64",
            all_assets=True,
        )
        self.assertEqual(
            [item["name"] for item in compatible],
            ["Tool-Setup.exe", "Tool-Setup-portable.exe"],
        )

    def test_download_release_assets_urls_headers_and_result(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name)
        calls = []

        def fake_download(kind, urls, opts, **kwargs):
            calls.append((kind, urls, opts, kwargs))
            return core_mod.DownloadResult(True, len(urls), 0)

        asset1 = _gh_asset("Tool Setup.exe", 100, 1)
        asset2 = _gh_asset("Tool Setup.arm64.exe", 200, 2)
        opts = ct.DownloadOptions(out_dir=out, headers={"X-Test": "1"})
        with mock.patch.object(github_mod, "download", fake_download), \
                mock.patch.object(github_mod, "log", lambda msg: None):
            result = github_mod.download_release_assets([asset1, asset2], opts)
        self.assertTrue(result)
        self.assertEqual((result.succeeded, result.failed), (2, 0))
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0], "file")
        self.assertEqual(calls[0][1], [asset1["browser_download_url"]])
        self.assertEqual(calls[0][3]["target"], out / "Tool Setup.exe")
        self.assertEqual(calls[0][2].headers, {"X-Test": "1"})

        calls.clear()
        opts = ct.DownloadOptions(
            out_dir=out,
            headers={"authorization": "Basic keep", "accept": "application/json"},
        )
        with mock.patch.object(github_mod, "download", fake_download), \
                mock.patch.object(github_mod, "log", lambda msg: None):
            result = github_mod.download_release_assets(
                [asset1], opts, token="secret"
            )
        self.assertTrue(result)
        kind, urls, used_opts, kwargs = calls[0]
        self.assertEqual(urls, [asset1["url"]])
        self.assertEqual(used_opts.headers["authorization"], "Basic keep")
        self.assertEqual(used_opts.headers["accept"], "application/json")
        self.assertNotIn("Authorization", used_opts.headers)
        self.assertNotIn("Accept", used_opts.headers)
        self.assertEqual(kwargs["target"], out / "Tool Setup.exe")

        calls.clear()
        opts = ct.DownloadOptions(out_dir=out)
        with mock.patch.object(github_mod, "download", fake_download), \
                mock.patch.object(github_mod, "log", lambda msg: None):
            result = github_mod.download_release_assets([asset1], opts, token="secret")
        self.assertTrue(result)
        used_opts = calls[0][2]
        self.assertEqual(used_opts.headers["Authorization"], "Bearer secret")
        self.assertEqual(used_opts.headers["Accept"], "application/octet-stream")

        calls.clear()

        def fake_failed(kind, urls, opts, **kwargs):
            calls.append(urls)
            return core_mod.DownloadResult(False, 0, 1)

        with mock.patch.object(github_mod, "download", fake_failed), \
                mock.patch.object(github_mod, "log", lambda msg: None):
            result = github_mod.download_release_assets(
                [asset1, {"name": "Missing.exe", "browser_download_url": ""}], opts
            )
        self.assertFalse(result)
        self.assertEqual((result.succeeded, result.failed), (0, 2))
        self.assertEqual(len(calls), 1)

    def test_parser_releases_defaults_and_flags(self):
        parser = cli_mod.build_parser()
        args = parser.parse_args(["releases", "acme/tool"])
        self.assertIs(args.func, cli_mod.cmd_releases)
        self.assertEqual(args.targets, ["acme/tool"])
        self.assertIsNone(args.output)
        self.assertEqual(args.parts, 8)
        self.assertEqual(args.platform, "auto")
        self.assertEqual(args.arch, "auto")
        self.assertIsNone(args.tag)
        self.assertFalse(args.pre)
        self.assertFalse(args.list)
        self.assertFalse(args.dry_run)
        self.assertFalse(args.all_assets)
        self.assertIsNone(args.asset)
        self.assertIsNone(args.token)
        self.assertFalse(args.keep_parts)

        args = parser.parse_args([
            "releases", "acme/tool", "other/repo",
            "--tag", "v1.2.3", "--pre", "--platform", "windows",
            "--arch", "arm64", "--asset", "^Tool", "--all-assets",
            "--token", "tok", "--list", "--dry-run", "-o", "D:/out",
            "-n", "4", "--keep-parts", "--speed-limit", "1M",
        ])
        self.assertEqual(args.targets, ["acme/tool", "other/repo"])
        self.assertEqual(args.output, "D:/out")
        self.assertEqual(args.parts, 4)
        self.assertEqual(args.tag, "v1.2.3")
        self.assertTrue(args.pre)
        self.assertEqual(args.platform, "windows")
        self.assertEqual(args.arch, "arm64")
        self.assertEqual(args.asset, "^Tool")
        self.assertTrue(args.all_assets)
        self.assertEqual(args.token, "tok")
        self.assertTrue(args.list)
        self.assertTrue(args.dry_run)
        self.assertTrue(args.keep_parts)
        self.assertEqual(args.speed_limit, 1024 * 1024)

        with mock.patch("sys.stderr", io.StringIO()):
            with self.assertRaises(SystemExit):
                parser.parse_args(["releases", "acme/tool", "--platform", "solaris"])
            with self.assertRaises(SystemExit):
                parser.parse_args(["releases", "acme/tool", "--arch", "mips"])

    def test_cmd_releases_download_success(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name)
        release = _gh_release(
            assets=[
                _gh_asset("Tool-Setup.exe", 10, 1),
                _gh_asset("Tool-Setup-arm64.exe", 20, 2),
                _gh_asset("Tool-1.0-linux.tar.gz", 30, 3),
            ]
        )
        args = cli_mod.build_parser().parse_args([
            "releases", "acme/tool", "--platform", "windows", "--arch", "x64",
            "--tag", "v9.0", "--pre", "--token", "tok", "-o", str(out),
        ])
        logs = []
        with mock.patch.object(github_mod, "fetch_release", return_value=release) as fetch_mock, \
                mock.patch.object(
                    github_mod,
                    "download_release_assets",
                    return_value=core_mod.DownloadResult(True, 1, 0),
                ) as download_mock, \
                mock.patch.object(core_mod, "log", logs.append):
            rc = cli_mod.cmd_releases(args)
        self.assertEqual(rc, 0)
        fetch_kwargs = fetch_mock.call_args.kwargs
        self.assertEqual(fetch_mock.call_args.args[:2], ("acme", "tool"))
        self.assertEqual(fetch_kwargs["tag"], "v9.0")
        self.assertTrue(fetch_kwargs["include_prerelease"])
        self.assertEqual(fetch_kwargs["token"], "tok")
        self.assertEqual(fetch_kwargs["timeout"], 30.0)
        self.assertIsNotNone(fetch_kwargs["session"])
        self.assertEqual(download_mock.call_count, 1)
        chosen, used_opts = download_mock.call_args.args[:2]
        self.assertEqual([item["name"] for item in chosen], ["Tool-Setup.exe"])
        self.assertEqual(used_opts.out_dir, out)
        self.assertEqual(download_mock.call_args.kwargs["out_dir"], out)
        self.assertEqual(download_mock.call_args.kwargs["token"], "tok")
        self.assertTrue(any("下载完成" in line for line in logs))

    def test_cmd_releases_list_and_dry_run(self):
        release = _gh_release(
            assets=[
                _gh_asset("Tool-Setup.exe", 10, 1),
                _gh_asset("Tool-1.0-linux.tar.gz", 20, 2),
            ]
        )
        args = cli_mod.build_parser().parse_args([
            "releases", "https://github.com/acme/tool/releases/tag/v1.2.3",
            "--platform", "windows", "--arch", "x64", "--list",
        ])
        logs = []
        with mock.patch.object(github_mod, "fetch_release", return_value=release) as fetch_mock, \
                mock.patch.object(github_mod, "download_release_assets") as download_mock, \
                mock.patch.object(core_mod, "log", logs.append):
            rc = cli_mod.cmd_releases(args)
        self.assertEqual(rc, 0)
        self.assertEqual(fetch_mock.call_args.kwargs["tag"], "v1.2.3")
        download_mock.assert_not_called()
        self.assertTrue(any("Tool-Setup.exe" in line for line in logs))
        self.assertTrue(any(line.lstrip().startswith("* Tool-Setup.exe") for line in logs))
        self.assertTrue(any("Tool-1.0-linux.tar.gz" in line for line in logs))

        args = cli_mod.build_parser().parse_args([
            "releases", "acme/tool", "--platform", "windows", "--arch", "x64",
            "--dry-run",
        ])
        logs = []
        with mock.patch.object(github_mod, "fetch_release", return_value=release), \
                mock.patch.object(github_mod, "download_release_assets") as download_mock, \
                mock.patch.object(core_mod, "log", logs.append):
            rc = cli_mod.cmd_releases(args)
        self.assertEqual(rc, 0)
        download_mock.assert_not_called()
        self.assertTrue(any("资产列表" in line for line in logs))

        no_match = _gh_release(assets=[_gh_asset("Tool-1.0-linux.tar.gz", 20, 2)])
        args = cli_mod.build_parser().parse_args([
            "releases", "acme/tool", "--platform", "windows", "--arch", "x64",
            "--dry-run",
        ])
        logs = []
        with mock.patch.object(github_mod, "fetch_release", return_value=no_match), \
                mock.patch.object(github_mod, "download_release_assets") as download_mock, \
                mock.patch.object(core_mod, "log", logs.append):
            rc = cli_mod.cmd_releases(args)
        self.assertEqual(rc, 1)
        download_mock.assert_not_called()
        self.assertTrue(any("提示" in line for line in logs))

        args = cli_mod.build_parser().parse_args([
            "releases", "acme/tool", "--platform", "windows", "--arch", "x64",
            "--list",
        ])
        with mock.patch.object(github_mod, "fetch_release", return_value=no_match), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            self.assertEqual(cli_mod.cmd_releases(args), 0)

    def test_cmd_releases_failures(self):
        logs = []
        args = cli_mod.build_parser().parse_args(["releases", "not-a-target"])
        with mock.patch.object(core_mod, "log", logs.append):
            self.assertEqual(cli_mod.cmd_releases(args), 1)
        self.assertTrue(any("无法识别目标" in line for line in logs))

        args = cli_mod.build_parser().parse_args(["releases", "acme/tool"])
        logs = []
        with mock.patch.object(
            github_mod,
            "fetch_release",
            side_effect=github_mod.GitHubReleaseError("rate limited"),
        ), mock.patch.object(core_mod, "log", logs.append):
            self.assertEqual(cli_mod.cmd_releases(args), 1)
        self.assertTrue(any("获取失败" in line and "rate limited" in line for line in logs))

        args = cli_mod.build_parser().parse_args(["releases", "acme/tool"])
        logs = []
        with mock.patch.object(
            github_mod, "fetch_release", return_value=_gh_release(assets=[])
        ), mock.patch.object(core_mod, "log", logs.append):
            self.assertEqual(cli_mod.cmd_releases(args), 1)
        self.assertTrue(any("没有可下载资产" in line for line in logs))

        no_match = _gh_release(assets=[_gh_asset("Tool-1.0-linux.tar.gz", 20, 2)])
        args = cli_mod.build_parser().parse_args([
            "releases", "acme/tool", "--platform", "windows", "--arch", "x64",
        ])
        logs = []
        with mock.patch.object(github_mod, "fetch_release", return_value=no_match), \
                mock.patch.object(core_mod, "log", logs.append):
            self.assertEqual(cli_mod.cmd_releases(args), 1)
        self.assertTrue(any("无法选择安装包" in line for line in logs))

        args = cli_mod.build_parser().parse_args(["releases", "acme/tool"])
        logs = []
        with mock.patch.object(
            github_mod, "fetch_release", return_value=_gh_release()
        ), mock.patch.object(
            github_mod,
            "download_release_assets",
            return_value=core_mod.DownloadResult(False, 0, 1),
        ), mock.patch.object(core_mod, "log", logs.append):
            self.assertEqual(cli_mod.cmd_releases(args), 1)
        self.assertTrue(any("下载失败" in line for line in logs))

    def test_cmd_auto_github_release_and_direct_asset(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        out = Path(tmp.name)
        release = _gh_release(
            tag="v1.2.3",
            assets=[
                _gh_asset("Tool-Setup.exe", 10, 1),
                _gh_asset("Tool-Setup.dmg", 20, 2),
                _gh_asset("Tool-Setup.AppImage", 30, 3),
            ],
        )
        args = cli_mod.build_parser().parse_args([
            "auto", "https://github.com/acme/tool/releases/tag/v1.2.3",
            "-o", str(out),
        ])
        logs = []
        with mock.patch.object(cli_mod, "analyze_url") as analyze_mock, \
                mock.patch.object(github_mod, "current_platform", return_value="windows"), \
                mock.patch.object(github_mod, "current_arch", return_value="x64"), \
                mock.patch.object(github_mod, "fetch_release", return_value=release) as fetch_mock, \
                mock.patch.object(
                    github_mod,
                    "download_release_assets",
                    return_value=core_mod.DownloadResult(True, 1, 0),
                ) as download_mock, \
                mock.patch.object(core_mod, "log", logs.append):
            rc = cli_mod.cmd_auto(args)
        self.assertEqual(rc, 0)
        analyze_mock.assert_not_called()
        self.assertEqual(fetch_mock.call_args.args[:2], ("acme", "tool"))
        self.assertEqual(fetch_mock.call_args.kwargs["tag"], "v1.2.3")
        chosen = download_mock.call_args.args[0]
        self.assertEqual([item["name"] for item in chosen], ["Tool-Setup.exe"])

        args = cli_mod.build_parser().parse_args([
            "auto", "https://github.com/acme/tool/releases/download/v1.2.3/Tool-Setup.exe",
            "-o", str(out),
        ])
        asset_url = "https://github.com/acme/tool/releases/download/v1.2.3/Tool-Setup.exe"
        with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "secret"}, clear=True), \
                mock.patch.object(cli_mod, "analyze_url") as analyze_mock, \
                mock.patch.object(cli_mod, "download", return_value=core_mod.DownloadResult(True, 1, 0)) as download_mock, \
                mock.patch.object(github_mod, "fetch_release") as fetch_mock, \
                mock.patch.object(core_mod, "log", lambda msg: None):
            rc = cli_mod.cmd_auto(args)
        self.assertEqual(rc, 0)
        analyze_mock.assert_not_called()
        fetch_mock.assert_not_called()
        self.assertEqual(download_mock.call_args.args[0], "file")
        self.assertEqual(download_mock.call_args.args[1], [asset_url])
        self.assertEqual(
            download_mock.call_args.args[2].headers["Authorization"],
            "Bearer secret",
        )

        args = cli_mod.build_parser().parse_args([
            "auto", "https://github.com/acme/tool/releases/latest",
        ])
        logs = []
        with mock.patch.object(cli_mod, "analyze_url") as analyze_mock, \
                mock.patch.object(
                    github_mod,
                    "fetch_release",
                    side_effect=github_mod.GitHubReleaseError("boom"),
                ), mock.patch.object(core_mod, "log", logs.append):
            rc = cli_mod.cmd_auto(args)
        self.assertEqual(rc, 1)
        analyze_mock.assert_not_called()
        self.assertTrue(any("获取失败" in line for line in logs))

    def test_main_routes_github_url_to_auto_and_releases_command(self):
        auto_calls = []
        release_calls = []

        def fake_auto(args):
            auto_calls.append(args)
            return 0

        def fake_releases(args):
            release_calls.append(args)
            return 0

        url = "https://github.com/acme/tool/releases/tag/v1.2.3"
        with mock.patch.object(cli_mod, "cmd_auto", fake_auto), \
                mock.patch.object(sys, "argv", ["CrawlerTool.py", url, "--dry-run"]):
            self.assertEqual(cli_mod.main(), 0)
        self.assertEqual(auto_calls[0].urls, [url])
        self.assertTrue(auto_calls[0].dry_run)

        with mock.patch.object(cli_mod, "cmd_releases", fake_releases), \
                mock.patch.object(sys, "argv", ["CrawlerTool.py", "releases", "acme/tool", "--list"]):
            self.assertEqual(cli_mod.main(), 0)
        self.assertEqual(release_calls[0].targets, ["acme/tool"])
        self.assertTrue(release_calls[0].list)

    def test_fetch_releases_filters_drafts_and_params(self):
        session = _GitHubSession(
            [
                _gh_release(tag="v2.0.0-draft", draft=True),
                _gh_release(
                    tag="v2.0.0-beta",
                    prerelease=True,
                    assets=[_gh_asset("Tool-beta.exe", 20, 2, "v2.0.0-beta")],
                ),
                _gh_release(tag="v1.2.3"),
            ]
        )
        releases = github_mod.fetch_releases(
            "acme",
            "tool",
            page=2,
            limit=15,
            token="tok",
            session=session,
            timeout=9,
        )
        self.assertEqual([item["tag_name"] for item in releases], ["v2.0.0-beta", "v1.2.3"])
        self.assertTrue(releases[0]["prerelease"])
        self.assertEqual(releases[0]["assets"][0]["name"], "Tool-beta.exe")
        self.assertEqual(releases[1]["owner"], "acme")
        self.assertEqual(releases[1]["body"], "")
        url, kwargs = session.calls[0]
        self.assertEqual(url, "https://api.github.com/repos/acme/tool/releases")
        self.assertEqual(kwargs["params"], {"per_page": 15, "page": 2})
        self.assertEqual(kwargs["timeout"], 9)
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer tok")

        with self.assertRaises(github_mod.GitHubReleaseError) as ctx:
            github_mod.fetch_releases(
                "acme",
                "tool",
                session=_GitHubSession(_GitHubResp({"message": "Not Found"}, 404)),
            )
        self.assertIn("acme/tool", str(ctx.exception))

        with self.assertRaises(github_mod.GitHubReleaseError) as ctx:
            github_mod.fetch_releases(
                "acme",
                "tool",
                session=_GitHubSession(_GitHubResp({"message": "API rate limit exceeded"}, 403)),
            )
        self.assertIn("速率限制", str(ctx.exception))

        with self.assertRaises(github_mod.GitHubReleaseError) as ctx:
            github_mod.fetch_releases(
                "acme", "tool", session=_GitHubSession({"tag_name": "v1"})
            )
        self.assertIn("格式异常", str(ctx.exception))

    def test_search_repositories_parses_items(self):
        payload = {
            "items": [
                {
                    "full_name": "acme/tool",
                    "html_url": "https://github.com/acme/tool",
                    "description": "Useful tool",
                    "stargazers_count": 123,
                    "owner": {
                        "login": "acme",
                        "avatar_url": "https://avatars.example/acme.png",
                    },
                },
                {
                    "name": "fallback",
                    "owner": {"login": "acme"},
                    "stargazers_count": "bad",
                },
                {"full_name": "bad name/repo"},
                "ignored",
            ]
        }
        session = _GitHubSession(payload)
        repos = github_mod.search_repositories(
            "tool", page=2, limit=7, token="tok", session=session, timeout=8
        )
        self.assertEqual([item["full_name"] for item in repos], ["acme/tool", "acme/fallback"])
        self.assertEqual(repos[0]["stars"], 123)
        self.assertEqual(repos[0]["avatar_url"], "https://avatars.example/acme.png")
        self.assertEqual(repos[1]["stars"], 0)
        self.assertEqual(repos[1]["html_url"], "https://github.com/acme/fallback")
        url, kwargs = session.calls[0]
        self.assertEqual(url, "https://api.github.com/search/repositories")
        self.assertEqual(kwargs["params"], {"q": "tool", "per_page": 7, "page": 2})
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer tok")

        with self.assertRaises(github_mod.GitHubReleaseError) as ctx:
            github_mod.search_repositories(" ")
        self.assertIn("关键词", str(ctx.exception))

        with self.assertRaises(github_mod.GitHubReleaseError) as ctx:
            github_mod.search_repositories(
                "tool", session=_GitHubSession(_GitHubResp({"items": {}}, 200))
            )
        self.assertIn("格式异常", str(ctx.exception))

    def test_search_release_results_direct_target_and_versions(self):
        release = _gh_release(
            tag="v1.2.3",
            assets=[
                _gh_asset("Tool-Setup.exe", 10, 1),
                _gh_asset("Tool-Setup.dmg", 20, 2),
            ],
        )
        pre = _gh_release(
            tag="v2.0.0-beta",
            name="Tool 2 beta",
            prerelease=True,
            assets=[_gh_asset("Tool-Setup.exe", 30, 3, "v2.0.0-beta")],
        )
        session = _GitHubSession([_gh_release(tag="v2-draft", draft=True), pre, release])
        with mock.patch.object(github_mod, "current_platform", return_value="windows"), \
                mock.patch.object(github_mod, "current_arch", return_value="x64"):
            results = github_mod.search_release_results("acme/tool", session=session)
        self.assertEqual(len(results), 2)
        first = results[0]
        self.assertEqual(first["source"], "github")
        self.assertEqual(first["kind"], "software")
        self.assertEqual(first["title"], "acme/tool v2.0.0-beta (预发布)")
        self.assertEqual(first["tag"], "v2.0.0-beta")
        self.assertTrue(first["prerelease"])
        self.assertEqual(first["asset_name"], "Tool-Setup.exe")
        self.assertEqual(first["url"], "https://github.com/acme/tool/releases/tag/v2.0.0-beta")
        self.assertEqual(first["page_url"], first["url"])
        self.assertIn("当前系统推荐：Tool-Setup.exe", first["description"])
        self.assertEqual(first["assets"][0]["name"], "Tool-Setup.exe")
        self.assertEqual(results[1]["tag"], "v1.2.3")
        self.assertEqual(results[1]["asset_name"], "Tool-Setup.exe")
        self.assertEqual(
            session.calls[0][1]["params"],
            {"per_page": 20, "page": 1},
        )

        asset_url = "https://github.com/acme/tool/releases/download/v1.2.3/Tool-Setup.exe"
        session = _GitHubSession(release)
        with mock.patch.object(github_mod, "current_platform", return_value="windows"), \
                mock.patch.object(github_mod, "current_arch", return_value="x64"):
            results = github_mod.search_release_results(asset_url, session=session)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["url"], asset_url)
        self.assertEqual(results[0]["asset_url"], asset_url)
        self.assertEqual(results[0]["page_url"], "https://github.com/acme/tool/releases/tag/v1.2.3")
        self.assertEqual(
            session.calls[0][0],
            "https://api.github.com/repos/acme/tool/releases/tags/v1.2.3",
        )

        session = _GitHubSession([])
        with self.assertRaises(github_mod.GitHubReleaseError) as ctx:
            github_mod.search_release_results("acme/tool", session=session)
        self.assertIn("暂无", str(ctx.exception))

    def test_search_release_results_keyword_repositories_and_errors(self):
        repo_payload = {
            "items": [
                {"full_name": "acme/empty", "owner": {"login": "acme"}},
                {
                    "full_name": "acme/tool",
                    "owner": {
                        "login": "acme",
                        "avatar_url": "https://avatars.example/acme.png",
                    },
                },
            ]
        }
        release1 = _gh_release(tag="v1.2.3")
        release2 = _gh_release(tag="v1.1.0", assets=[_gh_asset("Tool-Setup.exe", 5, 2, "v1.1.0")])
        session = _GitHubSession(repo_payload, [], [release1, release2])
        with mock.patch.object(github_mod, "current_platform", return_value="windows"), \
                mock.patch.object(github_mod, "current_arch", return_value="x64"):
            results = github_mod.search_release_results(
                "tool", limit=5, token="tok", session=session
            )
        self.assertEqual([item["tag"] for item in results], ["v1.2.3", "v1.1.0"])
        self.assertEqual(results[0]["cover"], "https://github.com/acme.png?size=128")
        self.assertEqual(len(session.calls), 3)
        self.assertEqual(session.calls[0][0], "https://api.github.com/search/repositories")
        self.assertEqual(session.calls[0][1]["params"]["q"], "tool")
        self.assertEqual(session.calls[1][0], "https://api.github.com/repos/acme/empty/releases")
        self.assertEqual(session.calls[2][0], "https://api.github.com/repos/acme/tool/releases")
        self.assertEqual(session.calls[2][1]["params"], {"per_page": 5, "page": 1})

        session = _GitHubSession(
            {"items": [{"full_name": "acme/tool", "owner": {"login": "acme"}}]},
            _GitHubResp({"message": "API rate limit exceeded"}, 403),
        )
        with self.assertRaises(github_mod.GitHubReleaseError) as ctx:
            github_mod.search_release_results("tool", session=session)
        self.assertIn("速率限制", str(ctx.exception))


class TestDouyinProfile(unittest.TestCase):
    SEC = "MS4wLjABAAAAW_test-sec_uid"

    def test_sec_uid_from_user_url(self):
        self.assertEqual(
            ct.douyin_sec_uid(f"https://www.douyin.com/user/{self.SEC}?from_tab_name=main"),
            self.SEC,
        )
        self.assertEqual(ct.douyin_sec_uid("https://www.douyin.com/video/123456789"), "")

    def test_limit_truncates(self):
        page = {
            "status_code": 0,
            "has_more": 1,
            "max_cursor": 99,
            "aweme_list": [
                {"aweme_id": "1", "desc": "a"},
                {"aweme_id": "2", "desc": "b"},
                {"aweme_id": "3", "desc": "c"},
            ],
        }
        session = _SeqSession([page])
        with mock.patch.object(core_mod, "log", lambda msg: None):
            videos = ct.douyin_user_videos(self.SEC, session, limit=2)
        self.assertEqual([v["aweme_id"] for v in videos], ["1", "2"])
        self.assertEqual(len(session.calls), 1)

    def test_pagination_and_dedupe(self):
        first = {
            "status_code": 0,
            "has_more": 1,
            "max_cursor": 100,
            "aweme_list": [{"aweme_id": "1", "desc": "a"}, {"aweme_id": "2", "desc": "b"}],
        }
        second = {
            "status_code": 0,
            "has_more": 0,
            "max_cursor": 200,
            "aweme_list": [{"aweme_id": "2", "desc": "b"}, {"aweme_id": "3", "desc": "c"}],
        }
        session = _SeqSession([first, second])
        with mock.patch.object(core_mod, "log", lambda msg: None):
            videos = ct.douyin_user_videos(self.SEC, session)
        self.assertEqual([v["aweme_id"] for v in videos], ["1", "2", "3"])
        self.assertEqual(session.calls[1][1]["params"]["max_cursor"], 100)

    def test_signature_blocked_returns_empty(self):
        session = _SeqSession([{"status_code": 11110, "status_msg": "shark_fail_1"}])
        meta = {}
        with mock.patch.object(core_mod, "log", lambda msg: None):
            self.assertEqual(ct.douyin_user_videos(self.SEC, session, _meta=meta), [])
        self.assertFalse(meta["complete"])
        self.assertIn("status", meta["reason"])

    def test_partial_api_marks_incomplete(self):
        page = {
            "status_code": 0,
            "has_more": 1,
            "max_cursor": 100,
            "aweme_list": [{"aweme_id": "111111", "desc": "a"}],
        }
        meta = {}
        session = _SeqSession([page, {"status_code": 11110, "status_msg": "shark_fail_1"}])
        with mock.patch.object(core_mod, "log", lambda msg: None):
            videos = ct.douyin_user_videos(self.SEC, session, _meta=meta)
        self.assertEqual([v["aweme_id"] for v in videos], ["111111"])
        self.assertFalse(meta["complete"])

    def test_duplicate_cursor_marks_incomplete(self):
        page = {
            "status_code": 0,
            "has_more": 1,
            "max_cursor": 100,
            "aweme_list": [{"aweme_id": "111111", "desc": "a"}],
        }
        meta = {}
        session = _SeqSession([page, page])
        with mock.patch.object(core_mod, "log", lambda msg: None):
            videos = ct.douyin_user_videos(self.SEC, session, _meta=meta)
        self.assertEqual(len(videos), 1)
        self.assertFalse(meta["complete"])

    def test_request_error_returns_empty(self):
        session = _SeqSession([RuntimeError("boom")])
        with mock.patch.object(core_mod, "log", lambda msg: None):
            self.assertEqual(ct.douyin_user_videos(self.SEC, session), [])

    def test_links_from_html_dedupes_and_limits(self):
        dom = (
            "<html><body>"
            '<a href="/video/111111">A</a>'
            '<a href="/video/222222">B</a>'
            '<a href="/video/111111">A again</a>'
            '<a href="/note/333333">C</a>'
            '<a href="/user/xyz">profile</a>'
            "</body></html>"
        )
        videos = ct._douyin_links_from_html(dom)
        self.assertEqual(
            [v["aweme_id"] for v in videos], ["111111", "222222", "333333"]
        )
        self.assertEqual(videos[0]["title"], "A")

        limited = ct._douyin_links_from_html(dom, 1)
        self.assertEqual([v["aweme_id"] for v in limited], ["111111"])
        self.assertEqual(ct._douyin_links_from_html("<html></html>"), [])

    def test_first_url_from_share_text(self):
        text = (
            "7.48 dAG:/ j@c.aA 01/27 :4pm 原神二创。#原神7.2 "
            "https://v.douyin.com/2HS3J837aRY/ 复制此链接，打开Dou音搜索，直接观看视频！"
        )
        self.assertEqual(ct.first_url(text), "https://v.douyin.com/2HS3J837aRY/")
        self.assertEqual(ct.first_url("https://example.com/a.png，"), "https://example.com/a.png")
        self.assertEqual(ct.first_url("没有链接"), "")

    def test_image_suffix_fallback(self):
        self.assertEqual(ct._image_suffix("https://p/1.WEBP?x=1"), ".webp")
        self.assertEqual(ct._image_suffix("https://p/2.jpeg"), ".jpeg")
        self.assertEqual(ct._image_suffix("https://p/no-ext"), ".jpg")

    def test_save_images_uses_ordered_names(self):
        calls = {}

        def fake_download(urls, opts, names=None, *, convert_format=None):
            calls["urls"] = list(urls)
            calls["names"] = names
            calls["convert_format"] = convert_format
            return ct.DownloadResult(True, len(urls), 0)

        with mock.patch.object(dy_mod, "download_image_list", fake_download):
            saved = ct.douyin_save_images(
                ["https://p/1.webp", "https://p/2.png", "https://p/3"],
                Path("out"),
                ct.DownloadOptions(out_dir=Path("out")),
            )
            self.assertEqual(saved, 3)
            self.assertEqual(calls["names"], ["001.jpg", "002.jpg", "003.jpg"])
            self.assertEqual(calls["convert_format"], "jpg")

            saved = ct.douyin_save_images(
                ["https://p/1.webp", "https://p/2.png"],
                Path("out"),
                ct.DownloadOptions(out_dir=Path("out")),
                image_format="png",
            )
        self.assertEqual(saved, 2)
        self.assertEqual(calls["names"], ["001.png", "002.png"])
        self.assertEqual(calls["convert_format"], "png")

    def test_batch_parallel_when_more_than_threshold(self):
        videos = [{"aweme_id": str(100000 + i), "title": f"v{i}"} for i in range(10)]
        seen = []

        def fake_item(index, total, item, session, opts, **kwargs):
            seen.append(index)
            return ("ok", "")

        logs = []
        with mock.patch.object(dy_mod, "douyin_download_item", fake_item), \
                mock.patch.object(core_mod, "log", logs.append):
            done, skipped = ct.douyin_download_batch(
                videos, mock.Mock(), ct.DownloadOptions(), workers=4
            )
        self.assertEqual((done, skipped), (10, 0))
        self.assertEqual(sorted(seen), list(range(1, 11)))
        self.assertTrue(any("启用 4 线程并行下载" in line for line in logs))

    def test_batch_serial_when_few_items(self):
        videos = [{"aweme_id": str(200000 + i), "title": f"v{i}"} for i in range(8)]

        def fake_item(index, total, item, session, opts, **kwargs):
            return ("skip", "") if index % 2 else ("ok", "")

        logs = []
        with mock.patch.object(dy_mod, "douyin_download_item", fake_item), \
                mock.patch.object(core_mod, "log", logs.append):
            done, skipped = ct.douyin_download_batch(
                videos, mock.Mock(), ct.DownloadOptions(), workers=4
            )
        self.assertEqual((done, skipped), (4, 4))
        self.assertFalse(any("并行下载" in line for line in logs))

    def test_batch_survives_item_exception(self):
        videos = [{"aweme_id": str(300000 + i), "title": f"v{i}"} for i in range(9)]

        def fake_item(index, total, item, session, opts, **kwargs):
            if index == 3:
                raise RuntimeError("boom")
            return ("ok", "")

        with mock.patch.object(dy_mod, "douyin_download_item", fake_item), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            done, _ = ct.douyin_download_batch(
                videos, mock.Mock(), ct.DownloadOptions(), workers=2
            )
        self.assertEqual(done, 8)

    def test_batch_reports_aggregate_progress_monotonically(self):
        videos = [
            {"aweme_id": str(400000 + i), "title": f"v{i}"} for i in range(9)
        ]
        progress = []

        def fake_item(index, total, item, session, opts, **kwargs):
            opts.progress(40.0)
            opts.progress(80.0)
            return ("ok", "")

        with mock.patch.object(dy_mod, "douyin_download_item", fake_item), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            done, skipped = ct.douyin_download_batch(
                videos,
                mock.Mock(),
                ct.DownloadOptions(progress=progress.append),
                workers=3,
            )
        self.assertEqual((done, skipped), (9, 0))
        self.assertTrue(progress)
        self.assertEqual(progress[-1], 100.0)
        self.assertTrue(all(b >= a for a, b in zip(progress, progress[1:])))

    def test_download_item_images_and_skip(self):
        detail = {"title": "图文", "images": ["https://p/1.jpg"], "video_id": "v"}
        video_done = {"title": "视频", "images": [], "video_id": "v",
                      "play_url": "u1", "play_720_url": "", "playwm_url": ""}

        def fake_extract(url, session, **kwargs):
            return detail if url.endswith("111111") else video_done

        calls = {}

        def fake_save(images, out_dir, opts, **kwargs):
            calls["out"] = out_dir
            calls["save_kwargs"] = kwargs
            return 1

        video_calls = []

        def fake_video(urls, opts, **kwargs):
            video_calls.append(kwargs)
            return result

        result = mock.Mock(ok=True, succeeded=1)
        with mock.patch.object(dy_mod, "douyin_extract", fake_extract), \
                mock.patch.object(dy_mod, "douyin_save_images", fake_save), \
                mock.patch.object(dy_mod, "video_download_urls", fake_video), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            status, message = ct.douyin_download_item(
                1, 2, {"aweme_id": "111111", "title": "t"},
                mock.Mock(), ct.DownloadOptions(),
            )
            self.assertEqual(status, "ok")
            self.assertIn("图文: 1/1", message)
            self.assertEqual(calls["save_kwargs"]["image_format"], "jpg")

            status, message = ct.douyin_download_item(
                2, 2, {"aweme_id": "222222", "title": "t"},
                mock.Mock(), ct.DownloadOptions(),
            )
            self.assertEqual(status, "ok")
            self.assertEqual(video_calls[-1]["container"], "mp4")

            ct.douyin_download_item(
                1, 2, {"aweme_id": "111111", "title": "t"},
                mock.Mock(), ct.DownloadOptions(), image_format="png",
            )
            self.assertEqual(calls["save_kwargs"]["image_format"], "png")
            ct.douyin_download_item(
                2, 2, {"aweme_id": "222222", "title": "t"},
                mock.Mock(), ct.DownloadOptions(), video_format="webm",
            )
            self.assertEqual(video_calls[-1]["container"], "webm")

            status, message = ct.douyin_download_item(
                1, 2, {"aweme_id": "111111", "title": "t"},
                mock.Mock(), ct.DownloadOptions(), videos_only=True,
            )
            self.assertEqual(status, "skip")
            self.assertIn("图文作品", message)

    def test_headless_without_browser(self):
        with mock.patch.object(dy_mod, "edge_binary", lambda: None), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            self.assertEqual(ct.douyin_user_videos_headless("SEC"), [])

    def test_headless_scrolls_until_limit(self):
        state = {
            "html": '<html><body><!--' + "x" * 6000 + '--><a href="/video/111111">A</a>',
            "n": 0,
        }

        class _FakeCdp:
            def __init__(self, ws_url, timeout=20.0):
                self.calls = []

            def call(self, method, **params):
                self.calls.append(method)
                return {}

            def evaluate(self, expression):
                if "outerHTML" in expression:
                    return state["html"]
                state["n"] += 1
                state["html"] += f'<a href="/video/{700000 + state["n"]}">X</a>'
                return None

            def close(self):
                return None

        fake_proc = mock.Mock()
        with mock.patch.object(dy_mod, "edge_binary", lambda: "msedge.exe"), \
                mock.patch.object(ct.subprocess, "Popen", lambda *a, **kw: fake_proc), \
                mock.patch.object(dy_mod, "_wait_debug_target", lambda *a, **kw: "ws://x"), \
                mock.patch.object(dy_mod, "_Cdp", _FakeCdp), \
                mock.patch.object(ct.tempfile, "mkdtemp", lambda *a, **kw: "T"), \
                mock.patch.object(ct.shutil, "rmtree", lambda *a, **kw: None), \
                mock.patch.object(ct.time, "sleep", lambda *a, **kw: None), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            videos = ct.douyin_user_videos_headless("SEC", limit=2)
        self.assertEqual([v["aweme_id"] for v in videos], ["111111", "700001"])
        fake_proc.terminate.assert_called_once()

    def test_headless_reports_short_html(self):
        class _FakeCdp:
            def __init__(self, ws_url, timeout=20.0):
                pass

            def call(self, method, **params):
                return {}

            def evaluate(self, expression):
                return "<html></html>" if "outerHTML" in expression else None

            def close(self):
                return None

        with mock.patch.object(dy_mod, "edge_binary", lambda: "msedge.exe"), \
                mock.patch.object(ct.subprocess, "Popen", lambda *a, **kw: mock.Mock()), \
                mock.patch.object(dy_mod, "_wait_debug_target", lambda *a, **kw: "ws://x"), \
                mock.patch.object(dy_mod, "_Cdp", _FakeCdp), \
                mock.patch.object(ct.tempfile, "mkdtemp", lambda *a, **kw: "T"), \
                mock.patch.object(ct.shutil, "rmtree", lambda *a, **kw: None), \
                mock.patch.object(ct.time, "sleep", lambda *a, **kw: None), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            self.assertEqual(ct.douyin_user_videos_headless("SEC", wait=0.2), [])

    def test_headless_injects_cookies(self):
        seen = []

        class _FakeCdp:
            def __init__(self, ws_url, timeout=20.0):
                pass

            def call(self, method, **params):
                seen.append((method, params))
                return {}

            def evaluate(self, expression):
                return "<html></html>" if "outerHTML" in expression else None

            def close(self):
                return None

        with mock.patch.object(dy_mod, "edge_binary", lambda: "msedge.exe"), \
                mock.patch.object(ct.subprocess, "Popen", lambda *a, **kw: mock.Mock()), \
                mock.patch.object(dy_mod, "_wait_debug_target", lambda *a, **kw: "ws://x"), \
                mock.patch.object(dy_mod, "_Cdp", _FakeCdp), \
                mock.patch.object(dy_mod, "load_cookie_dict", lambda *a, **kw: {"sid": "abc"}), \
                mock.patch.object(dy_mod, "_parse_cookie_string", lambda value: {}), \
                mock.patch.object(ct.tempfile, "mkdtemp", lambda *a, **kw: "T"), \
                mock.patch.object(ct.shutil, "rmtree", lambda *a, **kw: None), \
                mock.patch.object(ct.time, "sleep", lambda *a, **kw: None), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            ct.douyin_user_videos_headless("SEC", wait=0.2, cookie_file="c.json")

        cookie_calls = [p for m, p in seen if m == "Network.setCookie"]
        self.assertEqual(len(cookie_calls), 1)
        self.assertEqual(cookie_calls[0]["name"], "sid")
        self.assertEqual(cookie_calls[0]["value"], "abc")
        self.assertEqual(cookie_calls[0]["domain"], ".douyin.com")

    def test_extract_images_from_note(self):
        payload = {
            "loaderData": {
                "video_(id)/page": {
                    "videoInfoRes": {
                        "item_list": [{
                            "desc": "原神二创",
                            "author": {"nickname": "作者"},
                            "video": {
                                "play_addr": {
                                    "uri": "v1",
                                    "url_list": ["https://x/aweme/v1/playwm/?video_id=v1"],
                                }
                            },
                            "images": [
                                {"download_url_list": ["https://p/1.jpg"],
                                 "url_list": ["https://p/1b.jpg"]},
                                {"url_list": ["https://p/2.webp"]},
                                {"uri": "no-url"},
                                {"url_list": ["https://p/4-water.jpg"],
                                 "download_url_list": ["https://p/4b.jpg"]},
                            ],
                        }]
                    }
                }
            }
        }
        html = ("<html><script>window._ROUTER_DATA = "
                + json.dumps(payload) + ";</script></html>")

        class _Resp:
            content = html.encode("utf-8")

            def raise_for_status(self):
                return None

        class _Sess:
            def get(self, *a, **kw):
                return _Resp()

        with mock.patch.object(dy_mod, "load_cookie_dict", lambda *a, **kw: {}), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            info = ct.douyin_extract(
                "https://www.douyin.com/video/7704881215769155441", _Sess()
            )
        self.assertIsNotNone(info)
        self.assertEqual(
            info["images"],
            ["https://p/1b.jpg", "https://p/2.webp", "https://p/4b.jpg"],
        )
        self.assertEqual(info["title"], "原神二创")


def _share_payload(items):
    return json.dumps(
        {"loaderData": {"video_(id)/page": {"videoInfoRes": {"item_list": items}}}}
    )


def _share_html(items):
    return "<html><script>window._ROUTER_DATA = " + _share_payload(items) + ";</script></html>"


class _FakePage:
    def __init__(self, text, url):
        self.text = text
        self.url = url


class _FakeStealthSession:
    """按顺序返回预置响应, 并记录每次 fetch 的地址。"""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.closed = False

    def fetch(self, url, headers=None):
        self.calls.append((url, dict(headers or {})))
        if not self.responses:
            raise AssertionError(f"unexpected fetch: {url}")
        return self.responses.pop(0)

    def close(self):
        self.closed = True


class TestDouyinAnonymousShare(unittest.TestCase):
    def _patch_time(self):
        return (
            mock.patch.object(dy_mod.time, "monotonic", lambda: 1000.0),
            mock.patch.object(dy_mod.time, "sleep", lambda *a, **kw: None),
        )

    def test_items_from_share_html(self):
        item = {"desc": "标题", "video": {"play_addr": {"url_list": ["https://v/1"]}}}
        self.assertEqual(dy_mod._items_from_share_html(_share_html([item])), [item])
        self.assertEqual(dy_mod._items_from_share_html("<html>no data</html>"), [])
        self.assertEqual(dy_mod._items_from_share_html("_ROUTER_DATA = {bad"), [])
        self.assertEqual(dy_mod._items_from_share_html(""), [])

    def test_anonymous_retries_same_session(self):
        """干净地址第一次只落 ttwid (items=0), 第二次同一会话才拿到数据。"""
        item = {"desc": "匿名作品"}
        clean_url = "https://www.iesdouyin.com/share/video/7716118809911790863/"
        client = _FakeStealthSession([
            _FakePage(_share_html([]), clean_url),                # 第 1 次: 空
            _FakePage(_share_html([item]), clean_url),            # 第 2 次: 命中
        ])
        sleep_a, sleep_b = self._patch_time()
        with mock.patch.object(dy_mod.stealth_bridge, "session", lambda **kw: client), \
                sleep_a, sleep_b:
            items = dy_mod._anonymous_share_items(
                "https://v.douyin.com/5cyz01tZ1PU/",
                "7716118809911790863",
                10.0,
                "auto",
            )
        self.assertEqual(items, [item])
        self.assertEqual([call[0] for call in client.calls], [clean_url, clean_url])
        self.assertEqual(client.calls[0][1]["Referer"], "https://www.douyin.com/")
        self.assertTrue(client.closed)

    def test_anonymous_falls_back_to_short_link(self):
        """干净地址无效时, 再跳短链, 并用跳转后带 share_sign 的地址重试。"""
        item = {"desc": "短链作品"}
        clean_url = "https://www.iesdouyin.com/share/video/7716118809911790863/"
        final_url = "https://www.iesdouyin.com/share/video/7716118809911790863/?share_sign=abc"
        client = _FakeStealthSession([
            _FakePage(_share_html([]), clean_url),
            _FakePage(_share_html([]), clean_url),
            _FakePage("<html>redirect</html>", final_url),        # 短链跳转
            _FakePage(_share_html([item]), final_url),            # 最终地址命中
        ])
        sleep_a, sleep_b = self._patch_time()
        with mock.patch.object(dy_mod.stealth_bridge, "session", lambda **kw: client), \
                sleep_a, sleep_b:
            items = dy_mod._anonymous_share_items(
                "https://v.douyin.com/5cyz01tZ1PU/",
                "7716118809911790863",
                10.0,
                "auto",
            )
        self.assertEqual(items, [item])
        self.assertEqual(
            [call[0] for call in client.calls],
            [clean_url, clean_url, "https://v.douyin.com/5cyz01tZ1PU/", final_url],
        )

    def test_anonymous_without_session_returns_empty(self):
        with mock.patch.object(dy_mod.stealth_bridge, "session", lambda **kw: None):
            items = dy_mod._anonymous_share_items(
                "https://v.douyin.com/5cyz01tZ1PU/", "7716118809911790863", 10.0, "off"
            )
        self.assertEqual(items, [])

    def test_extract_uses_anonymous_when_no_cookie(self):
        item = {
            "desc": "匿名标题",
            "author": {"nickname": "作者"},
            "video": {"play_addr": {"uri": "v1", "url_list": ["https://v/play"]}},
        }
        with mock.patch.object(dy_mod, "load_cookie_dict", lambda *a, **kw: {}), \
                mock.patch.object(dy_mod, "_parse_cookie_string", lambda value: {}), \
                mock.patch.object(dy_mod, "_douyin_detail_api", lambda *a, **kw: None), \
                mock.patch.object(dy_mod, "_anonymous_share_items", lambda *a, **kw: [item]), \
                mock.patch.object(dy_mod, "_share_items",
                                  lambda *a, **kw: self.fail("不应回退到 Cookie 路径")), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            info = ct.douyin_extract(
                "https://www.iesdouyin.com/share/video/7716118809911790863/",
                object(),
            )
        self.assertIsNotNone(info)
        self.assertEqual(info["title"], "匿名标题")
        self.assertEqual(info["author"], "作者")

    def test_extract_skips_anonymous_when_cookie_given(self):
        item = {"desc": "Cookie 标题", "video": {"play_addr": {"url_list": ["https://v/2"]}}}
        with mock.patch.object(dy_mod, "load_cookie_dict", lambda *a, **kw: {}), \
                mock.patch.object(dy_mod, "_parse_cookie_string", lambda value: {"sid": "x"}), \
                mock.patch.object(dy_mod, "_douyin_detail_api", lambda *a, **kw: None), \
                mock.patch.object(dy_mod, "_anonymous_share_items",
                                  lambda *a, **kw: self.fail("有 Cookie 时不应走匿名路径")), \
                mock.patch.object(dy_mod, "_share_items", lambda *a, **kw: [item]), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            info = ct.douyin_extract(
                "https://www.iesdouyin.com/share/video/7716118809911790863/",
                object(),
                cookie="sid=x",
            )
        self.assertIsNotNone(info)
        self.assertEqual(info["title"], "Cookie 标题")

    def _extract_item(self, item):
        with mock.patch.object(dy_mod, "load_cookie_dict", lambda *a, **kw: {}), \
                mock.patch.object(dy_mod, "_parse_cookie_string", lambda value: {}), \
                mock.patch.object(dy_mod, "_douyin_detail_api", lambda *a, **kw: None), \
                mock.patch.object(dy_mod, "_anonymous_share_items", lambda *a, **kw: [item]), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            return ct.douyin_extract(
                "https://www.iesdouyin.com/share/video/7716118809911790863/",
                object(),
            )

    def test_extract_images_only_work(self):
        """纯图文作品没有 play_addr, 不能因缺少播放地址被提前判失败。"""
        info = self._extract_item({
            "desc": "图文作品",
            "author": {"nickname": "作者"},
            "images": [
                {"url_list": ["https://p/1.jpg"]},
                {"download_url_list": ["https://p/2-water.jpg", "https://p/2.jpg"]},
            ],
        })
        self.assertIsNotNone(info)
        self.assertEqual(info["play_url"], "")
        self.assertEqual(info["play_720_url"], "")
        self.assertEqual(info["images"], ["https://p/1.jpg", "https://p/2.jpg"])

    def test_extract_rejects_item_without_video_or_images(self):
        self.assertIsNone(self._extract_item({"desc": "空作品"}))


class _FakeCapturePage:
    def __init__(self, hits):
        self.hits = hits
        self.goto_url = ""

    def goto(self, url, *a, **kw):
        self.goto_url = url

    def wait_capture(self, pattern, *a, **kw):
        self.pattern = pattern
        return self.hits

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class TestDouyinHeadlessDetail(unittest.TestCase):
    def test_capture_returns_matching_detail(self):
        detail = {
            "aweme_id": "7716118809911790863",
            "desc": "无头标题",
            "author": {"nickname": "作者"},
            "video": {"play_addr": {"uri": "v1", "url_list": ["https://v/1"]}},
        }
        hits = [{"json": {"aweme_detail": detail}, "status": 200}]
        page = _FakeCapturePage(hits)
        seen = {}

        class _Browser:
            def __init__(self, **kwargs):
                seen.update(kwargs)

            def __enter__(self):
                return page

            def __exit__(self, *exc):
                return False

        with mock.patch.object(dy_mod.stealth_bridge, "browser_class", lambda: _Browser), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            got = dy_mod._douyin_detail_headless("7716118809911790863", timeout=5)

        self.assertEqual(got, detail)
        self.assertEqual(page.goto_url, "https://www.douyin.com/video/7716118809911790863")
        self.assertIn("aweme/v1/web/aweme/detail", page.pattern)
        self.assertTrue(seen["headless"])
        self.assertEqual(seen["fingerprint"], "auto")

    def test_capture_ignores_other_video(self):
        hits = [{"json": {"aweme_detail": {"aweme_id": "999", "desc": "other"}}}]
        page = _FakeCapturePage(hits)

        class _Browser:
            def __init__(self, **kwargs):
                pass

            def __enter__(self):
                return page

            def __exit__(self, *exc):
                return False

        with mock.patch.object(dy_mod.stealth_bridge, "browser_class", lambda: _Browser), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            self.assertIsNone(dy_mod._douyin_detail_headless("7716118809911790863", timeout=5))

    def test_extract_falls_back_to_headless(self):
        detail = {
            "aweme_id": "7716118809911790863",
            "desc": "无头兜底",
            "author": {"nickname": "作者"},
            "video": {"play_addr": {"uri": "v1", "url_list": ["https://v/1"]}},
        }
        called = []

        def fake_headless(aweme_id, **kwargs):
            called.append((aweme_id, kwargs))
            return detail

        with mock.patch.object(dy_mod, "load_cookie_dict", lambda *a, **kw: {}), \
                mock.patch.object(dy_mod, "_parse_cookie_string", lambda value: {}), \
                mock.patch.object(dy_mod, "_anonymous_share_items", lambda *a, **kw: []), \
                mock.patch.object(dy_mod, "_share_items", lambda *a, **kw: []), \
                mock.patch.object(dy_mod, "_douyin_detail_headless", fake_headless), \
                mock.patch.object(dy_mod.stealth_bridge, "normalize_mode", lambda mode: "auto"), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            info = ct.douyin_extract(
                "https://www.iesdouyin.com/share/video/7716118809911790863/",
                object(),
                headless=True,
            )

        self.assertIsNotNone(info)
        self.assertEqual(info["title"], "无头兜底")
        self.assertEqual(called[0][0], "7716118809911790863")
        self.assertTrue(called[0][1]["headless"])

    def test_extract_skips_headless_when_stealth_off(self):
        called = []
        with mock.patch.object(dy_mod, "load_cookie_dict", lambda *a, **kw: {}), \
                mock.patch.object(dy_mod, "_parse_cookie_string", lambda value: {}), \
                mock.patch.object(dy_mod, "_anonymous_share_items", lambda *a, **kw: []), \
                mock.patch.object(dy_mod, "_share_items", lambda *a, **kw: []), \
                mock.patch.object(dy_mod, "_douyin_detail_headless",
                                  lambda *a, **kw: called.append(a) or None), \
                mock.patch.object(dy_mod.stealth_bridge, "normalize_mode", lambda mode: "off"), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            info = ct.douyin_extract(
                "https://www.iesdouyin.com/share/video/7716118809911790863/",
                object(),
            )
        self.assertIsNone(info)
        self.assertEqual(called, [])


class TestAwemeJson(unittest.TestCase):
    def test_extracts_ids_and_titles(self):
        payload = json.dumps(
            {
                "aweme_list": [
                    {"aweme_id": "7715036932287237414", "desc": "hi"},
                    {"aweme_id": "123", "desc": "too short"},
                ]
            }
        )
        self.assertEqual(
            ct._aweme_items_from_json(payload),
            [{"aweme_id": "7715036932287237414", "title": "hi"}],
        )

    def test_nested_payload_and_dedupe(self):
        payload = json.dumps(
            {
                "data": {
                    "item_list": [
                        {"aweme_id": "7715036932287237414", "desc": ""},
                        {"aweme_id": "7715036932287237414", "desc": "dup"},
                    ]
                }
            }
        )
        items = ct._aweme_items_from_json(payload)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["aweme_id"], "7715036932287237414")

    def test_invalid_payload(self):
        self.assertEqual(ct._aweme_items_from_json("not json"), [])
        self.assertEqual(ct._aweme_items_from_json(""), [])


class TestHeadlessCapture(unittest.TestCase):
    class FakePage:
        def __init__(self, payloads):
            self.payloads = list(payloads)
            self.scrolls = 0

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def set_cookies(self, cookies, domain=""):
            return len(cookies)

        def goto(self, url, timeout=30):
            self.url = url

        def capture(self, pattern, json_only=True, seen=None):
            return self.payloads.pop(0) if self.payloads else []

        def scroll(self, times=1, delay=1.0):
            self.scrolls += 1

        def html(self):
            return ""

    def test_capture_mode_collects_and_trims_limit(self):
        page = self.FakePage(
            [
                [
                    {
                        "text": json.dumps(
                            {
                                "aweme_list": [
                                    {"aweme_id": "7715036932287237414", "desc": "a"},
                                    {"aweme_id": "7715036932287237415", "desc": "b"},
                                ]
                            }
                        )
                    }
                ]
            ]
        )
        with mock.patch.object(stealth_mod, "normalize_mode", lambda mode: "auto"), \
                mock.patch.object(stealth_mod, "browser_class", lambda: (lambda **kw: page)), \
                mock.patch.object(core_mod, "log", lambda msg: None), \
                mock.patch.object(ct.time, "sleep", lambda *a, **kw: None):
            videos = ct.douyin_user_videos_headless("SEC", limit=1)
        self.assertEqual([v["aweme_id"] for v in videos], ["7715036932287237414"])

    def test_capture_failure_falls_back_to_dom(self):
        with mock.patch.object(stealth_mod, "normalize_mode", lambda mode: "auto"), \
                mock.patch.object(
                    stealth_mod,
                    "browser_class",
                    lambda: mock.Mock(side_effect=RuntimeError("no browser")),
                ), \
                mock.patch.object(
                    dy_mod,
                    "_douyin_user_videos_dom",
                    lambda *a, **kw: [{"aweme_id": "1", "title": "t"}],
                ), \
                mock.patch.object(core_mod, "log", lambda msg: None):
            videos = ct.douyin_user_videos_headless("SEC")
        self.assertEqual(videos, [{"aweme_id": "1", "title": "t"}])

    def test_capture_has_more_stops_and_merges_dom(self):
        class Page(self.FakePage):
            def __init__(self):
                super().__init__(
                    [
                        [
                            {
                                "text": json.dumps(
                                    {
                                        "has_more": 1,
                                        "aweme_list": [
                                            {"aweme_id": "7715036932287237414", "desc": "a"}
                                        ],
                                    }
                                )
                            }
                        ],
                        [
                            {
                                "text": json.dumps(
                                    {
                                        "has_more": 0,
                                        "aweme_list": [
                                            {"aweme_id": "7715036932287237415", "desc": "b"}
                                        ],
                                    }
                                )
                            }
                        ],
                    ]
                )

            def html(self):
                return '<a href="/video/7715036932287237416">c</a>'

        page = Page()
        with mock.patch.object(stealth_mod, "normalize_mode", lambda mode: "auto"), \
                mock.patch.object(stealth_mod, "browser_class", lambda: (lambda **kw: page)), \
                mock.patch.object(core_mod, "log", lambda msg: None), \
                mock.patch.object(ct.time, "sleep", lambda *a, **kw: None):
            videos = ct.douyin_user_videos_headless("SEC")
        self.assertEqual(
            [v["aweme_id"] for v in videos],
            ["7715036932287237414", "7715036932287237415", "7715036932287237416"],
        )
        self.assertEqual(page.scrolls, 1)

    def test_aweme_has_more_helper(self):
        self.assertIs(dy_mod._aweme_has_more({"has_more": 0}), False)
        self.assertIs(dy_mod._aweme_has_more({"data": {"has_more": 1}}), True)
        self.assertIsNone(dy_mod._aweme_has_more({"data": {}}))

    def test_browser_capture_retries_body_and_accepts_text_plain_json(self):
        page = object.__new__(browser_mod.Browser)
        page.responses = lambda pattern="", method="Network.responseReceived": [
            {"request_id": "r1", "url": "https://x/aweme/post", "status": 200, "mime": "text/plain", "type": "XHR"},
            {"request_id": "r2", "url": "https://x/page", "status": 200, "mime": "text/html", "type": "Document"},
            {"request_id": "r3", "url": "https://x/bad", "status": 200, "mime": "application/json", "type": "XHR"},
        ]
        attempts = {"r1": 0}

        def fake_body(request_id):
            if request_id == "r1":
                attempts["r1"] += 1
                if attempts["r1"] == 1:
                    raise browser_mod.BrowserError("not ready")
                return b'{"has_more": 0, "aweme_list": []}'
            if request_id == "r3":
                return b"not json"
            return b"<html></html>"

        page.body = fake_body
        seen = set()
        first = page.capture("/aweme/post", json_only=True, seen=seen)
        self.assertEqual(first, [])
        self.assertNotIn("r1", seen)
        self.assertIn("r2", seen)
        second = page.capture("/aweme/post", json_only=True, seen=seen)
        self.assertEqual(len(second), 1)
        self.assertEqual(second[0]["json"]["has_more"], 0)
        self.assertIn("r1", seen)
        self.assertEqual(attempts["r1"], 2)

        page.responses = lambda pattern="", method="Network.responseReceived": [
            {"request_id": "r3", "url": "https://x/bad", "status": 200, "mime": "application/json", "type": "XHR"},
            {"request_id": "r4", "url": "https://x/bad2", "status": 200, "mime": "application/json", "type": "XHR"},
        ]
        page.body = lambda request_id: b"not json"
        seen2 = set()
        self.assertEqual(page.capture("", json_only=True, seen=seen2), [])
        self.assertIn("r3", seen2)
        self.assertIn("r4", seen2)

    def test_scroll_js_selects_actual_scrollable_target(self):
        for script in (browser_mod._SCROLL_JS, dy_mod._DOUYIN_SCROLL_JS):
            self.assertIn("scrollable", script)
            self.assertIn("overflowY", script)
            self.assertIn("scrollHeight > el.clientHeight", script)
            self.assertNotIn("el || document.scrollingElement", script)

    def test_auto_supplements_partial_douyin_api_with_headless(self):
        url = "https://www.douyin.com/user/SEC123"
        captured = {}

        def fake_api(sec_uid, session, **kwargs):
            kwargs["_meta"]["complete"] = False
            kwargs["_meta"]["reason"] = "status_11110"
            return [{"aweme_id": "111111", "title": "a"}]

        def fake_headless(sec_uid, **kwargs):
            captured["headless_called"] = True
            return [
                {"aweme_id": "111111", "title": "a"},
                {"aweme_id": "222222", "title": "b"},
            ]

        args = cli_mod.build_parser().parse_args(
            ["auto", url, "--cookie", "c=1", "--dry-run"]
        )
        info = {
            "kind": "page",
            "final_url": url,
            "size": 0,
            "content_type": "text/html",
            "filename": "user.html",
        }
        logs = []
        with mock.patch.object(cli_mod, "analyze_url", return_value=info), \
                mock.patch.object(cli_mod, "douyin_user_videos", fake_api), \
                mock.patch.object(cli_mod, "douyin_user_videos_headless", fake_headless), \
                mock.patch.object(core_mod, "log", lambda msg: logs.append(msg)):
            cli_mod.cmd_auto(args)
        self.assertTrue(captured.get("headless_called"))
        self.assertTrue(any("共 2 个作品" in line for line in logs))

    def test_auto_douyin_ids_skips_listing_and_downloads_selected(self):
        url = "https://www.douyin.com/user/SEC123"
        args = cli_mod.build_parser().parse_args(
            ["auto", url, "--douyin-ids", "111,222,111"]
        )
        info = {
            "kind": "page",
            "final_url": url,
            "size": 0,
            "content_type": "text/html",
            "filename": "user.html",
        }
        captured = {}

        def fake_batch(videos, session, opts, **kwargs):
            captured["videos"] = list(videos)
            return len(videos), 0

        logs = []
        with mock.patch.object(cli_mod, "analyze_url", return_value=info), \
                mock.patch.object(
                    cli_mod,
                    "douyin_user_videos",
                    side_effect=AssertionError("should skip listing"),
                ), \
                mock.patch.object(
                    cli_mod,
                    "douyin_user_videos_headless",
                    side_effect=AssertionError("should skip listing"),
                ), \
                mock.patch.object(cli_mod, "douyin_download_batch", side_effect=fake_batch), \
                mock.patch.object(core_mod, "log", lambda msg: logs.append(msg)):
            cli_mod.cmd_auto(args)
        self.assertEqual(
            [item["aweme_id"] for item in captured["videos"]], ["111", "222"]
        )
        self.assertTrue(any("仅下载指定作品" in line for line in logs))
        self.assertTrue(any("成功 2/2" in line for line in logs))


class TestStealthBridge(unittest.TestCase):
    def test_normalize_mode_env_off(self):
        with mock.patch.dict(os.environ, {"CRAWLER_STEALTH": "off"}):
            self.assertEqual(stealth_mod.normalize_mode("auto"), "off")
        with mock.patch.dict(os.environ, {"CRAWLER_STEALTH": "0"}):
            self.assertEqual(stealth_mod.normalize_mode("curl_cffi"), "off")

    def test_normalize_mode_invalid(self):
        with mock.patch.dict(os.environ, {"CRAWLER_STEALTH": "auto"}):
            self.assertEqual(stealth_mod.normalize_mode("nonsense"), "auto")
            self.assertEqual(stealth_mod.normalize_mode("exe"), "exe")

    def test_normalize_mode_env_backend(self):
        with mock.patch.dict(os.environ, {"CRAWLER_STEALTH": "exe"}):
            self.assertEqual(stealth_mod.normalize_mode("auto"), "exe")

    def test_get_returns_none_when_off(self):
        with mock.patch.dict(os.environ, {"CRAWLER_STEALTH": "off"}):
            self.assertIsNone(stealth_mod.get("https://example.com/"))

    def test_get_falls_back_on_error(self):
        fake = mock.MagicMock()
        fake.fetch.side_effect = RuntimeError("boom")
        with mock.patch.object(stealth_mod, "_load_module", lambda: fake), \
                mock.patch.dict(os.environ, {"CRAWLER_STEALTH": "auto"}):
            self.assertIsNone(stealth_mod.get("https://example.com/"))
        fake.fetch.assert_called_once()

    def test_get_and_download_forward_proxy(self):
        fake = mock.MagicMock()
        fake.fetch.return_value = "resp"
        fake.download.return_value = "ok"
        with mock.patch.object(stealth_mod, "_load_module", lambda: fake), \
                mock.patch.dict(os.environ, {"CRAWLER_STEALTH": "auto"}):
            self.assertEqual(stealth_mod.get("https://example.com/", proxy="http://p"), "resp")
            self.assertEqual(
                stealth_mod.download("https://example.com/a", "a.bin", proxy="http://p"),
                "ok",
            )
        self.assertEqual(fake.fetch.call_args.kwargs["proxy"], "http://p")
        self.assertEqual(fake.download.call_args.kwargs["proxy"], "http://p")

    def test_download_falls_back_on_error(self):
        fake = mock.MagicMock()
        fake.download.side_effect = RuntimeError("boom")
        with mock.patch.object(stealth_mod, "_load_module", lambda: fake), \
                mock.patch.dict(os.environ, {"CRAWLER_STEALTH": "auto"}):
            self.assertIsNone(stealth_mod.download("https://example.com/a.jpg", "a.jpg"))

    def test_format_cookies(self):
        self.assertEqual(stealth_mod.format_cookies({"a": "1", "b": "2"}), "a=1; b=2")
        self.assertIsNone(stealth_mod.format_cookies(None))

    def test_stealth_script_optional(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with mock.patch.object(core_mod, "APP_DIR", root), \
                    mock.patch.object(core_mod, "BUNDLE_DIR", root):
                self.assertEqual(ct._stealth_script(), "")
                (root / "stealth").mkdir()
                (root / "stealth" / "stealth.js").write_text("// js", encoding="utf-8")
                self.assertEqual(ct._stealth_script(), "// js")

    def test_options_stealth_default(self):
        args = ct.build_parser().parse_args(["auto", "https://example.com/"])
        opts = core_mod.DownloadOptions.from_args(args)
        self.assertEqual(opts.stealth, "auto")


class TestBilibili(unittest.TestCase):
    def _view(self):
        return {
            "title": "单视频标题",
            "pages": [{"page": 1, "part": "正片"}],
        }

    def test_parse_url_variants(self):
        info = bili_mod.parse_url("https://www.bilibili.com/video/BV1nrCizAE1Z?p=2")
        self.assertEqual(info["kind"], "video")
        self.assertEqual(info["bvid"], "BV1nrCizAE1Z")
        self.assertEqual(info["page"], 2)
        self.assertEqual(bili_mod.parse_url("https://b23.tv/abcd")["kind"], "short")
        info = bili_mod.parse_url(
            "https://space.bilibili.com/123/channel/collectiondetail?sid=456"
        )
        self.assertEqual(info["kind"], "collection")
        self.assertEqual(info["mid"], "123")
        self.assertEqual(info["sid"], "456")
        self.assertIsNone(bili_mod.parse_url("https://example.com/video/BV1nrCizAE1Z"))
        self.assertTrue(bili_mod.is_bilibili("https://b23.tv/abcd"))
        self.assertFalse(bili_mod.is_bilibili("https://example.com/"))

    def test_collection_flag_optional_count(self):
        parser = ct.build_parser()
        base = ["auto", "https://www.bilibili.com/video/BV1EVC7zzEFw"]
        self.assertIsNone(parser.parse_args(base).collection)
        self.assertEqual(parser.parse_args(base + ["--collection"]).collection, 0)
        self.assertEqual(parser.parse_args(base + ["--collection", "5"]).collection, 5)
        self.assertEqual(
            parser.parse_args(base + ["--bilibili-picks", "1,2"]).bilibili_picks,
            "1,2",
        )

    def test_auto_bilibili_picks_downloads_selected_only(self):
        url = "https://www.bilibili.com/video/BV1EVC7zzEFw"
        args = ct.build_parser().parse_args(
            ["auto", url, "--collection", "--bilibili-picks", "BV1YBwpzkERw,BV1nrCizAE1Z"]
        )
        info = {
            "kind": "video",
            "final_url": url,
            "size": 0,
            "content_type": "text/html",
            "filename": "video.html",
        }
        collection = {
            "kind": "collection",
            "title": "搞笑合集",
            "videos": [
                {
                    "index": 1,
                    "bvid": "BV1YBwpzkERw",
                    "title": "第一集",
                    "url": "https://www.bilibili.com/video/BV1YBwpzkERw",
                },
                {
                    "index": 2,
                    "bvid": "BV1nrCizAE1Z",
                    "title": "第二集",
                    "url": "https://www.bilibili.com/video/BV1nrCizAE1Z",
                },
                {
                    "index": 3,
                    "bvid": "BV1EVC7zzEFw",
                    "title": "第三集",
                    "url": "https://www.bilibili.com/video/BV1EVC7zzEFw",
                },
            ],
        }
        captured = {}
        logs = []

        def fake_download(info, opts, **kwargs):
            captured["videos"] = list(info["videos"])
            return bili_mod.DownloadResult(ok=True, succeeded=2, failed=0)

        with mock.patch.object(cli_mod, "analyze_url", return_value=info), \
                mock.patch.object(bili_mod, "expand", return_value=collection), \
                mock.patch.object(cli_mod, "ensure_ytdlp"), \
                mock.patch.object(
                    bili_mod, "download_collection", side_effect=fake_download
                ), \
                mock.patch.object(core_mod, "log", lambda msg: logs.append(msg)):
            cli_mod.cmd_auto(args)
        self.assertEqual(
            [item["bvid"] for item in captured["videos"]],
            ["BV1YBwpzkERw", "BV1nrCizAE1Z"],
        )
        self.assertTrue(any("仅下载所选视频" in line for line in logs))
        self.assertTrue(any("成功 2, 失败 0" in line for line in logs))

    def test_view_collection(self):
        payload = {
            "title": "当前视频",
            "ugc_season": {
                "id": 1,
                "title": "搞笑合集",
                "sections": [
                    {
                        "episodes": [
                            {"bvid": "BV1YBwpzkERw", "title": "第一集"},
                            {"bvid": "BV1nrCizAE1Z", "title": "第二集"},
                        ]
                    }
                ],
            },
        }
        info = bili_mod._videos_from_view(payload, "BV1YBwpzkERw")
        self.assertEqual(info["kind"], "collection")
        self.assertEqual(info["title"], "搞笑合集")
        self.assertEqual([v["index"] for v in info["videos"]], [1, 2])
        self.assertEqual(
            info["videos"][0]["url"], "https://www.bilibili.com/video/BV1YBwpzkERw"
        )
        self.assertEqual(info["videos"][1]["title"], "第二集")

    def test_view_multi_parts(self):
        payload = {
            "title": "多 P 视频",
            "pages": [
                {"page": 1, "part": "中文"},
                {"page": 2, "part": "English"},
            ],
        }
        info = bili_mod._videos_from_view(payload, "BV1nrCizAE1Z")
        self.assertEqual(info["kind"], "multi")
        self.assertEqual([v["title"] for v in info["videos"]], ["中文", "English"])
        self.assertIn("?p=2", info["videos"][1]["url"])

    def test_view_single(self):
        info = bili_mod._videos_from_view(self._view(), "BV1nrCizAE1Z")
        self.assertEqual(info["kind"], "single")
        self.assertEqual(len(info["videos"]), 1)

    def test_videos_from_season(self):
        payload = {
            "meta": {"season_id": 456, "name": "合集·测试"},
            "page": {"total": 2},
            "archives": [
                {"bvid": "BV1YBwpzkERw", "title": "A"},
                {"bvid": "BV1nrCizAE1Z", "title": "B"},
            ],
        }
        info = bili_mod._videos_from_season(payload, "456")
        self.assertEqual(info["kind"], "collection")
        self.assertEqual(info["title"], "合集·测试")
        self.assertEqual(len(info["videos"]), 2)

    def test_expand_collection_page(self):
        payload = {
            "meta": {"season_id": 456, "name": "合集名"},
            "page": {"total": 3},
            "archives": [
                {"bvid": "BV1YBwpzkERw", "title": "A"},
                {"bvid": "BV1nrCizAE1Z", "title": "B"},
                {"bvid": "BV1EVC7zzEFw", "title": "C"},
            ],
        }
        with mock.patch.object(bili_mod, "_get_json", lambda *a, **kw: payload):
            info = bili_mod.expand(
                "https://space.bilibili.com/123/channel/collectiondetail?sid=456",
                object(),
                5,
                limit=2,
            )
        self.assertEqual(info["kind"], "collection")
        self.assertEqual(len(info["videos"]), 2)

    def test_expand_single_video(self):
        with mock.patch.object(bili_mod, "_get_json", lambda *a, **kw: self._view()):
            info = bili_mod.expand(
                "https://www.bilibili.com/video/BV1nrCizAE1Z", object(), 5
            )
        self.assertEqual(info["kind"], "single")
        self.assertEqual(info["videos"][0]["bvid"], "BV1nrCizAE1Z")

    def test_expand_single_inside_collection(self):
        payload = {
            "title": "当前视频",
            "ugc_season": {
                "title": "搞笑合集",
                "sections": [
                    {
                        "episodes": [
                            {"bvid": "BV1YBwpzkERw", "title": "第一集"},
                            {"bvid": "BV1nrCizAE1Z", "title": "第二集"},
                        ]
                    }
                ],
            },
        }
        with mock.patch.object(bili_mod, "_get_json", lambda *a, **kw: payload):
            info = bili_mod.expand(
                "https://www.bilibili.com/video/BV1nrCizAE1Z",
                object(),
                5,
                expand_season=False,
            )
        self.assertEqual(info["kind"], "single")
        self.assertEqual(len(info["videos"]), 1)
        self.assertEqual(info["videos"][0]["bvid"], "BV1nrCizAE1Z")
        self.assertEqual(info["videos"][0]["title"], "第二集")

    def test_expand_multi_parts_default_first(self):
        payload = {
            "title": "多 P 视频",
            "pages": [{"page": 1, "part": "中文"}, {"page": 2, "part": "English"}],
        }
        with mock.patch.object(bili_mod, "_get_json", lambda *a, **kw: payload):
            info = bili_mod.expand(
                "https://www.bilibili.com/video/BV1nrCizAE1Z",
                object(),
                5,
                expand_season=False,
            )
        self.assertEqual(info["kind"], "single")
        self.assertEqual(info["videos"][0]["title"], "中文")

    def test_expand_multi_parts_explicit_page(self):
        payload = {
            "title": "多 P 视频",
            "pages": [{"page": 1, "part": "中文"}, {"page": 2, "part": "English"}],
        }
        with mock.patch.object(bili_mod, "_get_json", lambda *a, **kw: payload):
            info = bili_mod.expand(
                "https://www.bilibili.com/video/BV1nrCizAE1Z?p=2",
                object(),
                5,
                expand_season=False,
            )
        self.assertEqual(info["kind"], "single")
        self.assertEqual(info["videos"][0]["title"], "English")

    def test_download_collection_layout_and_stats(self):
        info = {
            "kind": "collection",
            "title": "搞笑合集",
            "videos": [
                {"index": 1, "bvid": "BV1", "title": "第一集", "url": "https://x/1"},
                {"index": 2, "bvid": "BV2", "title": "第二集", "url": "https://x/2"},
            ],
        }
        opts = core_mod.DownloadOptions(out_dir=Path(tempfile.mkdtemp()))
        calls = []

        def fake_download(urls, item_opts, **kwargs):
            calls.append((urls, item_opts.out_dir, kwargs.get("name")))
            return core_mod.DownloadResult(ok=True, succeeded=1)

        with mock.patch.object(bili_mod, "video_download_urls", fake_download):
            result = bili_mod.download_collection(info, opts, workers=1)
        self.assertEqual(result.succeeded, 2)
        self.assertEqual(len(calls), 2)
        self.assertEqual(Path(calls[0][1]).name, "搞笑合集")
        self.assertEqual(calls[0][2], "01 - 第一集")
        self.assertEqual(calls[1][2], "02 - 第二集")

    def test_download_collection_counts_failures(self):
        info = {
            "kind": "collection",
            "title": "合集",
            "videos": [
                {"index": 1, "bvid": "BV1", "title": "A", "url": "https://x/1"},
                {"index": 2, "bvid": "BV2", "title": "B", "url": "https://x/2"},
            ],
        }
        opts = core_mod.DownloadOptions(out_dir=Path(tempfile.mkdtemp()))

        def fake_download(urls, item_opts, **kwargs):
            if urls[0].endswith("/2"):
                raise RuntimeError("boom")
            return core_mod.DownloadResult(ok=True, succeeded=1)

        with mock.patch.object(bili_mod, "video_download_urls", fake_download):
            result = bili_mod.download_collection(info, opts, workers=1)
        self.assertEqual(result.succeeded, 1)
        self.assertEqual(result.failed, 1)
        self.assertFalse(result.ok)

    def test_expand_collection_explicit_page_narrows(self):
        payload = {
            "title": "当前视频",
            "ugc_season": {
                "title": "合集",
                "sections": [
                    {
                        "episodes": [
                            {"bvid": "BV1YBwpzkERw", "title": "第一集"},
                            {"bvid": "BV1nrCizAE1Z", "title": "第二集"},
                        ]
                    }
                ],
            },
        }
        with mock.patch.object(bili_mod, "_get_json", lambda *a, **kw: payload):
            info = bili_mod.expand(
                "https://www.bilibili.com/video/BV1YBwpzkERw?p=2",
                object(),
                5,
            )
        self.assertEqual(info["kind"], "single")
        self.assertEqual(info["title"], "第二集")
        self.assertEqual(info["videos"][0]["bvid"], "BV1nrCizAE1Z")

    def test_get_json_accepts_string_code_zero(self):
        class _Resp:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                return {"code": "0", "data": {"ok": 1}}

        session = mock.Mock()
        session.get.return_value = _Resp()
        with mock.patch.object(stealth_mod, "normalize_mode", lambda mode: "off"):
            data = bili_mod._get_json("https://api.test/x", session, 5)
        self.assertEqual(data, {"ok": 1})

    def test_get_json_rejects_error_code(self):
        class _Resp:
            status_code = 200

            def raise_for_status(self):
                pass

            def json(self):
                return {"code": -404, "message": "not found"}

        session = mock.Mock()
        session.get.return_value = _Resp()
        with mock.patch.object(stealth_mod, "normalize_mode", lambda mode: "off"):
            with self.assertRaises(bili_mod.BilibiliError):
                bili_mod._get_json("https://api.test/x", session, 5)

    def test_get_json_stealth_forwards_proxy_and_cookie(self):
        captured = {}
        resp = mock.Mock(status=200, body=b"{}")
        resp.json.return_value = {"code": "0", "data": {"ok": 1}}

        def fake_get(url, **kwargs):
            captured.update(kwargs)
            return resp

        with mock.patch.object(stealth_mod, "normalize_mode", lambda mode: "auto"), \
                mock.patch.object(stealth_mod, "get", fake_get):
            data = bili_mod._get_json(
                "https://api.test/x",
                mock.Mock(),
                5,
                "auto",
                cookie="SESS=1",
                proxy="http://127.0.0.1:7890",
            )
        self.assertEqual(data, {"ok": 1})
        self.assertEqual(captured["proxy"], "http://127.0.0.1:7890")
        self.assertEqual(captured["cookie"], "SESS=1")
        self.assertEqual(captured["headers"]["Cookie"], "SESS=1")


class TestBilibiliFallback(unittest.TestCase):
    def test_download_stream_proxy_and_session_closed(self):
        class _Resp:
            status_code = 200

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def iter_content(self, size=8192):
                yield b"data"

        class _Session:
            closed = False

            def get(self, url, **kwargs):
                return _Resp()

            def close(self):
                self.closed = True

        sess = _Session()
        opts = core_mod.DownloadOptions(out_dir=Path(tempfile.mkdtemp()))
        dest = Path(tempfile.mkdtemp()) / "v.bin"
        seen = {}

        def fake_download(url, path, **kwargs):
            seen.update(kwargs)
            return None

        with mock.patch.object(stealth_mod, "download", fake_download), \
                mock.patch.object(core_mod, "make_session", lambda *a, **k: sess):
            ok = bili_mod._download_stream(["https://cdn/v"], dest, opts, {}, "")
        self.assertTrue(ok)
        self.assertTrue(sess.closed)
        self.assertEqual(seen["proxy"], opts.proxy)

    def test_stream_urls_dedup(self):
        stream = {"baseUrl": "https://a/1", "backupUrl": ["https://b/2", "https://a/1"]}
        self.assertEqual(bili_mod._stream_urls(stream), ["https://a/1", "https://b/2"])

    def test_pick_video_prefers_avc(self):
        dash = {
            "video": [
                {"id": 120, "codecs": "hev1.1.6", "bandwidth": 900, "baseUrl": "https://h"},
                {"id": 80, "codecs": "avc1.640028", "bandwidth": 500, "baseUrl": "https://a"},
            ]
        }
        picked = bili_mod._pick_video_stream(dash)
        self.assertEqual(picked["baseUrl"], "https://a")
        self.assertIsNone(bili_mod._pick_video_stream({}))

    def test_pick_audio_highest_bandwidth(self):
        dash = {
            "audio": [
                {"bandwidth": 100, "baseUrl": "https://1"},
                {"bandwidth": 300, "baseUrl": "https://3"},
            ]
        }
        self.assertEqual(bili_mod._pick_audio_stream(dash)["baseUrl"], "https://3")
        self.assertIsNone(bili_mod._pick_audio_stream({}))

    def test_download_one_falls_back_to_api(self):
        item = {"bvid": "BV1xx", "page": 1, "title": "t", "url": "https://www.bilibili.com/video/BV1xx"}
        with mock.patch.object(
            bili_mod, "video_download_urls", return_value=core_mod.DownloadResult(False, 0, 1)
        ), mock.patch.object(bili_mod, "_download_via_api", return_value=True) as api:
            result = bili_mod._download_one(item, mock.Mock())
        self.assertTrue(result.ok)
        self.assertEqual((result.succeeded, result.failed), (1, 0))
        api.assert_called_once()

    def test_download_one_keeps_ytdlp_result(self):
        item = {"bvid": "BV1xx", "page": 1, "title": "t", "url": "https://www.bilibili.com/video/BV1xx"}
        with mock.patch.object(
            bili_mod, "video_download_urls", return_value=core_mod.DownloadResult(True, 1, 0)
        ), mock.patch.object(bili_mod, "_download_via_api") as api:
            result = bili_mod._download_one(item, mock.Mock())
        self.assertTrue(result.ok)
        api.assert_not_called()

    def test_download_via_api_audio_failure_is_error(self):
        dash = {
            "video": [{"bandwidth": 100, "baseUrl": "https://v"}],
            "audio": [{"bandwidth": 100, "baseUrl": "https://a"}],
        }
        opts = core_mod.DownloadOptions(out_dir=Path(tempfile.mkdtemp()))

        def fake_stream(urls, dest, *a, **k):
            if "https://a" in urls:
                return False
            dest.write_bytes(b"v")
            return True

        with mock.patch.object(core_mod, "make_session", lambda *a, **k: mock.Mock()), \
                mock.patch.object(
                    bili_mod, "_get_json",
                    side_effect=[{"pages": [{"cid": 1, "page": 1}]}, {"dash": dash}],
                ), \
                mock.patch.object(bili_mod, "_download_stream", side_effect=fake_stream), \
                mock.patch.object(bili_mod, "_mux_av",
                                  side_effect=AssertionError("不应 mux 无声视频")), \
                mock.patch.object(core_mod, "log", lambda m: None):
            ok = bili_mod._download_via_api("BV1xx", 1, opts)
        self.assertFalse(ok)

    def test_download_via_api_missing_page_fails_and_closes_session(self):
        class _Session:
            closed = False

            def close(self):
                self.closed = True

        sess = _Session()
        opts = core_mod.DownloadOptions(out_dir=Path(tempfile.mkdtemp()))
        with mock.patch.object(core_mod, "make_session", lambda *a, **k: sess), \
                mock.patch.object(
                    bili_mod, "_get_json",
                    return_value={"title": "t", "pages": [{"cid": 1, "page": 1}]},
                ), \
                mock.patch.object(core_mod, "log", lambda m: None):
            ok = bili_mod._download_via_api("BV1xx", 2, opts)
        self.assertFalse(ok)
        self.assertTrue(sess.closed)

    def test_download_via_api_durl_fallback(self):
        class _Session:
            closed = False

            def close(self):
                self.closed = True

        sess = _Session()
        out = Path(tempfile.mkdtemp())
        opts = core_mod.DownloadOptions(out_dir=out)

        def fake_stream(urls, dest, *a, **k):
            dest.write_bytes(b"video")
            return True

        mux_calls = []

        def fake_mux(video_path, audio_path, output, opts):
            mux_calls.append((audio_path, output))
            return True

        with mock.patch.object(core_mod, "make_session", lambda *a, **k: sess), \
                mock.patch.object(
                    bili_mod, "_get_json",
                    side_effect=[
                        {"title": "t", "pages": [{"cid": 1, "page": 1}]},
                        {"durl": [{"url": "https://cdn/durl.flv"}]},
                    ],
                ), \
                mock.patch.object(bili_mod, "_download_stream", side_effect=fake_stream), \
                mock.patch.object(bili_mod, "_mux_av", side_effect=fake_mux), \
                mock.patch.object(core_mod, "log", lambda m: None):
            ok = bili_mod._download_via_api("BV1xx", 1, opts)
        self.assertTrue(ok)
        self.assertEqual(len(mux_calls), 1)
        self.assertIsNone(mux_calls[0][0])
        self.assertTrue(str(mux_calls[0][1]).endswith(".mp4"))
        self.assertTrue(sess.closed)

    def test_download_durl_multiple_segments_uses_concat(self):
        tmp = Path(tempfile.mkdtemp())
        out = tmp / "out.mp4"
        opts = core_mod.DownloadOptions(out_dir=tmp)
        seen = []

        def fake_stream(urls, dest, *a, **k):
            dest.write_bytes(urls[0].encode())
            return True

        def fake_mux_durl(segments, output, opts):
            seen.append((list(segments), output))
            output.write_bytes(b"joined")
            return True

        with mock.patch.object(bili_mod, "_download_stream", side_effect=fake_stream), \
                mock.patch.object(bili_mod, "_mux_durl", side_effect=fake_mux_durl):
            ok = bili_mod._download_durl(
                [{"url": "https://cdn/1"}, {"url": "https://cdn/2"}],
                tmp,
                out,
                opts,
                {},
                "",
            )
        self.assertTrue(ok)
        self.assertEqual(len(seen[0][0]), 2)
        self.assertEqual(seen[0][1], out)


# ============================ 统一请求头 ============================
class TestHeaders(unittest.TestCase):
    def test_desktop_headers(self):
        headers = headers_mod.desktop_headers(accept="*/*")
        self.assertEqual(headers["User-Agent"], headers_mod.DEFAULT_UA)
        self.assertEqual(headers["Accept"], "*/*")
        self.assertEqual(headers["Accept-Language"], headers_mod.ACCEPT_LANGUAGE)
        for key, value in headers_mod.CLIENT_HINTS.items():
            self.assertEqual(headers[key], value)

    def test_custom_ua_has_no_client_hints(self):
        headers = headers_mod.desktop_headers(extra={"X-Test": "1"})
        self.assertIn("sec-ch-ua", headers)
        # extra 覆盖默认值, 且合并顺序正确
        headers = headers_mod.request_headers("CustomUA", client_hints=True)
        self.assertEqual(headers, {"User-Agent": "CustomUA"})
        merged = headers_mod.merge_headers({"A": "1"}, None, {"A": "2", "B": "3"})
        self.assertEqual(merged, {"A": "2", "B": "3"})
        merged = headers_mod.merge_headers(
            {"User-Agent": "one", "Accept": "*/*"},
            {"user-agent": "two", "accept": "text/html"},
        )
        self.assertEqual(len(merged), 2)
        self.assertEqual({k.lower(): v for k, v in merged.items()}, {
            "user-agent": "two", "accept": "text/html",
        })

    def test_mobile_headers(self):
        headers = headers_mod.mobile_headers(referer="https://www.douyin.com/")
        self.assertEqual(headers["User-Agent"], headers_mod.MOBILE_UA)
        self.assertEqual(headers["Referer"], "https://www.douyin.com/")
        self.assertEqual(headers["Accept-Language"], headers_mod.ACCEPT_LANGUAGE)
        self.assertNotIn("sec-ch-ua", headers)

    def test_navigation_headers(self):
        headers = headers_mod.navigation_headers()
        self.assertEqual(headers["User-Agent"], headers_mod.DEFAULT_UA)
        self.assertEqual(headers["Accept"], headers_mod.ACCEPT_DOCUMENT)
        self.assertEqual(headers["Accept-Language"], headers_mod.ACCEPT_LANGUAGE)
        self.assertEqual(headers["Upgrade-Insecure-Requests"], "1")
        self.assertEqual(headers["Sec-Fetch-Site"], "none")
        self.assertEqual(headers["Sec-Fetch-Mode"], "navigate")
        self.assertEqual(headers["Sec-Fetch-User"], "?1")
        self.assertEqual(headers["Sec-Fetch-Dest"], "document")
        self.assertNotIn("Referer", headers)
        self.assertNotIn("Origin", headers)
        for key, value in headers_mod.CLIENT_HINTS.items():
            self.assertEqual(headers[key], value)

        linked = headers_mod.navigation_headers(
            referer="https://x.com/a", extra={"Accept": "custom"}
        )
        self.assertEqual(linked["Sec-Fetch-Site"], "same-origin")
        self.assertEqual(linked["Referer"], "https://x.com/a")
        self.assertEqual(linked["Accept"], "custom")

    def test_navigation_sec_fetch_source_rules(self):
        # 用户激活才带 Sec-Fetch-User: ?1; 地址栏直达/无激活不伪装成激活导航
        no_activation = headers_mod.navigation_headers(
            url="https://x.com/a", user_activation=False
        )
        self.assertNotIn("Sec-Fetch-User", no_activation)
        self.assertEqual(no_activation["Sec-Fetch-Mode"], "navigate")
        self.assertEqual(no_activation["Sec-Fetch-Site"], "none")
        self.assertNotIn("Origin", no_activation)

        # Site 随 target 与 referer 关系联动, 不写死
        same_origin = headers_mod.navigation_headers(
            url="https://x.com/a", referer="https://x.com/b"
        )
        self.assertEqual(same_origin["Sec-Fetch-Site"], "same-origin")
        same_site = headers_mod.navigation_headers(
            url="https://www.x.com/a", referer="https://x.com/b"
        )
        self.assertEqual(same_site["Sec-Fetch-Site"], "same-site")
        cross_site = headers_mod.navigation_headers(
            url="https://x.com/a", referer="https://other.com/b"
        )
        self.assertEqual(cross_site["Sec-Fetch-Site"], "cross-site")
        # http 普通域名不是 potentially trustworthy: 不发 Sec-Fetch-*/sec-ch-*
        untrusted = headers_mod.navigation_headers(
            url="http://example.com/a", referer="https://example.com/b"
        )
        self.assertFalse(
            [k for k in untrusted if k.lower().startswith(("sec-fetch-", "sec-ch-"))]
        )
        # localhost 可信
        local = headers_mod.navigation_headers(url="http://127.0.0.1:8000/a")
        self.assertEqual(local["Sec-Fetch-Mode"], "navigate")
        self.assertEqual(local["Sec-Fetch-Site"], "none")
        self.assertIn("sec-ch-ua", local)

    def test_fetch_and_image_headers(self):
        # 默认 CORS: GET 也带 Origin (SetCrossOriginAccessControl 显式 SetHTTPOrigin)
        fetch = headers_mod.fetch_headers(referer="https://x.com/a")
        self.assertEqual(fetch["Accept"], "*/*")
        self.assertEqual(fetch["Sec-Fetch-Site"], "same-origin")
        self.assertEqual(fetch["Sec-Fetch-Mode"], "cors")
        self.assertEqual(fetch["Sec-Fetch-Dest"], "empty")
        self.assertEqual(fetch["Origin"], "https://x.com")
        self.assertNotIn("Sec-Fetch-User", fetch)

        get_cors = headers_mod.fetch_headers(
            url="https://x.com/api", method="GET", origin="https://x.com"
        )
        self.assertEqual(get_cors["Origin"], "https://x.com")
        head_cors = headers_mod.fetch_headers(
            url="https://x.com/api", method="HEAD", referer="https://x.com/page"
        )
        self.assertEqual(head_cors["Origin"], "https://x.com")
        null_origin = headers_mod.fetch_headers(
            url="https://x.com/api", method="GET", origin="null"
        )
        self.assertEqual(null_origin["Origin"], "null")

        # 非 CORS GET/HEAD 遵循 NeedsHTTPOrigin 不发 Origin; POST 仍带 Origin
        for mode in ("no-cors", "same-origin"):
            get_no_cors = headers_mod.fetch_headers(
                url="https://x.com/api",
                method="GET",
                origin="https://x.com",
                mode=mode,
            )
            self.assertNotIn("Origin", get_no_cors)
            self.assertEqual(get_no_cors["Sec-Fetch-Mode"], mode)
            head_no_cors = headers_mod.fetch_headers(
                url="https://x.com/api",
                method="HEAD",
                origin="https://x.com",
                mode=mode,
            )
            self.assertNotIn("Origin", head_no_cors)
            post_no_cors = headers_mod.fetch_headers(
                url="https://x.com/api",
                method="POST",
                origin="https://x.com",
                mode=mode,
            )
            self.assertEqual(post_no_cors["Origin"], "https://x.com")
        with self.assertRaises(ValueError):
            headers_mod.fetch_headers(url="https://x.com/api", mode="bogus")

        # POST 带 Origin (CORS 默认)
        post = headers_mod.fetch_headers(
            url="https://x.com/api", method="POST", origin="https://x.com"
        )
        self.assertEqual(post["Origin"], "https://x.com")
        post_derived = headers_mod.fetch_headers(
            url="https://x.com/api", method="POST", referer="https://x.com/page"
        )
        self.assertEqual(post_derived["Origin"], "https://x.com")

        # 子资源/fetch 的 Site 联动与不可信目标
        cross = headers_mod.fetch_headers(
            url="https://api.other.com/data", referer="https://www.x.com/page"
        )
        self.assertEqual(cross["Sec-Fetch-Site"], "cross-site")
        sibling = headers_mod.fetch_headers(
            url="https://api.x.com/data", referer="https://www.x.com/page"
        )
        self.assertEqual(sibling["Sec-Fetch-Site"], "same-site")
        plain = headers_mod.fetch_headers(url="http://example.com/data")
        self.assertFalse(
            [k for k in plain if k.lower().startswith(("sec-fetch-", "sec-ch-"))]
        )

        image = headers_mod.image_headers(referer="https://x.com/a")
        self.assertEqual(image["Accept"], headers_mod.ACCEPT_IMAGE)
        self.assertEqual(image["Sec-Fetch-Mode"], "no-cors")
        self.assertEqual(image["Sec-Fetch-Dest"], "image")
        media = headers_mod.media_headers(referer="https://x.com/a", dest="audio")
        self.assertEqual(media["Sec-Fetch-Dest"], "audio")
        self.assertEqual(media["Accept"], "*/*")
        untrusted_image = headers_mod.image_headers(
            url="http://example.com/a.png", referer="https://example.com/p"
        )
        self.assertNotIn("Sec-Fetch-Site", untrusted_image)

    def test_subresource_headers_client_hints_and_extra_sanitized(self):
        for builder in (
            lambda **kw: headers_mod.fetch_headers(url="https://x.com/api", **kw),
            lambda **kw: headers_mod.image_headers(url="https://x.com/a.png", **kw),
            lambda **kw: headers_mod.media_headers(url="https://x.com/v.mp4", **kw),
        ):
            with_hints = builder()
            for key, value in headers_mod.CLIENT_HINTS.items():
                self.assertEqual(with_hints[key], value)
            without_hints = builder(client_hints=False)
            self.assertNotIn("sec-ch-ua", without_hints)

        injected = {
            "Sec-Fetch-Site": "same-origin",
            "Sec-Fetch-Mode": "cors",
            "Sec-Fetch-User": "?1",
            "sec-ch-ua": '"Chromium";v="1"',
            "X-Test": "1",
        }
        for untrusted in (
            headers_mod.navigation_headers(url="http://example.com/a", extra=injected),
            headers_mod.fetch_headers(url="http://example.com/api", extra=injected),
            headers_mod.image_headers(url="http://example.com/a.png", extra=injected),
            headers_mod.media_headers(url="http://example.com/v.mp4", extra=injected),
        ):
            self.assertFalse([
                k for k in untrusted
                if k.lower().startswith(("sec-fetch-", "sec-ch-"))
            ])
            self.assertEqual(untrusted["X-Test"], "1")
        self.assertFalse([
            k for k in headers_mod.desktop_headers(url="http://example.com/a")
            if k.lower().startswith(("sec-fetch-", "sec-ch-"))
        ])

    def test_navigation_upgrade_header_only_http_schemes(self):
        for url in ("http://example.com/a", "https://example.com/a"):
            self.assertEqual(
                headers_mod.navigation_headers(url=url)["Upgrade-Insecure-Requests"], "1"
            )
        for url in ("file:///tmp/a.html", "about:blank", "data:text/html,x"):
            self.assertNotIn(
                "Upgrade-Insecure-Requests", headers_mod.navigation_headers(url=url)
            )

    def test_missing_psl_degrades_without_raising(self):
        headers_mod._load_psl.cache_clear()
        try:
            with mock.patch.object(headers_mod, "_find_psl_data", return_value=None):
                headers_mod._load_psl.cache_clear()
                self.assertTrue(headers_mod.same_site(
                    "https://a.example.com/x", "https://b.example.com/y"
                ))
        finally:
            headers_mod._load_psl.cache_clear()

    def test_same_site_uses_psl_and_schemeful_site(self):
        self.assertTrue(
            headers_mod.same_site(
                "https://www.example.com/a", "https://api.example.com/b"
            )
        )
        self.assertTrue(
            headers_mod.same_site(
                "https://www.example.co.uk/a", "https://api.example.co.uk/b"
            )
        )
        # 例外规则 !city.kawasaki.jp / !www.ck: 注册域为 city.kawasaki.jp / www.ck
        self.assertTrue(
            headers_mod.same_site(
                "https://a.city.kawasaki.jp/x", "https://b.city.kawasaki.jp/y"
            )
        )
        self.assertTrue(
            headers_mod.same_site("https://www.ck/a", "https://sub.www.ck/b")
        )
        # 端口不参与 SchemefulSite 比较
        self.assertTrue(
            headers_mod.same_site("https://x.com:8443/a", "https://x.com:9443/b")
        )
        self.assertTrue(
            headers_mod.same_site("https://1.2.3.4:8000/a", "https://1.2.3.4/b")
        )
        # private 段 (github.io / appspot.com) 与 wildcard 规则 (*.ck / *.kawasaki.jp)
        self.assertFalse(
            headers_mod.same_site("https://a.github.io/x", "https://b.github.io/y")
        )
        self.assertFalse(
            headers_mod.same_site(
                "https://foo.appspot.com/x", "https://bar.appspot.com/y"
            )
        )
        self.assertFalse(
            headers_mod.same_site("https://a.ck/x", "https://b.ck/y")
        )
        self.assertFalse(
            headers_mod.same_site(
                "https://a.kawasaki.jp/x", "https://b.kawasaki.jp/y"
            )
        )
        # schemeful: http 与 https 不同站
        self.assertFalse(
            headers_mod.same_site("http://x.com/a", "https://x.com/b")
        )
        self.assertFalse(
            headers_mod.same_site("https://1.2.3.4/a", "https://5.6.7.8/b")
        )
        for bad in ("", "not-a-url", "null"):
            self.assertFalse(headers_mod.same_site(bad, "https://x.com/a"))
        self.assertEqual(headers_mod._registrable_domain("a.github.io"), "a.github.io")
        self.assertEqual(headers_mod._registrable_domain("github.io"), "")
        self.assertEqual(headers_mod._registrable_domain("www.example.co.uk"), "example.co.uk")
        self.assertEqual(headers_mod._registrable_domain("www.ck"), "www.ck")
        self.assertEqual(headers_mod._registrable_domain("a.ck"), "")
        self.assertEqual(headers_mod._registrable_domain("a.kawasaki.jp"), "")
        self.assertEqual(headers_mod._registrable_domain("1.2.3.4"), "")

    def test_psl_data_bundled_for_packaging(self):
        path = headers_mod._find_psl_data()
        self.assertIsNotNone(path)
        self.assertEqual(path.name, "effective_tld_names.dat")
        text = path.read_text(encoding="utf-8")
        self.assertIn("BEGIN PRIVATE DOMAINS", text)
        self.assertIn("\ngithub.io\n", text)
        repo = Path(__file__).resolve().parent
        spec = (repo / "CrawlerTool.spec").read_text(encoding="utf-8")
        self.assertIn("effective_tld_names.dat", spec)
        self.assertIn('datas.append((str(psl_data), "crawler"))', spec)
        self.assertIn(
            "!crawler/effective_tld_names.dat",
            (repo / ".gitignore").read_text(encoding="utf-8"),
        )
        # 模拟 PyInstaller 单文件解包目录 (_MEIPASS): 数据在 crawler/ 子目录
        with tempfile.TemporaryDirectory() as tmp:
            bundled = Path(tmp) / "crawler" / "effective_tld_names.dat"
            bundled.parent.mkdir(parents=True)
            bundled.write_bytes(path.read_bytes())
            fake_file = Path(tmp) / "elsewhere" / "headers.py"
            try:
                with mock.patch.object(
                    headers_mod, "__file__", str(fake_file)
                ), mock.patch.object(
                    headers_mod.sys, "_MEIPASS", tmp, create=True
                ):
                    headers_mod._load_psl.cache_clear()
                    found = headers_mod._find_psl_data()
                    self.assertIsNotNone(found)
                    self.assertTrue(found.samefile(bundled))
                    self.assertFalse(
                        headers_mod.same_site(
                            "https://a.github.io", "https://b.github.io"
                        )
                    )
                    self.assertEqual(
                        headers_mod._registrable_domain("a.appspot.com"),
                        "a.appspot.com",
                    )
            finally:
                headers_mod._load_psl.cache_clear()

    def test_referrer_policy_parse_and_trimming(self):
        self.assertEqual(
            headers_mod.referrer_policy_from_header(
                " NO-REFERRER , strict-origin, bogus "
            ),
            "strict-origin",
        )
        self.assertEqual(
            headers_mod.referrer_policy_from_header("unsafe-url, unknown"),
            "unsafe-url",
        )
        self.assertIsNone(headers_mod.referrer_policy_from_header("unknown"))
        self.assertIsNone(headers_mod.referrer_policy_from_header(None))
        self.assertIsNone(headers_mod.referrer_policy_from_header(" , "))
        # GURL::GetAsReferrer 案例
        self.assertEqual(
            headers_mod.compute_referrer("http://www.google.com"),
            "http://www.google.com/",
        )
        self.assertEqual(
            headers_mod.compute_referrer(
                "http://user:pass@www.google.com:21/blah#baz"
            ),
            "http://www.google.com:21/blah",
        )
        self.assertEqual(
            headers_mod.compute_referrer("http://www.google.com/temp/foo?q#b"),
            "http://www.google.com/temp/foo?q",
        )
        self.assertEqual(
            headers_mod.compute_referrer("https://x.com:443/a#frag"),
            "https://x.com/a",
        )
        for bad in ("", "not a url", "file:///tmp/a", "javascript:alert(1)"):
            self.assertEqual(headers_mod.compute_referrer(bad), "", bad)

        src = "https://a.com/path?x=1#frag"
        cross = "https://b.com/page"
        same = "https://a.com/other"
        downgrade = "http://a.com/other"
        self.assertEqual(
            headers_mod.compute_referrer(src, cross, policy="no-referrer"), ""
        )
        self.assertEqual(
            headers_mod.compute_referrer(
                src, cross, policy="no-referrer-when-downgrade"
            ),
            "https://a.com/path?x=1",
        )
        self.assertEqual(
            headers_mod.compute_referrer(src, cross, policy="origin"),
            "https://a.com/",
        )
        self.assertEqual(
            headers_mod.compute_referrer(
                src, cross, policy="origin-when-cross-origin"
            ),
            "https://a.com/",
        )
        self.assertEqual(
            headers_mod.compute_referrer(src, cross, policy="same-origin"), ""
        )
        self.assertEqual(
            headers_mod.compute_referrer(src, cross, policy="strict-origin"),
            "https://a.com/",
        )
        self.assertEqual(
            headers_mod.compute_referrer(
                src, cross, policy="strict-origin-when-cross-origin"
            ),
            "https://a.com/",
        )
        self.assertEqual(
            headers_mod.compute_referrer(src, cross, policy="unsafe-url"),
            "https://a.com/path?x=1",
        )
        self.assertEqual(
            headers_mod.compute_referrer(
                src, same, policy="no-referrer-when-downgrade"
            ),
            "https://a.com/path?x=1",
        )
        self.assertEqual(
            headers_mod.compute_referrer(
                src, same, policy="origin-when-cross-origin"
            ),
            "https://a.com/path?x=1",
        )
        self.assertEqual(
            headers_mod.compute_referrer(src, same, policy="same-origin"),
            "https://a.com/path?x=1",
        )
        self.assertEqual(
            headers_mod.compute_referrer(src, same, policy="strict-origin"),
            "https://a.com/",
        )
        self.assertEqual(
            headers_mod.compute_referrer(
                src, same, policy="strict-origin-when-cross-origin"
            ),
            "https://a.com/path?x=1",
        )
        self.assertEqual(
            headers_mod.compute_referrer(
                src, downgrade, policy="no-referrer-when-downgrade"
            ),
            "",
        )
        self.assertEqual(
            headers_mod.compute_referrer(
                src, downgrade, policy="origin-when-cross-origin"
            ),
            "https://a.com/",
        )
        self.assertEqual(
            headers_mod.compute_referrer(src, downgrade, policy="strict-origin"),
            "",
        )
        self.assertEqual(
            headers_mod.compute_referrer(
                src, downgrade, policy="strict-origin-when-cross-origin"
            ),
            "",
        )
        self.assertEqual(
            headers_mod.compute_referrer(src, downgrade, policy="unsafe-url"),
            "https://a.com/path?x=1",
        )
        self.assertEqual(
            headers_mod.compute_referrer(src, downgrade, policy="same-origin"), ""
        )
        # 默认策略 = strict-origin-when-cross-origin
        self.assertEqual(
            headers_mod.compute_referrer(src, cross), "https://a.com/"
        )
        # 4096 字节边界 (strict > 4096) 以及 UTF-8 字节长度
        base = "https://x.com/"
        exact_limit = base + "a" * (4096 - len(base))
        over_limit = exact_limit + "a"
        self.assertEqual(len(exact_limit), 4096)
        self.assertEqual(
            headers_mod.compute_referrer(
                exact_limit, "https://x.com/other", policy="unsafe-url"
            ),
            exact_limit,
        )
        self.assertEqual(
            headers_mod.compute_referrer(
                over_limit, "https://x.com/other", policy="unsafe-url"
            ),
            "https://x.com/",
        )
        unicode_over = base + "中" * 1400
        self.assertEqual(
            headers_mod.compute_referrer(
                unicode_over, "https://x.com/other", policy="unsafe-url"
            ),
            "https://x.com/",
        )

    def test_referrer_policy_applied_to_header_builders(self):
        cross = headers_mod.navigation_headers(
            url="https://b.com/page", referer="https://a.com/path?q=1#frag"
        )
        self.assertEqual(cross["Referer"], "https://a.com/")
        self.assertEqual(cross["Sec-Fetch-Site"], "cross-site")
        full = headers_mod.navigation_headers(
            url="https://b.com/page",
            referer="https://a.com/path?q=1#frag",
            referrer_policy="unsafe-url",
        )
        self.assertEqual(full["Referer"], "https://a.com/path?q=1")
        none = headers_mod.navigation_headers(
            url="https://b.com/page",
            referer="https://a.com/path",
            referrer_policy="no-referrer",
        )
        self.assertNotIn("Referer", none)
        same = headers_mod.navigation_headers(
            url="https://a.com/next", referer="https://a.com/path?q=1#frag"
        )
        self.assertEqual(same["Referer"], "https://a.com/path?q=1")
        fetch = headers_mod.fetch_headers(
            url="https://b.com/api",
            method="GET",
            referer="https://a.com/page",
            origin="https://a.com",
        )
        self.assertEqual(fetch["Origin"], "https://a.com")
        self.assertEqual(fetch["Referer"], "https://a.com/")
        image = headers_mod.image_headers(
            url="https://b.com/a.png", referer="https://a.com/page"
        )
        self.assertEqual(image["Referer"], "https://a.com/")
        media = headers_mod.media_headers(
            url="https://b.com/v.mp4", referer="https://a.com/page"
        )
        self.assertEqual(media["Referer"], "https://a.com/")
        desktop = headers_mod.desktop_headers(
            url="https://b.com/page", referer="https://a.com/page"
        )
        self.assertEqual(desktop["Referer"], "https://a.com/")
        mobile = headers_mod.mobile_headers(
            url="https://b.com/page", referer="https://a.com/page"
        )
        self.assertEqual(mobile["Referer"], "https://a.com/")
        # 降级到可信 http localhost: 默认 strict-origin-when-cross-origin 移除 Referer
        downgraded = headers_mod.navigation_headers(
            url="http://localhost:8000/page", referer="https://a.com/page"
        )
        self.assertNotIn("Referer", downgraded)
        self.assertIn("Sec-Fetch-Mode", downgraded)
        kept = headers_mod.navigation_headers(
            url="http://localhost:8000/page",
            referer="https://a.com/page",
            referrer_policy="unsafe-url",
        )
        self.assertEqual(kept["Referer"], "https://a.com/page")

    def test_redirect_method_and_header_recomputation(self):
        self.assertEqual(headers_mod.compute_method_for_redirect("POST", 302), "GET")
        self.assertEqual(headers_mod.compute_method_for_redirect("POST", 303), "GET")
        self.assertEqual(headers_mod.compute_method_for_redirect("HEAD", 303), "HEAD")
        self.assertEqual(headers_mod.compute_method_for_redirect("PUT", 303), "GET")
        self.assertEqual(headers_mod.compute_method_for_redirect("POST", 301), "GET")
        self.assertEqual(headers_mod.compute_method_for_redirect("POST", 307), "POST")
        self.assertEqual(headers_mod.compute_method_for_redirect("POST", 308), "POST")
        self.assertEqual(headers_mod.compute_method_for_redirect("PUT", 302), "PUT")
        self.assertEqual(headers_mod.compute_method_for_redirect("GET", 302), "GET")

        post_headers = headers_mod.fetch_headers(
            url="https://a.com/api",
            method="POST",
            referer="https://a.com/page?x=1",
            origin="https://a.com",
            extra={"Content-Type": "text/plain", "Content-Length": "3"},
        )
        self.assertEqual(post_headers["Referer"], "https://a.com/page?x=1")
        keep = headers_mod.recompute_redirect_headers(
            post_headers,
            original_url="https://a.com/api",
            new_url="https://b.com/next",
            status_code=307,
            method="POST",
        )
        self.assertEqual(keep["Origin"], "null")
        self.assertEqual(keep["Content-Type"], "text/plain")
        self.assertEqual(keep["Content-Length"], "3")
        self.assertEqual(keep["Referer"], "https://a.com/")
        self.assertEqual(keep["Sec-Fetch-Site"], "cross-site")
        self.assertEqual(keep["Sec-Fetch-Mode"], "cors")
        self.assertEqual(keep["Sec-Fetch-Dest"], "empty")
        self.assertEqual(post_headers["Origin"], "https://a.com")

        converted = headers_mod.recompute_redirect_headers(
            post_headers,
            original_url="https://a.com/api",
            new_url="https://b.com/next",
            status_code=302,
            method="POST",
        )
        self.assertNotIn("Origin", converted)
        for name in ("Content-Type", "Content-Length"):
            self.assertNotIn(name, converted)
        self.assertEqual(converted["Referer"], "https://a.com/")
        self.assertEqual(converted["Sec-Fetch-Site"], "cross-site")

        same_origin = headers_mod.recompute_redirect_headers(
            post_headers,
            original_url="https://a.com/api",
            new_url="https://a.com/v2",
            status_code=307,
            method="POST",
        )
        self.assertEqual(same_origin["Origin"], "https://a.com")
        self.assertEqual(same_origin["Referer"], "https://a.com/page?x=1")
        self.assertEqual(same_origin["Sec-Fetch-Site"], "same-origin")

        nav = headers_mod.navigation_headers(
            url="https://a.com/start", referer="https://a.com/prev", user_activation=True
        )
        untrusted = headers_mod.recompute_redirect_headers(
            nav,
            original_url="https://a.com/start",
            new_url="http://a.com/next",
            status_code=302,
            method="GET",
        )
        self.assertFalse(
            [k for k in untrusted if k.lower().startswith(("sec-ch-", "sec-fetch-"))]
        )
        self.assertNotIn("Referer", untrusted)
        self.assertEqual(untrusted["Upgrade-Insecure-Requests"], "1")

        nav_same = headers_mod.navigation_headers(
            url="https://a.com/start", referer="https://a.com/prev", user_activation=True
        )
        nav_redirect = headers_mod.recompute_redirect_headers(
            nav_same,
            original_url="https://a.com/start",
            new_url="https://a.com/next",
            status_code=302,
            method="GET",
        )
        self.assertEqual(nav_redirect["Sec-Fetch-Mode"], "navigate")
        self.assertEqual(nav_redirect["Sec-Fetch-Dest"], "document")
        self.assertEqual(nav_redirect["Sec-Fetch-User"], "?1")
        self.assertEqual(nav_redirect["Sec-Fetch-Site"], "same-origin")
        self.assertEqual(nav_redirect["Referer"], "https://a.com/prev")

        chain_base = headers_mod.fetch_headers(
            url="https://init.com/start", origin="https://init.com"
        )
        chained = headers_mod.recompute_redirect_headers(
            chain_base,
            original_url="https://init.com/start",
            new_url="https://init.com/final",
            status_code=302,
            method="GET",
            url_chain=["https://init.com/start", "https://res.com/hop"],
        )
        self.assertEqual(chained["Sec-Fetch-Site"], "cross-site")
        no_chain = headers_mod.recompute_redirect_headers(
            chain_base,
            original_url="https://init.com/start",
            new_url="https://init.com/final",
            status_code=302,
            method="GET",
        )
        self.assertEqual(no_chain["Sec-Fetch-Site"], "same-origin")

        override = headers_mod.recompute_redirect_headers(
            post_headers,
            original_url="https://a.com/api",
            new_url="https://b.com/next",
            status_code=307,
            method="POST",
            response_headers={"referrer-policy": "no-referrer, unsafe-url"},
        )
        self.assertEqual(override["Referer"], "https://a.com/page?x=1")
        dropped = headers_mod.recompute_redirect_headers(
            post_headers,
            original_url="https://a.com/api",
            new_url="https://b.com/next",
            status_code=307,
            method="POST",
            response_headers={"Referrer-Policy": "no-referrer"},
        )
        self.assertNotIn("Referer", dropped)
        unknown = headers_mod.recompute_redirect_headers(
            post_headers,
            original_url="https://a.com/api",
            new_url="https://b.com/next",
            status_code=307,
            method="POST",
            response_headers={"referrer-policy": "not-a-policy"},
        )
        self.assertEqual(unknown["Referer"], "https://a.com/")
        explicit = headers_mod.recompute_redirect_headers(
            post_headers,
            original_url="https://a.com/api",
            new_url="https://b.com/next",
            status_code=307,
            method="POST",
            referrer_policy="origin-when-cross-origin",
        )
        self.assertEqual(explicit["Referer"], "https://a.com/")

    def test_accept_language_source_rules(self):
        # ExpandLanguageList: 去重后按主语言补项 (源码注释里的重复 en 是旧注释,
        # AcceptLanguageBuilder::AddLanguageCode 实际会忽略已出现的项)
        self.assertEqual(headers_mod.expand_language_list("en-US,fr,en"), "en-US,en,fr")
        self.assertEqual(headers_mod.expand_language_list("zh-CN,zh,en"), "zh-CN,zh,en")
        self.assertEqual(
            headers_mod.accept_language_header("zh-CN,zh,en"),
            "zh-CN,zh;q=0.9,en;q=0.8",
        )
        self.assertEqual(
            headers_mod.ACCEPT_LANGUAGE, "zh-CN,zh;q=0.9,en;q=0.8"
        )
        # 不允许重复 q (例如 CDP 把 q 值语言列表再次注入导致 ;q=0.9;q=0.9)
        self.assertNotIn(";q=", headers_mod.ACCEPT_LANGUAGE.split(";q=0.9")[0].split(",")[0])
        qs = [part.split(";q=")[1] for part in headers_mod.ACCEPT_LANGUAGE.split(",")[1:]]
        self.assertEqual(qs, ["0.9", "0.8"])
        self.assertEqual(len(qs), len(set(qs)))
        self.assertEqual(headers_mod.accept_language_header(""), "")
        # 更多语言 q 值递减且不为 0
        self.assertEqual(
            headers_mod.accept_language_header("a,b,c,d,e,f,g,h,i,j,k,l"),
            "a,b;q=0.9,c;q=0.8,d;q=0.7,e;q=0.6,f;q=0.5,g;q=0.4,"
            "h;q=0.3,i;q=0.2,j;q=0.1,k;q=0.1,l;q=0.1",
        )

    def test_untrusted_and_trustworthy_urls(self):
        for url in (
            "https://x.com/a",
            "wss://x.com/socket",
            "http://localhost:8000/a",
            "http://localhost./a",
            "http://foo.localhost/a",
            "http://127.0.0.1/a",
            "http://[::1]/a",
            "ftp://localhost/a",
            "file:///tmp/a.html",
            "about:blank",
            "about:foo",
            "data:text/plain,hi",
            "blob:https://x.com/uuid",
            "filesystem:https://x.com/temporary/a",
        ):
            self.assertTrue(headers_mod.is_potentially_trustworthy(url), url)
        for url in (
            "http://example.com/a",
            "http://192.168.1.2/a",
            "ftp://x.com/a",
            "ws://x.com/socket",
            "blob:http://example.com/uuid",
            "blob:null/uuid",
            "javascript:alert(1)",
        ):
            self.assertFalse(headers_mod.is_potentially_trustworthy(url), url)
        self.assertTrue(headers_mod.is_potentially_trustworthy(None))

    def test_accept_encoding_matches_capability(self):
        # requests/urllib3 只能解 gzip/deflate: 默认能力不得声明 br/zstd
        self.assertEqual(
            headers_mod.accept_encoding_header("https://x.com"), "gzip, deflate"
        )
        # https/localhost 且底层有对应解码能力时才声明 br/zstd
        self.assertEqual(
            headers_mod.accept_encoding_header(
                "https://x.com", brotli=True, zstd=True
            ),
            "gzip, deflate, br, zstd",
        )
        self.assertEqual(
            headers_mod.accept_encoding_header(
                "http://example.com", brotli=True, zstd=True
            ),
            "gzip, deflate",
        )
        self.assertEqual(
            headers_mod.accept_encoding_header(
                "http://127.0.0.1:8000", brotli=True, zstd=True
            ),
            "gzip, deflate, br, zstd",
        )
        self.assertEqual(
            headers_mod.accept_encoding_header(
                "https://x.com", brotli=True, zstd=True, range_request=True
            ),
            "identity",
        )
        self.assertEqual(
            headers_mod.accept_encoding_header(
                "https://x.com", brotli=True, zstd=True, explicit="gzip"
            ),
            "gzip",
        )
        # requests 会话最终线上头只声明实际可解码的 gzip/deflate
        session = core_mod.make_session(browser_headers=False)
        req = core_mod.requests.Request("GET", "https://x.com/file")
        prepared = session.prepare_request(req)
        self.assertEqual(prepared.headers.get("Accept-Encoding"), "gzip, deflate")

    def test_download_identity_does_not_fake_browser_headers(self):
        session = core_mod.make_session(browser_headers=False)
        self.assertNotIn("Accept-Language", session.headers)
        self.assertNotIn("sec-ch-ua", session.headers)
        self.assertFalse(
            [k for k in session.headers if k.lower().startswith("sec-fetch-")]
        )
        # 显式 headers 仍会被尊重
        custom = core_mod.make_session(
            {"Accept-Encoding": "identity", "X-Need": "1"}, browser_headers=False
        )
        self.assertEqual(custom.headers["Accept-Encoding"], "identity")
        self.assertEqual(custom.headers["X-Need"], "1")
        self.assertNotIn("Accept-Language", custom.headers)
        self.assertNotIn("sec-ch-ua", custom.headers)
        # 下载器实际发出的请求: identity + 用户头, 无浏览器伪装头
        opts = core_mod.DownloadOptions(
            out_dir=Path(tempfile.mkdtemp()), headers={"Referer": "https://x/"}
        )
        dl_session = opts.session(browser_headers=False)
        req = core_mod.requests.Request(
            "GET", "https://x/file.bin", headers={"Accept-Encoding": "identity"}
        )
        prepared = dl_session.prepare_request(req)
        self.assertEqual(prepared.headers["Accept-Encoding"], "identity")
        self.assertEqual(prepared.headers["Referer"], "https://x/")
        self.assertNotIn("Accept-Language", prepared.headers)
        self.assertNotIn("sec-ch-ua", prepared.headers)
        self.assertFalse(
            [k for k in prepared.headers if k.lower().startswith("sec-fetch-")]
        )

    def test_browser_language_list(self):
        from stealth.browser import _language_list

        self.assertEqual(_language_list("zh-CN,zh;q=0.9,en;q=0.8"), "zh-CN,zh,en")
        self.assertEqual(_language_list("zh-CN"), "zh-CN")
        self.assertEqual(_language_list(""), "")

    def test_session_headers(self):
        desktop = headers_mod.session_headers()
        self.assertEqual(desktop["Accept"], "*/*")
        self.assertIn("sec-ch-ua", desktop)
        custom = headers_mod.session_headers("CustomUA")
        self.assertEqual(custom, {"User-Agent": "CustomUA", "Accept": "*/*"})

    def test_make_session_keeps_ua_and_hints(self):
        session = core_mod.make_session(headers={"Referer": "https://x/"})
        self.assertEqual(session.headers["User-Agent"], headers_mod.DEFAULT_UA)
        self.assertEqual(session.headers["Referer"], "https://x/")
        self.assertIn("sec-ch-ua", session.headers)

    def test_make_session_uses_system_ca_context(self):
        session = core_mod.make_session()
        adapter = session.get_adapter("https://api.github.com/")
        self.assertIsInstance(adapter, core_mod._SystemCAAdapter)
        request = core_mod.requests.Request("GET", "https://api.github.com/")
        prepared = session.prepare_request(request)
        _, pool_kwargs = adapter.build_connection_pool_key_attributes(prepared, True)
        self.assertIs(pool_kwargs["ssl_context"], core_mod._system_ssl_context())
        self.assertNotIn("ca_certs", pool_kwargs)
        self.assertNotIn("ca_cert_dir", pool_kwargs)
        _, disabled = adapter.build_connection_pool_key_attributes(prepared, False)
        self.assertNotIn("ssl_context", disabled)
        _, custom = adapter.build_connection_pool_key_attributes(prepared, "ca.pem")
        self.assertNotIn("ssl_context", custom)
        self.assertEqual(custom["ca_certs"], "ca.pem")

    def test_stealth_identity_in_sync(self):
        from stealth import fingerprint, profiles

        self.assertEqual(fingerprint.CHROME_VERSION, headers_mod.CHROME_VERSION)
        chrome = profiles.HEADERS["chrome"]
        self.assertEqual(
            {k: chrome[k] for k in headers_mod.CLIENT_HINTS},
            headers_mod.CLIENT_HINTS,
        )
        # 桌面 UA 的平台/版本必须与 client hints 自洽
        self.assertIn(f"Chrome/{headers_mod.CHROME_VERSION}", headers_mod.DEFAULT_UA)
        self.assertEqual(chrome["sec-ch-ua-platform"], '"Windows"')
        self.assertIn("Windows NT", headers_mod.DEFAULT_UA)

    def test_identity_extensions_and_merge_are_derived(self):
        from stealth import fingerprint, profiles, tls_fetch

        fp = fingerprint.Fingerprint()
        self.assertEqual(browser_mod._DESKTOP_UA, fp.user_agent)
        self.assertEqual(browser_mod._UA_METADATA, fp.ua_metadata)
        self.assertEqual(
            profiles.HEADERS["chrome"]["Accept"], headers_mod.ACCEPT_DOCUMENT
        )
        self.assertEqual(
            profiles.HEADERS["chrome"]["Accept-Language"],
            headers_mod.ACCEPT_LANGUAGE,
        )

        for ext in ("mpeg", "mpg", "3gp", "wmv", "m2ts", "opus", "wma", "mka", "m3u"):
            self.assertIn(ext, scanner_mod.MEDIA_EXTS)
            self.assertIn(ext, core_mod._VIDEO_EXT)
            self.assertIsNotNone(
                core_mod._VIDEO_RE.search(f"https://example.com/a.{ext}?x=1"),
                ext,
            )
        self.assertIn("ico", img_mod._IMG_EXT)

        mappings = ({"X-A": "1", "x-b": "2"}, {"x-a": "3"})
        self.assertEqual(
            headers_mod.merge_headers(*mappings),
            tls_fetch._merge_headers_ci(*mappings),
        )
        self.assertEqual(headers_mod.merge_headers(*mappings), {"x-b": "2", "x-a": "3"})


# ============================ 打包配置 ============================
class TestBundleSpec(unittest.TestCase):
    @staticmethod
    def _run_spec(root: Path, bundle_env: str | None):
        spec = Path(__file__).resolve().parent / "CrawlerTool.spec"
        captured = {}

        class DummyAnalysis:
            def __init__(self, *args, **kwargs):
                captured["binaries"] = list(kwargs.get("binaries") or [])
                captured["datas"] = list(kwargs.get("datas") or [])
                captured["hiddenimports"] = list(kwargs.get("hiddenimports") or [])
                captured["excludes"] = list(kwargs.get("excludes") or [])
                self.pure = []
                self.scripts = []
                self.binaries = []
                self.datas = []

        def dummy_pyz(*args, **kwargs):
            return object()

        def dummy_exe(*args, **kwargs):
            captured["exe"] = dict(kwargs)
            return object()

        with mock.patch.dict(os.environ, {}, clear=False):
            if bundle_env is None:
                os.environ.pop("CRAWLERTOOL_BUNDLE_ASSETS", None)
            else:
                os.environ["CRAWLERTOOL_BUNDLE_ASSETS"] = bundle_env
            code = spec.read_text(encoding="utf-8")
            namespace = {
                "__file__": str(spec),
                "SPECPATH": str(root),
                "Analysis": DummyAnalysis,
                "PYZ": dummy_pyz,
                "EXE": dummy_exe,
            }
            exec(compile(code, str(spec), "exec"), namespace)
        bundled = [
            Path(src).name for src, dest in captured["binaries"] if dest == "."
        ]
        return bundled, captured

    @staticmethod
    def _make_root(assets=()):
        root = Path(tempfile.mkdtemp())
        (root / "build_assets").mkdir()
        for name in assets:
            (root / "build_assets" / name).write_bytes(b"x")
        return root

    def test_auto_and_explicit_modes_bundle_complete_assets(self):
        full_assets = ("ffmpeg.exe", "ffprobe.exe", "yt-dlp.exe")
        for env_value in (None, "auto", "1", "true", "yes", "full", "on"):
            root = self._make_root(full_assets)
            bundled, _ = self._run_spec(root, env_value)
            self.assertEqual(sorted(bundled), sorted(full_assets), env_value)
        for env_value in ("0", "false", "no", "basic", "off"):
            root = self._make_root(full_assets)
            bundled, _ = self._run_spec(root, env_value)
            self.assertEqual(bundled, [], env_value)

    def test_auto_without_assets_bundles_none(self):
        root = self._make_root()
        bundled, _ = self._run_spec(root, None)
        self.assertEqual(bundled, [])

    def test_invalid_or_incomplete_assets_fail_loudly(self):
        for env_value in ("full", "1", "true"):
            root = self._make_root(("ffmpeg.exe", "ffprobe.exe"))
            with self.assertRaises(SystemExit):
                self._run_spec(root, env_value)
        root = self._make_root(("ffmpeg.exe",))
        with self.assertRaises(SystemExit):
            self._run_spec(root, "auto")
        root = self._make_root(("ffmpeg.exe", "ffprobe.exe", "yt-dlp.exe"))
        with self.assertRaises(SystemExit):
            self._run_spec(root, "typo")
        # basic/off 模式不要求资产齐全
        root = self._make_root(("ffmpeg.exe",))
        bundled, _ = self._run_spec(root, "0")
        self.assertEqual(bundled, [])

    def test_build_bat_checks_required_and_optional_deps(self):
        bat = (Path(__file__).resolve().parent / "打包.bat").read_text(encoding="utf-8")
        for token in ("PIL", "yt_dlp", "PyQt6", "curl_cffi"):
            self.assertIn(token, bat)

    def test_spec_includes_gui_and_pyqt6(self):
        root = self._make_root()
        _, captured = self._run_spec(root, None)
        self.assertIn("crawler.gui", captured["hiddenimports"])
        self.assertNotIn("PyQt6", captured["excludes"])
        self.assertEqual(captured["exe"].get("hide_console"), "hide-early")


# ============================ 原生加速模块 ============================
class TestNative(unittest.TestCase):
    EXTS = {"jpg", "jpeg", "png", "gif", "webp", "bmp", "svg"}

    HTML = (
        '<img src="a.jpg">'
        '<img src="/b.png" data-src="lazy.webp" srcset="s1.jpg 1x, s2.jpg 2x">'
        '<img src="data:image/png;base64,xx">'
        '<img src="javascript:void(0)">'
        '<img src="a.jpg?x=1&amp;y=2">'
        '<img src="&#106;.jpg">'
        '<img src="&hellip;.jpg">'
        '<IMG SRC="A.JPG">'
        '<img src="a.jpg" src="b.jpg">'
        '<img src="../up.jpg">'
        '<img src="//cdn.example.com/x.jpg">'
        "<script>var x = \"<img src='evil.jpg'>\";</script>"
        "<!-- <img src='hidden.jpg'> -->"
        '<video src="v.mp4"><source src="s.m3u8"></video>'
        '<p>https:\\/\\/cdn.example.com\\/v.mp4</p>'
    )

    BASES = (
        "https://example.com/page",
        "https://example.com/dir/page.html",
        "http://example.com/a/b/c?q=1#frag",
        "file:///C:/tmp/dir/page.html",
    )

    def test_candidates_include_project_root_native(self):
        root = Path(__file__).resolve().parent
        self.assertIn(root / "native" / "fastmedia.exe", list(native_mod._candidates()))

    def test_exe_path_finds_fake_exe(self):
        tmp = Path(tempfile.mkdtemp())
        fake = tmp / "fastmedia.exe"
        fake.write_bytes(b"stub")
        old_cache = native_mod._exe_cache
        try:
            native_mod._exe_cache = native_mod._MISSING
            with mock.patch.object(native_mod, "_candidates", lambda: [fake]):
                self.assertEqual(native_mod.exe_path(), fake)
            native_mod._exe_cache = native_mod._MISSING
            with mock.patch.object(native_mod, "_candidates", lambda: [tmp / "missing.exe"]):
                self.assertIsNone(native_mod.exe_path())
        finally:
            native_mod._exe_cache = old_cache

    def test_missing_exe_falls_back(self):
        big = self.HTML + " " * native_mod.MIN_HTML_CHARS
        with mock.patch.object(native_mod, "exe_path", return_value=None):
            self.assertIsNone(native_mod.extract_images(big, "https://x/", self.EXTS))
            self.assertIsNone(native_mod.extract_videos(big, "https://x/"))
            self.assertIsNone(native_mod.names_from_urls(["https://x/a.jpg"] * 5000))
            self.assertEqual(
                img_mod.extract_image_urls(big, "https://x/", self.EXTS)[0],
                "https://x/a.jpg",
            )
            self.assertIn(
                "https://x/v.mp4", web_mod.extract_video_urls(big, "https://x/")
            )

    def test_broken_exe_returns_none(self):
        bogus = Path(tempfile.gettempdir()) / "no-such-fastmedia.exe"
        with mock.patch.object(native_mod, "exe_path", return_value=bogus):
            self.assertIsNone(native_mod._request("img", "", "<html></html>"))

    def test_small_batches_skip_exe(self):
        with mock.patch.object(native_mod, "_request") as request:
            self.assertIsNone(native_mod.names_from_urls(["https://x/a.jpg"] * 100))
            self.assertIsNone(native_mod.safe_names(["a.jpg"] * 100))
        request.assert_not_called()

    def test_small_html_skips_exe(self):
        with mock.patch.object(native_mod, "_request") as request:
            self.assertEqual(
                img_mod.extract_image_urls('<img src="a.jpg">', "https://x/", self.EXTS),
                ["https://x/a.jpg"],
            )
            self.assertEqual(
                web_mod.extract_video_urls('<video src="a.mp4">', "https://x/"),
                ["https://x/a.mp4"],
            )
        request.assert_not_called()
        with mock.patch.object(native_mod, "_request", return_value=None) as request:
            img_mod.extract_image_urls(
                self.HTML + " " * native_mod.MIN_HTML_CHARS, "https://x/", self.EXTS
            )
        request.assert_called_once()

    def test_unencodable_input_returns_none(self):
        self.assertIsNone(native_mod.names_from_urls(["https://x/a\nb.jpg"] * 5000))
        self.assertIsNone(native_mod.safe_names(["a\nb"] * 5000))
        self.assertIsNone(native_mod.extract_images("<x>", "https://x/\na", self.EXTS))

    @unittest.skipUnless(native_mod.available(), "native/fastmedia.exe 未编译")
    def test_images_match_python(self):
        for base in self.BASES:
            for allow_file in (False, True):
                self.assertEqual(
                    native_mod.extract_images(self.HTML, base, self.EXTS, allow_file),
                    img_mod._extract_image_urls_py(self.HTML, base, self.EXTS, allow_file),
                    msg=f"base={base} allow_file={allow_file}",
                )

    @unittest.skipUnless(native_mod.available(), "native/fastmedia.exe 未编译")
    def test_videos_match_python(self):
        for base in self.BASES:
            self.assertEqual(
                native_mod.extract_videos(self.HTML, base),
                web_mod._extract_video_urls_py(self.HTML, base),
                msg=f"base={base}",
            )

    @unittest.skipUnless(native_mod.available(), "native/fastmedia.exe 未编译")
    def test_ext_filter_matches_python(self):
        html = '<img src="a.jpg"><img src="b.png">'
        for exts in ({"png"}, {"jpg", "png"}, {"JPG"}, {".jpg"}):
            self.assertEqual(
                native_mod.extract_images(html, "https://x/", exts),
                img_mod._extract_image_urls_py(html, "https://x/", exts),
                msg=f"exts={exts}",
            )
        # 空扩展名集合无法用行协议表达, 原生侧放弃, 由调用方回退
        self.assertIsNone(native_mod.extract_images(html, "https://x/", set()))
        self.assertEqual(img_mod.extract_image_urls(html, "https://x/", set()), [])
        # 非 ASCII 扩展名的大小写规则与 C++ 不同, 原生侧同样放弃
        self.assertIsNone(native_mod.extract_images(html, "https://x/", {"Ä"}))
        self.assertEqual(img_mod.extract_image_urls(html, "https://x/", {"Ä"}), [])

    @unittest.skipUnless(native_mod.available(), "native/fastmedia.exe 未编译")
    def test_names_match_python(self):
        urls = [
            "https://x.com/a.jpg",
            "https://x.com/dir/b%20c.png",
            "https://x.com/dir/",
            "https://x.com",
            "https://x.com/a;b.jpg",
            "https://x.com/a.jpg?x=1#frag",
            "https://x.com/%E4%B8%AD.jpg",
            "https://x.com/中文.jpg",
            "https://x.com/a%00b.jpg",
            "https://x.com/a%zz.jpg",
            "https://x.com/.hidden",
            "file:///C:/tmp/a:b*c?.jpg",
        ]
        values = urls * 500
        self.assertEqual(
            native_mod.names_from_urls(values),
            [core_mod.name_from_url(u) for u in values],
        )

    @unittest.skipUnless(native_mod.available(), "native/fastmedia.exe 未编译")
    def test_invalid_utf8_name_falls_back(self):
        self.assertIsNone(native_mod.names_from_urls(["https://x.com/a%FF.jpg"] * 5000))


# ============================ 通用 WASM 引擎 ============================
def _uleb(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _section(section_id: int, body: bytes) -> bytes:
    return bytes([section_id]) + _uleb(len(body)) + body


def _wasm_name(value: str) -> bytes:
    raw = value.encode("utf-8")
    return _uleb(len(raw)) + raw


def _wasm_fixture() -> bytes:
    """95 字节模块: 导出 memory / sign(ptr,len)->ptr+len / get8(ptr)->byte / base()->1024。"""
    types = b"\x03"
    types += b"\x60" + bytes([2, 0x7F, 0x7F]) + bytes([1, 0x7F])
    types += b"\x60" + bytes([1, 0x7F]) + bytes([1, 0x7F])
    types += b"\x60" + bytes([0]) + bytes([1, 0x7F])
    functions = bytes([3, 0, 1, 2])
    memory = bytes([1, 0x00, 0x01])
    exports = bytes([4])
    exports += _wasm_name("memory") + bytes([0x02, 0x00])
    exports += _wasm_name("sign") + bytes([0x00, 0x00])
    exports += _wasm_name("get8") + bytes([0x00, 0x01])
    exports += _wasm_name("base") + bytes([0x00, 0x02])
    bodies = [
        bytes([0x00, 0x20, 0x00, 0x20, 0x01, 0x6A, 0x0B]),
        bytes([0x00, 0x20, 0x00, 0x2D, 0x00, 0x00, 0x0B]),
        bytes([0x00, 0x41, 0x80, 0x08, 0x0B]),
    ]
    code = bytes([len(bodies)])
    for body in bodies:
        code += _uleb(len(body)) + body
    return (
        b"\x00asm\x01\x00\x00\x00"
        + _section(1, types)
        + _section(3, functions)
        + _section(5, memory)
        + _section(7, exports)
        + _section(10, code)
    )


class TestVideoProcessing(unittest.TestCase):
    def test_videoproc_command_builders(self):
        with mock.patch.object(videoproc_mod, "exe_path", return_value=Path("C:/x/videoproc.exe")):
            convert = videoproc_mod.build_convert_command(
                "in.mp4",
                "out.webm",
                codec="libvpx-vp9",
                crf=30,
                preset="fast",
                width=640,
                height=360,
                fps=24,
                no_audio=True,
                audio_bitrate="192k",
                ffmpeg="ffmpeg.exe",
            )
            merge = videoproc_mod.build_merge_command(
                ["a.mp4", "b.mp4"],
                "merged.mp4",
                reencode=True,
                crf=20,
                preset="slow",
                ffmpeg="ffmpeg.exe",
            )
        expected_exe = str(Path("C:/x/videoproc.exe"))
        self.assertEqual(convert[:4], [expected_exe, "convert", "in.mp4", "-o"])
        self.assertIn("--codec", convert)
        self.assertIn("libvpx-vp9", convert)
        self.assertIn("--width", convert)
        self.assertIn("640", convert)
        self.assertIn("--fps", convert)
        self.assertIn("24", convert)
        self.assertIn("--no-audio", convert)
        self.assertIn("--audio-bitrate", convert)
        self.assertIn("192k", convert)
        self.assertIn("--ffmpeg", convert)
        self.assertEqual(
            merge[:5],
            [expected_exe, "merge", "a.mp4", "b.mp4", "-o"],
        )
        self.assertIn("--reencode", merge)
        self.assertIn("--preset", merge)
        self.assertIn("slow", merge)
        self.assertIn("--crf", merge)
        self.assertIn("20", merge)

    def test_videoproc_availability_and_run(self):
        with mock.patch.object(videoproc_mod, "_exe_cache", videoproc_mod._MISSING), \
                mock.patch.object(videoproc_mod, "_candidates", return_value=[Path("missing.exe")]):
            self.assertIsNone(videoproc_mod.exe_path())
            self.assertFalse(videoproc_mod.available())
        with mock.patch.object(videoproc_mod, "_exe_cache", videoproc_mod._MISSING), \
                mock.patch.object(videoproc_mod, "_candidates", return_value=[Path("native/videoproc.exe")]), \
                mock.patch.object(Path, "is_file", return_value=True):
            self.assertTrue(videoproc_mod.available())
        with mock.patch.object(videoproc_mod, "exe_path", return_value=None):
            with self.assertRaises(RuntimeError) as ctx:
                videoproc_mod.build_convert_command("a.mp4", "b.mp4")
        self.assertIn("videoproc.exe", str(ctx.exception))
        fake = mock.Mock(returncode=0)
        with mock.patch.object(videoproc_mod, "exe_path", return_value=Path("vp.exe")), \
                mock.patch.object(videoproc_mod.core, "run_command", return_value=fake) as run_mock:
            result = videoproc_mod.run_convert("a.mp4", "b.mp4", ffmpeg="ffmpeg.exe")
            merge_result = videoproc_mod.run_merge(["a.mp4", "b.mp4"], "out.mp4")
        self.assertIs(result, fake)
        self.assertIs(merge_result, fake)
        self.assertEqual(run_mock.call_count, 2)
        self.assertEqual(run_mock.call_args_list[0].args[0][0], "vp.exe")
        self.assertEqual(run_mock.call_args_list[1].args[0][1], "merge")

    def test_media_video_convert_merge_prefers_native(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out.mp4"
            convert_args = argparse.Namespace(
                input="in.mp4",
                output=str(output),
                codec="libx264",
                crf=25,
                preset="fast",
                width=640,
                height=0,
                fps=30,
                no_audio=True,
                audio_bitrate="192k",
            )
            merge_args = argparse.Namespace(
                files=["a.mp4", "b.mp4"],
                output=str(output),
                reencode=True,
                crf=21,
                preset="slow",
            )
            with mock.patch.object(media_mod, "require_bin", return_value="ffmpeg.exe"), \
                    mock.patch.object(media_mod.videoproc_mod, "available", return_value=True), \
                    mock.patch.object(media_mod.videoproc_mod, "run_convert", return_value=mock.Mock(returncode=0)) as convert_mock, \
                    mock.patch.object(media_mod.videoproc_mod, "run_merge", return_value=mock.Mock(returncode=0)) as merge_mock, \
                    mock.patch.object(media_mod, "run_command") as fallback_mock:
                media_mod.video_convert(convert_args)
                media_mod.video_merge(merge_args)
            self.assertEqual(convert_mock.call_args.args, ("in.mp4", output))
            self.assertEqual(convert_mock.call_args.kwargs["codec"], "libx264")
            self.assertEqual(convert_mock.call_args.kwargs["preset"], "fast")
            self.assertEqual(convert_mock.call_args.kwargs["width"], 640)
            self.assertEqual(convert_mock.call_args.kwargs["fps"], 30)
            self.assertTrue(convert_mock.call_args.kwargs["no_audio"])
            self.assertEqual(convert_mock.call_args.kwargs["audio_bitrate"], "192k")
            self.assertEqual(merge_mock.call_args.args, (["a.mp4", "b.mp4"], output))
            self.assertEqual(merge_mock.call_args.kwargs["crf"], 21)
            self.assertEqual(merge_mock.call_args.kwargs["preset"], "slow")
            self.assertTrue(merge_mock.call_args.kwargs["reencode"])
            fallback_mock.assert_not_called()

    def test_media_video_fallback_when_native_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out.mp4"
            convert_args = argparse.Namespace(
                input="in.mp4",
                output=str(output),
                codec="libx264",
                crf=24,
                preset="fast",
                width=0,
                height=0,
                fps=0,
                no_audio=False,
                audio_bitrate="128k",
            )
            merge_args = argparse.Namespace(
                files=["a.mp4", "b.mp4"],
                output=str(output),
                reencode=False,
                crf=23,
                preset="veryfast",
            )
            failed = mock.Mock(returncode=1)
            ok = mock.Mock(returncode=0)
            logs = []
            with mock.patch.object(media_mod, "require_bin", return_value="ffmpeg.exe"), \
                    mock.patch.object(media_mod.videoproc_mod, "available", return_value=True), \
                    mock.patch.object(media_mod.videoproc_mod, "run_convert", return_value=failed), \
                    mock.patch.object(media_mod.videoproc_mod, "run_merge", return_value=failed), \
                    mock.patch.object(media_mod, "run_command", return_value=ok) as run_mock, \
                    mock.patch.object(media_mod, "log", logs.append):
                media_mod.video_convert(convert_args)
                media_mod.video_merge(merge_args)
            self.assertEqual(run_mock.call_count, 2)
            convert_cmd = run_mock.call_args_list[0].args[0]
            merge_cmd = run_mock.call_args_list[1].args[0]
            self.assertEqual(convert_cmd[:2], ["ffmpeg.exe", "-y"])
            self.assertEqual(merge_cmd[:5], ["ffmpeg.exe", "-y", "-f", "concat", "-safe"])
            self.assertIn("[回退] C++ 转码失败，改用 ffmpeg 重试。", logs)
            self.assertIn("[回退] C++ 合并失败，改用 ffmpeg 重试。", logs)
            self.assertIn("[完成] 转码成功。", logs)
            self.assertIn("[完成] 合并成功。", logs)

    def test_media_video_convert_fallback_when_native_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "out.webm"
            args = argparse.Namespace(
                input="in.mp4",
                output=str(output),
                codec="libvpx-vp9",
                crf=33,
                preset="medium",
                width=320,
                height=0,
                fps=0,
                no_audio=False,
                audio_bitrate="192k",
            )
            fake = mock.Mock(returncode=0)
            logs = []
            with mock.patch.object(media_mod, "require_bin", return_value="ffmpeg.exe"), \
                    mock.patch.object(media_mod.videoproc_mod, "available", return_value=False), \
                    mock.patch.object(media_mod, "run_command", return_value=fake) as run_mock, \
                    mock.patch.object(media_mod, "log", logs.append):
                media_mod.video_convert(args)
            cmd = run_mock.call_args.args[0]
            self.assertEqual(cmd[:2], ["ffmpeg.exe", "-y"])
            self.assertIn("libvpx-vp9", cmd)
            self.assertIn("medium", cmd)
            self.assertIn("scale=320:-2", cmd)
            self.assertIn("192k", cmd)
            self.assertIn("-loglevel", cmd)
            self.assertIn("-nostats", cmd)
            self.assertIn("[完成] 转码成功。", logs)

    def test_media_video_rejects_output_over_input(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "same.mp4"
            convert_args = argparse.Namespace(
                input=str(path),
                output=str(path),
                codec="libx264",
                crf=23,
                preset="veryfast",
                width=0,
                height=0,
                fps=0,
                no_audio=False,
                audio_bitrate="128k",
            )
            merge_args = argparse.Namespace(
                files=[str(path)],
                output=str(path),
                reencode=False,
                crf=23,
                preset="veryfast",
            )
            logs = []
            with mock.patch.object(media_mod, "require_bin", return_value="ffmpeg.exe"), \
                    mock.patch.object(media_mod.videoproc_mod, "available", return_value=True), \
                    mock.patch.object(media_mod.videoproc_mod, "run_convert") as convert_mock, \
                    mock.patch.object(media_mod.videoproc_mod, "run_merge") as merge_mock, \
                    mock.patch.object(media_mod, "run_command") as run_mock, \
                    mock.patch.object(media_mod, "log", logs.append):
                media_mod.video_convert(convert_args)
                media_mod.video_merge(merge_args)
            convert_mock.assert_not_called()
            merge_mock.assert_not_called()
            run_mock.assert_not_called()
            self.assertTrue(any("不能覆盖输入视频" in line for line in logs))

    def test_cli_video_convert_transcode_and_merge_options(self):
        parser = cli_mod.build_parser()
        convert = parser.parse_args([
            "video", "convert", "in.mp4", "-o", "out.webm",
            "--codec", "libvpx-vp9", "--crf", "30", "--preset", "fast",
            "--width", "640", "--height", "360", "--fps", "24",
            "--no-audio", "--audio-bitrate", "192k",
        ])
        self.assertEqual(convert.vcmd, "convert")
        self.assertEqual(convert.codec, "libvpx-vp9")
        self.assertEqual(convert.preset, "fast")
        self.assertEqual(convert.audio_bitrate, "192k")
        transcode = parser.parse_args(["video", "transcode", "in.mp4", "-o", "out.mp4"])
        self.assertEqual(transcode.vcmd, "transcode")
        merge = parser.parse_args([
            "video", "merge", "a.mp4", "b.mp4", "-o", "out.mp4",
            "--reencode", "--crf", "20", "--preset", "slow",
        ])
        self.assertEqual(merge.vcmd, "merge")
        self.assertEqual(merge.preset, "slow")
        with mock.patch.object(media_mod, "video_convert") as convert_mock:
            cli_mod.cmd_video(transcode)
        convert_mock.assert_called_once_with(transcode)

    def test_videoproc_executable_convert_and_merge(self):
        if not videoproc_mod.available():
            self.skipTest("videoproc.exe 未构建")
        ffmpeg = media_mod.resolve_bin("ffmpeg")
        if not ffmpeg:
            for candidate in (
                r"C:\msys64\ucrt64\bin\ffmpeg.exe",
                r"C:\msys64\mingw64\bin\ffmpeg.exe",
            ):
                if Path(candidate).is_file():
                    ffmpeg = candidate
                    break
        if not ffmpeg:
            self.skipTest("ffmpeg 不可用")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "one.mp4"
            second = root / "two.mp4"
            for path, color in ((first, "red"), (second, "blue")):
                proc = subprocess.run(
                    [
                        ffmpeg, "-y", "-f", "lavfi", "-i",
                        f"color=c={color}:size=96x64:rate=10:duration=0.4",
                        "-f", "lavfi", "-i", "sine=frequency=440:duration=0.4",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p",
                        "-c:a", "aac", "-shortest", str(path),
                    ],
                    capture_output=True,
                )
                self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
            converted = root / "converted.webm"
            result = videoproc_mod.run_convert(
                first,
                converted,
                codec="libvpx-vp9",
                crf=40,
                width=48,
                fps=8,
                no_audio=True,
                ffmpeg=ffmpeg,
            )
            self.assertEqual(result.returncode, 0)
            self.assertTrue(converted.is_file() and converted.stat().st_size > 0)
            merged = root / "merged.mp4"
            result = videoproc_mod.run_merge(
                [first, second], merged, reencode=True, ffmpeg=ffmpeg
            )
            self.assertEqual(result.returncode, 0)
            self.assertTrue(merged.is_file() and merged.stat().st_size > 0)
            original_size = first.stat().st_size
            conflict = videoproc_mod.run_convert(first, first, ffmpeg=ffmpeg)
            self.assertNotEqual(conflict.returncode, 0)
            self.assertEqual(first.stat().st_size, original_size)


class TestWasm(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.module = Path(cls.tmp.name) / "fixture.wasm"
        cls.module.write_bytes(_wasm_fixture())

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_discover(self):
        html = (
            '<link rel="preload" href="/static/sdk.wasm?v=1">'
            '<script>var u = "https:\\/\\/cdn.example.com\\/a\\/b.wasm?x=1#frag";</script>'
            "<script>fetch('glue.wasm')</script>"
            '<script src="/static/sdk.wasm?v=1"></script>'
            '<a href="data:application/wasm;base64,AAAA">x</a>'
            '<script>var x = "not-a-wasm.js"</script>'
        )
        self.assertEqual(
            wasm_mod.discover(html, "https://example.com/dir/page.html"),
            [
                "https://example.com/static/sdk.wasm?v=1",
                "https://cdn.example.com/a/b.wasm?x=1",
                "https://example.com/dir/glue.wasm",
            ],
        )
        self.assertEqual(wasm_mod.discover("", "https://example.com/"), [])

    def test_describe(self):
        desc = wasm_mod.describe(self.module)
        self.assertIsNotNone(desc)
        self.assertEqual(desc["size"], 95)
        self.assertFalse(desc["has_imports"])
        self.assertEqual(desc["memories"], [{"min": 1}])
        self.assertIsNone(desc["start"])
        names = [item["name"] for item in desc["functions"]]
        self.assertEqual(names, ["sign", "get8", "base"])
        sign = wasm_mod.function_signature(desc, "sign")
        self.assertEqual(sign["params"], ["i32", "i32"])
        self.assertEqual(sign["results"], ["i32"])
        self.assertEqual([item["name"] for item in wasm_mod.candidate_exports(desc)], ["sign"])

    def test_describe_imports(self):
        types = b"\x01\x60\x00\x00"
        imports = b"\x01" + _wasm_name("env") + _wasm_name("ext") + b"\x00\x00"
        exports = b"\x00"
        module = (
            b"\x00asm\x01\x00\x00\x00"
            + _section(1, types)
            + _section(2, imports)
            + _section(7, exports)
        )
        path = Path(self.tmp.name) / "imports.wasm"
        path.write_bytes(module)
        desc = wasm_mod.describe(path)
        self.assertTrue(desc["has_imports"])
        self.assertEqual(desc["imports"][0]["module"], "env")
        self.assertEqual(desc["imports"][0]["name"], "ext")
        self.assertEqual(desc["functions"], [])

    def test_describe_rejects_broken_module(self):
        bad = Path(self.tmp.name) / "bad.wasm"
        bad.write_bytes(b"\x00asm\x01\x00\x00\x00\x01")
        self.assertIsNone(wasm_mod.describe(bad))
        bad.write_bytes(b"MZ\x90\x00" + b"\x00" * 8)
        self.assertIsNone(wasm_mod.describe(bad))

    def test_missing_runtime_returns_none(self):
        with mock.patch.object(wasm_mod, "exe_path", return_value=None):
            self.assertFalse(wasm_mod.available())
            self.assertIsNone(wasm_mod.run(self.module, "sign", b"abc"))

    def test_missing_exe_returns_none(self):
        bogus = Path(self.tmp.name) / "no-such-wasmrun.exe"
        with mock.patch.object(wasm_mod, "exe_path", return_value=bogus):
            self.assertIsNone(wasm_mod.run(self.module, "sign", b"abc"))

    @unittest.skipUnless(wasm_mod.available(), "native/wasmrun.exe 未编译")
    def test_run_bytes_and_returns(self):
        sign = wasm_mod.run(self.module, "sign", b"abc", ret="i32", input_ptr=0x400)
        self.assertEqual(sign, (0x400 + 3).to_bytes(4, "little"))
        get8 = wasm_mod.run(
            self.module, "get8", b"abc", args="i32:ptr", ret="i32", input_ptr=0x400
        )
        self.assertEqual(get8, (ord("a")).to_bytes(4, "little"))
        base = wasm_mod.run(self.module, "base", args="none", ret="i32")
        self.assertEqual(base, (1024).to_bytes(4, "little"))
        # 默认输入地址 0x1000
        default = wasm_mod.run(self.module, "sign", b"abc", ret="i32")
        self.assertEqual(default, (0x1000 + 3).to_bytes(4, "little"))
        # ptr+len 指向未初始化内存, cstr 为空
        self.assertEqual(wasm_mod.run(self.module, "sign", b"abc", input_ptr=0x400), b"")

    @unittest.skipUnless(wasm_mod.available(), "native/wasmrun.exe 未编译")
    def test_run_rejects_bad_input(self):
        self.assertIsNone(wasm_mod.run(self.module, "", b"abc"))
        self.assertIsNone(wasm_mod.run(self.module, "sign\x00x", b"abc"))
        self.assertIsNone(wasm_mod.run(Path(self.tmp.name) / "nope.wasm", "sign"))
        self.assertIsNone(wasm_mod.run(self.module, "nope", b"abc"))

    def test_fetch_cache(self):
        class Response:
            status_code = 200
            content = _wasm_fixture()

            def raise_for_status(self):
                pass

        class Session:
            def __init__(self, response):
                self.response = response
                self.calls = []

            def get(self, url, timeout=30):
                self.calls.append(url)
                return self.response

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session = Session(Response())
            first = wasm_mod.fetch_module("https://example.com/sdk.wasm", session, directory=root)
            self.assertIsNotNone(first)
            self.assertEqual(first.read_bytes(), _wasm_fixture())
            self.assertEqual(len(session.calls), 1)

            second = wasm_mod.fetch_module("https://example.com/sdk.wasm", session, directory=root)
            self.assertEqual(second, first)
            self.assertEqual(len(session.calls), 1)

            bad = Session(type("R", (), {"status_code": 200, "content": b"not-wasm"})())
            self.assertIsNone(
                wasm_mod.fetch_module("https://example.com/bad.wasm", bad, directory=root)
            )
            fail = Session(type("R", (), {"status_code": 404})())
            self.assertIsNone(
                wasm_mod.fetch_module("https://example.com/404.wasm", fail, directory=root)
            )

    def test_fetch_cache_ttl_refreshes_expired(self):
        class Response:
            status_code = 200
            content = _wasm_fixture()

            def raise_for_status(self):
                pass

        class Session:
            def __init__(self):
                self.calls = []

            def get(self, url, timeout=30):
                self.calls.append(url)
                return Response()

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            index_path = root / "index.json"
            session = Session()
            url = "https://example.com/ttl.wasm"
            first = wasm_mod.fetch_module(url, session, directory=root)
            self.assertIsNotNone(first)
            data = json.loads(index_path.read_text("utf-8"))
            old_time = int(time.time()) - wasm_mod._CACHE_TTL - 10
            data[url]["fetched_at"] = old_time
            index_path.write_text(json.dumps(data), "utf-8")

            second = wasm_mod.fetch_module(url, session, directory=root)
            self.assertEqual(second, first)
            self.assertEqual(len(session.calls), 2)
            refreshed = json.loads(index_path.read_text("utf-8"))[url]["fetched_at"]
            self.assertGreater(refreshed, old_time)

    def test_index_updates_merge_without_fixed_temp_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            index_path = root / "index.json"
            original_write = wasm_mod._write_index

            def slow_write(path, data):
                time.sleep(0.05)
                original_write(path, data)

            with mock.patch.object(wasm_mod, "_write_index", side_effect=slow_write):
                threads = [
                    threading.Thread(
                        target=wasm_mod._update_index,
                        args=(index_path, f"https://example.com/{name}.wasm", {"sha256": name}),
                    )
                    for name in ("one", "two")
                ]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(5)
                    self.assertFalse(thread.is_alive())
            data = wasm_mod._read_index(index_path)
            self.assertEqual(
                set(data),
                {"https://example.com/one.wasm", "https://example.com/two.wasm"},
            )
            self.assertEqual(sorted(p.name for p in root.iterdir()), ["index.json"])

    def test_fetch_module_owned_session_and_response_closed(self):
        class Response:
            status_code = 200
            content = _wasm_fixture()

            def __init__(self):
                self.closed = False

            def raise_for_status(self):
                pass

            def close(self):
                self.closed = True

        class Session:
            def __init__(self):
                self.calls = []
                self.responses = []

            def get(self, url, timeout=30):
                self.calls.append(url)
                response = Response()
                self.responses.append(response)
                return response

            def close(self):
                self.closed = True

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            owned = Session()
            owned.closed = False
            with mock.patch.object(wasm_mod.core, "make_session", return_value=owned) as make:
                path = wasm_mod.fetch_module(
                    "https://example.com/owned.wasm", directory=root
                )
            self.assertIsNotNone(path)
            make.assert_called_once_with()
            self.assertTrue(owned.responses[0].closed)
            self.assertTrue(owned.closed)

            external = Session()
            external.closed = False
            path2 = wasm_mod.fetch_module(
                "https://example.com/external.wasm", external, directory=root
            )
            self.assertIsNotNone(path2)
            self.assertTrue(external.responses[0].closed)
            self.assertFalse(external.closed)

    def test_payload_limit_is_independent_and_reported(self):
        fake_proc = mock.Mock(returncode=0, stdout=b"", stderr=b"")
        with mock.patch.object(wasm_mod, "exe_path", return_value=Path("fake-wasmrun.exe")):
            with mock.patch.object(wasm_mod, "_MAX_PAYLOAD_BYTES", 4):
                with mock.patch.object(wasm_mod.subprocess, "run", return_value=fake_proc) as run:
                    error = {}
                    self.assertIsNone(
                        wasm_mod.run(self.module, "sign", b"12345", error=error)
                    )
                    run.assert_not_called()
                    self.assertEqual(error["stage"], "payload")
                with mock.patch.object(wasm_mod.subprocess, "run", return_value=fake_proc) as run:
                    self.assertEqual(wasm_mod.run(self.module, "sign", b"1234"), b"")
                    run.assert_called_once()

    def test_run_reports_exit_code_stderr_and_timeout(self):
        for rc in (2, 3, 4):
            fake_proc = mock.Mock(
                returncode=rc, stdout=b"", stderr=f"failure-{rc}".encode("utf-8")
            )
            error = {}
            with mock.patch.object(wasm_mod, "exe_path", return_value=Path("fake-wasmrun.exe")), \
                    mock.patch.object(wasm_mod.subprocess, "run", return_value=fake_proc):
                self.assertIsNone(wasm_mod.run(self.module, "sign", b"abc", error=error))
            self.assertEqual(error["returncode"], rc)
            self.assertIn(f"failure-{rc}", error["stderr"])

        error = {}
        with mock.patch.object(wasm_mod, "exe_path", return_value=Path("fake-wasmrun.exe")), \
                mock.patch.object(
                    wasm_mod.subprocess,
                    "run",
                    side_effect=subprocess.TimeoutExpired("wasmrun", 1),
                ):
            self.assertIsNone(wasm_mod.run(self.module, "sign", b"abc", error=error))
        self.assertEqual(error["stage"], "timeout")

    def test_cli_wasm_commands_close_sessions_and_report_exit_code(self):
        class Resp:
            def __init__(self):
                self.text = "<html></html>"
                self.url = "https://example.com/"
                self.closed = False

            def raise_for_status(self):
                pass

            def close(self):
                self.closed = True

        class Sess:
            def __init__(self):
                self.closed = False
                self.resp = Resp()

            def get(self, *args, **kwargs):
                return self.resp

            def close(self):
                self.closed = True

        parser = cli_mod.build_parser()
        logs = LogCapture()
        with mock.patch.object(core_mod, "log", logs):
            inspect_session = Sess()
            with mock.patch.object(cli_mod, "_wasm_session", return_value=inspect_session), \
                    mock.patch.object(cli_mod, "_wasm_module", return_value=None):
                parser.parse_args(["wasm", "inspect", "x.wasm"]).func(
                    parser.parse_args(["wasm", "inspect", "x.wasm"])
                )
            self.assertTrue(inspect_session.closed)

            run_session = Sess()
            args = parser.parse_args(
                ["wasm", "run", str(self.module), "--export", "sign"]
            )

            def fake_run(*a, **kw):
                kw["error"].update(
                    {"stage": "run", "returncode": 4, "stderr": "unknown import env.ext"}
                )
                return None

            with mock.patch.object(cli_mod, "_wasm_session", return_value=run_session), \
                    mock.patch.object(cli_mod, "_wasm_module", return_value=self.module), \
                    mock.patch.object(wasm_mod, "run", side_effect=fake_run):
                args.func(args)
            self.assertTrue(run_session.closed)
            self.assertIn("退出码 4", logs.text)
            self.assertIn("unknown import env.ext", logs.text)

            discover_session = Sess()
            with mock.patch.object(cli_mod, "_wasm_session", return_value=discover_session):
                args = parser.parse_args(["wasm", "discover", "https://example.com/"])
                args.func(args)
            self.assertTrue(discover_session.closed)
            self.assertTrue(discover_session.resp.closed)

    def test_cli_parser(self):
        parser = cli_mod.build_parser()
        args = parser.parse_args(["wasm", "inspect", "sdk.wasm"])
        self.assertIs(args.func, cli_mod.cmd_wasm_inspect)
        args = parser.parse_args(
            [
                "wasm", "run", "sdk.wasm", "--export", "sign",
                "--data", "abc", "--ptr", "0x400", "--ret", "i32",
            ]
        )
        self.assertIs(args.func, cli_mod.cmd_wasm_run)
        self.assertEqual((args.export_name, args.data, args.ret), ("sign", "abc", "i32"))
        args = parser.parse_args(["wasm", "discover", "https://example.com/", "--describe"])
        self.assertIs(args.func, cli_mod.cmd_wasm_discover)
        self.assertTrue(args.describe)

    @unittest.skipUnless(wasm_mod.available(), "native/wasmrun.exe 未编译")
    def test_cli_inspect_and_run(self):
        logs = LogCapture()
        parser = cli_mod.build_parser()
        with mock.patch.object(core_mod, "log", logs):
            args = parser.parse_args(["wasm", "inspect", str(self.module)])
            args.func(args)
        self.assertIn("sign(i32, i32) -> (i32)", logs.text)
        self.assertIn("候选", logs.text)

        logs.lines.clear()
        with mock.patch.object(core_mod, "log", logs):
            args = parser.parse_args(
                [
                    "wasm", "run", str(self.module), "--export", "sign",
                    "--data", "abc", "--ptr", "0x400", "--ret", "i32",
                ]
            )
            args.func(args)
        self.assertIn("1027", logs.text)

    def test_cli_discover_local_html(self):
        page = Path(self.tmp.name) / "page.html"
        page.write_text(
            '<script>fetch("https://cdn.example.com/x.wasm")</script>', encoding="utf-8"
        )
        logs = LogCapture()
        with mock.patch.object(core_mod, "log", logs):
            args = cli_mod.build_parser().parse_args(["wasm", "discover", str(page)])
            args.func(args)
        self.assertIn("https://cdn.example.com/x.wasm", logs.text)


class TestSearch(unittest.TestCase):
    class _Resp:
        def __init__(self, payload, status=200):
            self._payload = payload
            self.status_code = status

        def json(self):
            return self._payload

    class _Session:
        def __init__(self, payload=None, status=200):
            self.payload = payload if payload is not None else {}
            self.status = status
            self.calls = []

        def get(self, url, **kwargs):
            self.calls.append((url, kwargs))
            return TestSearch._Resp(self.payload, self.status)

        def post(self, url, **kwargs):
            self.calls.append((url, kwargs))
            return TestSearch._Resp(self.payload, self.status)

    def test_bilibili_search_parses_video_and_article(self):
        def fake_get_json(url, session, timeout, stealth, **kwargs):
            if kwargs["params"]["search_type"] == "video":
                return {
                    "result": [
                        {
                            "bvid": "BV1xx411c7mD",
                            "title": "<em class=\"keyword\">测试</em>视频",
                            "author": "UP主",
                            "pic": "//i0.hdslb.com/cover.jpg",
                            "duration": "03:20",
                            "description": "简介",
                            "play": 1234,
                        }
                    ]
                }
            return {
                "result": [
                    {
                        "id": 12345,
                        "title": "图文&amp;相册",
                        "author": "作者",
                        "desc": "描述",
                        "image_urls": ["//i0.hdslb.com/1.jpg", "http://i0.hdslb.com/2.jpg"],
                        "view": 99,
                    }
                ]
            }

        session = self._Session()
        opts = core_mod.DownloadOptions(stealth="off")
        with mock.patch.object(search_mod.bili_mod, "_get_json", side_effect=fake_get_json):
            out = search_mod.search_bilibili("测试", opts=opts, session=session)
        self.assertEqual(len(out), 2)
        video, article = out
        self.assertEqual(video["source"], "bilibili")
        self.assertEqual(video["kind"], "video")
        self.assertEqual(video["title"], "测试视频")
        self.assertEqual(video["url"], "https://www.bilibili.com/video/BV1xx411c7mD")
        self.assertEqual(video["cover"], "https://i0.hdslb.com/cover.jpg")
        self.assertEqual(video["play_count"], 1234)
        self.assertEqual(article["kind"], "image")
        self.assertEqual(article["title"], "图文&相册")
        self.assertEqual(article["url"], "https://www.bilibili.com/read/cv12345")
        self.assertEqual(
            article["image_urls"],
            ["https://i0.hdslb.com/1.jpg", "https://i0.hdslb.com/2.jpg"],
        )
        self.assertTrue(any("bilibili.com" in call[0] for call in session.calls))

    def test_bilibili_search_kind_filter(self):
        calls = []

        def fake_get_json(url, session, timeout, stealth, **kwargs):
            calls.append(kwargs["params"]["search_type"])
            return {"result": []}

        with mock.patch.object(search_mod.bili_mod, "_get_json", side_effect=fake_get_json):
            out = search_mod.search_bilibili(
                "图", kind="image", opts=core_mod.DownloadOptions(stealth="off"),
                session=self._Session(),
            )
        self.assertEqual(out, [])
        self.assertEqual(calls, ["article"])

    def test_iqiyi_search_parses_templates_and_filters_kind(self):
        payload = {
            "data": {
                "templates": [
                    {
                        "template": 112,
                        "intentAlbumInfos": [
                            {
                                "title": "剧集一",
                                "img": "//pic.iqiyipic.com/a.jpg",
                                "pageUrl": "http://www.iqiyi.com/a_1.html",
                                "subscriptContent": "更新至 10 集",
                                "qipuId": 111,
                                "uploader": "平台",
                            },
                            {
                                "title": "无链接作品",
                                "img": "//pic.iqiyipic.com/b.jpg",
                            },
                        ],
                    },
                    {
                        "template": 108,
                        "albumInfo": {
                            "title": "短片二",
                            "img": "https://pic.iqiyipic.com/c.avif",
                            "pageUrl": "https://www.iqiyi.com/v_2.html",
                            "duration": "15000",
                            "brief": "简介",
                            "qipuId": 222,
                        },
                    },
                    {
                        "template": 108,
                        "albumInfos": [
                            {
                                "title": "剧集一",
                                "img": "//pic.iqiyipic.com/a.jpg",
                                "pageUrl": "https://www.iqiyi.com/a_1.html",
                                "qipuId": 111,
                            }
                        ],
                    },
                    {"template": 108, "docs": [{"title": "非法链接", "pageUrl": "javascript:alert(1)"}]},
                ]
            }
        }
        session = self._Session(payload)
        opts = core_mod.DownloadOptions(stealth="off")
        out = search_mod.search_iqiyi("剧", opts=opts, session=session)
        self.assertEqual(len(out), 2)
        self.assertEqual(out[0]["source"], "iqiyi")
        self.assertEqual(out[0]["kind"], "video")
        self.assertEqual(out[0]["title"], "剧集一")
        self.assertEqual(out[0]["url"], "https://www.iqiyi.com/a_1.html")
        self.assertEqual(out[0]["cover"], "https://pic.iqiyipic.com/a.jpg")
        self.assertEqual(out[1]["url"], "https://www.iqiyi.com/v_2.html")
        self.assertEqual(out[1]["duration"], "00:15")
        self.assertEqual(search_mod.search_iqiyi("图", kind="image", session=session), [])

    def test_douyin_search_requires_cookie_and_handles_2483(self):
        opts = core_mod.DownloadOptions(stealth="off")
        with self.assertRaises(search_mod.SearchError) as caught:
            search_mod.search_douyin("猫", opts=opts, session=self._Session())
        self.assertIn("Cookie", str(caught.exception))
        opts.cookie = "sessionid=abc"
        with self.assertRaises(search_mod.SearchError) as caught:
            search_mod.search_douyin(
                "猫", opts=opts,
                session=self._Session({"status_code": 2483, "status_msg": "请先登录，再继续搜索吧"}),
            )
        self.assertIn("登录", str(caught.exception))

    def test_douyin_search_parses_video_and_image(self):
        payload = {
            "status_code": 0,
            "data": [
                {
                    "type": 1,
                    "aweme_info": {
                        "aweme_id": "111",
                        "desc": "视频标题",
                        "author": {"nickname": "作者甲"},
                        "video": {
                            "duration": 15000,
                            "cover": {"url_list": ["https://p3.douyinpic.com/cover.jpg"]},
                        },
                        "statistics": {"digg_count": 88, "play_count": 1000},
                    },
                },
                {
                    "type": 2,
                    "aweme_info": {
                        "aweme_id": "222",
                        "desc": "图文标题",
                        "author": {"nickname": "作者乙"},
                        "images": [
                            {"url_list": ["https://p3.douyinpic.com/1.webp"]},
                            {"url_list": ["https://p3.douyinpic.com/2.webp"]},
                        ],
                    },
                },
            ],
        }
        opts = core_mod.DownloadOptions(stealth="off", cookie="sessionid=abc")
        out = search_mod.search_douyin("测试", opts=opts, session=self._Session(payload))
        self.assertEqual(len(out), 2)
        video, image = out
        self.assertEqual(video["kind"], "video")
        self.assertEqual(video["url"], "https://www.douyin.com/video/111")
        self.assertEqual(video["cover"], "https://p3.douyinpic.com/cover.jpg")
        self.assertEqual(video["author"], "作者甲")
        self.assertEqual(video["duration"], "00:15")
        self.assertEqual(image["kind"], "image")
        self.assertEqual(image["url"], "https://www.douyin.com/note/222")
        self.assertEqual(
            image["image_urls"],
            ["https://p3.douyinpic.com/1.webp", "https://p3.douyinpic.com/2.webp"],
        )
        video_only = search_mod.search_douyin(
            "视频", kind="video", opts=opts, session=self._Session(payload)
        )
        self.assertEqual([item["aweme_id"] for item in video_only], ["111"])
        image_only = search_mod.search_douyin(
            "图片", kind="image", opts=opts, session=self._Session(payload)
        )
        self.assertEqual([item["aweme_id"] for item in image_only], ["222"])

    def test_douyin_search_reads_cookie_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "cookies.json"
            path.write_text(
                json.dumps(
                    [
                        {"name": "sessionid", "value": "fileval", "domain": ".douyin.com"},
                        {"name": "other", "value": "x", "domain": ".example.com"},
                    ]
                ),
                encoding="utf-8",
            )
            opts = core_mod.DownloadOptions(stealth="off", cookie_file=str(path))
            session = self._Session({"status_code": 0, "data": []})
            search_mod.search_douyin("测试", opts=opts, session=session)
        headers = session.calls[0][1]["headers"]
        self.assertIn("sessionid=fileval", headers["Cookie"])
        self.assertNotIn("other=", headers["Cookie"])

    def test_netease_search_parses_songs_and_filters_kind(self):
        payload = {
            "code": 200,
            "result": {
                "songs": [
                    {
                        "id": 347230,
                        "name": "海阔天空",
                        "dt": 326000,
                        "ar": [{"name": "Beyond"}],
                        "al": {
                            "name": "乐与怒",
                            "picUrl": "http://p1.music.126.net/a.jpg",
                        },
                        "pop": 100,
                    },
                    {
                        "id": 2,
                        "name": "合唱",
                        "dt": 65000,
                        "ar": [
                            {
                                "name": "甲",
                                "img1v1Url": "http://p1.music.126.net/artist.jpg",
                            },
                            {"name": "乙"},
                        ],
                        "al": {"name": "专辑二"},
                    },
                    {"name": "无 ID"},
                ]
            },
        }
        session = self._Session(payload)
        opts = core_mod.DownloadOptions(stealth="off")
        out = search_mod.search_netease("海阔天空", opts=opts, session=session)
        self.assertEqual(len(out), 2)
        first, second = out
        self.assertEqual(first["source"], "netease")
        self.assertEqual(first["kind"], "music")
        self.assertEqual(first["title"], "海阔天空")
        self.assertEqual(first["author"], "Beyond")
        self.assertEqual(first["url"], "https://music.163.com/song?id=347230")
        self.assertEqual(first["cover"], "https://p1.music.126.net/a.jpg")
        self.assertEqual(first["duration"], "05:26")
        self.assertEqual(first["description"], "专辑：乐与怒")
        self.assertEqual(first["album"], "乐与怒")
        self.assertEqual(first["song_id"], "347230")
        self.assertEqual(first["play_count"], 100)
        self.assertEqual(second["author"], "甲 / 乙")
        self.assertEqual(second["cover"], "https://p1.music.126.net/artist.jpg")
        self.assertEqual(second["duration"], "01:05")
        self.assertEqual(second["description"], "专辑：专辑二")
        self.assertEqual(second["url"], "https://music.163.com/song?id=2")
        call_url, kwargs = session.calls[0]
        self.assertEqual(call_url, search_mod._NETEASE_SEARCH_URL)
        self.assertEqual(
            kwargs["params"],
            {"s": "海阔天空", "type": 1, "limit": 20, "offset": 0},
        )
        self.assertEqual(kwargs["headers"]["Referer"], "https://music.163.com/")
        self.assertIn("User-Agent", kwargs["headers"])
        no_calls = self._Session(payload)
        self.assertEqual(
            search_mod.search_netease(
                "海阔天空", kind="video", opts=opts, session=no_calls
            ),
            [],
        )
        self.assertEqual(no_calls.calls, [])
        page_session = self._Session({"code": 200, "result": {"songs": []}})
        search_mod.search_netease(
            "海阔天空", page=2, limit=5, kind="music", opts=opts, session=page_session
        )
        self.assertEqual(
            page_session.calls[0][1]["params"],
            {"s": "海阔天空", "type": 1, "limit": 5, "offset": 5},
        )

    def test_netease_search_errors(self):
        opts = core_mod.DownloadOptions(stealth="off")
        with self.assertRaises(search_mod.SearchError) as caught:
            search_mod.search_netease(
                "测试", opts=opts, session=self._Session({}, status=500)
            )
        self.assertIn("HTTP 500", str(caught.exception))
        with self.assertRaises(search_mod.SearchError) as caught:
            search_mod.search_netease(
                "测试",
                opts=opts,
                session=self._Session({"code": 400, "message": "参数错误"}),
            )
        self.assertIn("code=400", str(caught.exception))
        self.assertIn("参数错误", str(caught.exception))
        with self.assertRaises(search_mod.SearchError) as caught:
            search_mod.search_netease(
                "测试", opts=opts, session=self._Session(["bad"])
            )
        self.assertIn("返回数据格式异常", str(caught.exception))
        with mock.patch.object(search_mod, "_source_list", return_value=["netease"]), \
                mock.patch.object(search_mod, "search_netease", return_value=[]):
            with self.assertRaises(search_mod.SearchError):
                search_mod.search_all("测试", sources="netease", kind="audio", opts=opts)

    def test_search_all_partial_failure_and_invalid_source(self):
        video = {"source": "bilibili", "kind": "video", "title": "B", "url": "https://b/1"}
        movie = {"source": "iqiyi", "kind": "video", "title": "I", "url": "https://i/1"}
        song = {"source": "netease", "kind": "music", "title": "M", "url": "https://music.163.com/song?id=1"}
        qq_song = {"source": "qq", "kind": "music", "title": "Q", "url": "https://y.qq.com/n/ryqq/songDetail/1"}
        kugou_song = {"source": "kugou", "kind": "music", "title": "K", "url": "https://www.kugou.com/mixsong/1.html"}
        opts = core_mod.DownloadOptions(stealth="off")
        with mock.patch.object(search_mod, "search_bilibili", return_value=[video]), \
                mock.patch.object(search_mod, "search_douyin", side_effect=search_mod.SearchError("需要 Cookie")), \
                mock.patch.object(search_mod, "search_iqiyi", return_value=[movie]), \
                mock.patch.object(search_mod, "search_netease", return_value=[song]), \
                mock.patch.object(search_mod, "search_qq", return_value=[qq_song]), \
                mock.patch.object(search_mod, "search_kugou", return_value=[kugou_song]):
            outcome = search_mod.search_all("测试", sources="all", kind="all", opts=opts)
        self.assertEqual(
            outcome["sources"],
            ["bilibili", "douyin", "iqiyi", "netease", "qq", "kugou"],
        )
        self.assertEqual(
            [item["source"] for item in outcome["results"]],
            ["bilibili", "iqiyi", "netease", "qq", "kugou"],
        )
        self.assertEqual(outcome["label"]["netease"], "网易云音乐")
        self.assertEqual(outcome["label"]["qq"], "QQ音乐")
        self.assertEqual(outcome["label"]["kugou"], "酷狗音乐")
        self.assertEqual(len(outcome["errors"]), 1)
        self.assertEqual(outcome["errors"][0]["source"], "douyin")
        self.assertIn("Cookie", outcome["errors"][0]["message"])
        with self.assertRaises(search_mod.SearchError):
            search_mod.search_all("测试", sources="unknown", opts=opts)
        with self.assertRaises(search_mod.SearchError):
            search_mod.search_all(" ", opts=opts)

    def test_search_music_skips_video_sources_without_requests(self):
        opts = core_mod.DownloadOptions(stealth="off")
        session = self._Session()
        calls = []
        with mock.patch.object(search_mod.bili_mod, "_get_json", side_effect=lambda *a, **k: calls.append("bili")):
            self.assertEqual(
                search_mod.search_bilibili("歌", kind="music", opts=opts, session=session),
                [],
            )
        self.assertEqual(
            search_mod.search_iqiyi("歌", kind="music", opts=opts, session=session),
            [],
        )
        self.assertEqual(
            search_mod.search_douyin("歌", kind="music", opts=opts, session=session),
            [],
        )
        self.assertEqual(session.calls, [])
        self.assertEqual(calls, [])

    def test_qq_search_signs_and_parses_songs(self):
        class QQSession:
            def __init__(self):
                self.calls = []

            def post(self, url, **kwargs):
                self.calls.append(("post", url, kwargs))
                return TestSearch._Resp(
                    {
                        "code": 0,
                        "req": {
                            "code": 0,
                            "data": {
                                "body": {
                                    "song": {
                                        "list": [
                                            {
                                                "mid": "mid1",
                                                "id": 4835784,
                                                "name": "<em>海阔天空</em>",
                                                "interval": 324,
                                                "singer": [
                                                    {"name": "BEYOND"},
                                                    {"name": "甲"},
                                                ],
                                                "album": {
                                                    "mid": "alb1",
                                                    "name": "乐与怒",
                                                },
                                            },
                                            {
                                                "mid": "mid2",
                                                "id": 2,
                                                "name": "第二首",
                                                "interval": 1500,
                                                "singer": [{"name": "歌手"}],
                                                "album": {
                                                    "mid": "",
                                                    "name": "专辑二",
                                                    "pic": "http://img.example/p.jpg",
                                                },
                                            },
                                            {"name": "无 mid"},
                                        ]
                                    }
                                }
                            },
                        },
                    }
                )

            def get(self, url, **kwargs):
                self.calls.append(("get", url, kwargs))
                return TestSearch._Resp(
                    {
                        "code": 0,
                        "req_0": {
                            "code": 0,
                            "data": {
                                "sip": ["http://dl.example/"],
                                "midurlinfo": [
                                    {"songmid": "mid1", "purl": "a.m4a?vkey=1"},
                                    {"songmid": "mid2", "purl": ""},
                                ],
                            },
                        },
                    }
                )

        session = QQSession()
        opts = core_mod.DownloadOptions(stealth="off")
        with mock.patch.object(search_mod.time, "time", return_value=1700000000), \
                mock.patch.object(search_mod.secrets, "token_hex", return_value="a" * 40), \
                mock.patch.object(search_mod.secrets, "token_bytes", side_effect=lambda n: b"A" * n):
            out = search_mod.search_qq(
                "海阔天空", page=1, limit=2, kind="music", opts=opts, session=session
            )
        self.assertEqual(len(out), 2)
        first, second = out
        self.assertEqual(first["source"], "qq")
        self.assertEqual(first["kind"], "music")
        self.assertEqual(first["title"], "海阔天空")
        self.assertEqual(first["author"], "BEYOND / 甲")
        self.assertEqual(first["url"], "https://y.qq.com/n/ryqq/songDetail/mid1")
        self.assertEqual(
            first["cover"],
            "https://y.gtimg.cn/music/photo_new/T002R300x300M000alb1.jpg",
        )
        self.assertEqual(first["duration"], "05:24")
        self.assertEqual(first["description"], "专辑：乐与怒")
        self.assertEqual(first["album"], "乐与怒")
        self.assertEqual(first["song_mid"], "mid1")
        self.assertEqual(first["song_id"], "4835784")
        self.assertEqual(first["audio_url"], "http://dl.example/a.m4a?vkey=1")
        self.assertEqual(second["cover"], "https://img.example/p.jpg")
        self.assertEqual(second["audio_url"], "")
        self.assertEqual(second["duration"], "25:00")
        method, call_url, kwargs = session.calls[0]
        self.assertEqual(method, "post")
        self.assertEqual(call_url, search_mod._QQ_SEARCH_URL)
        headers = kwargs["headers"]
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(headers["Referer"], "http://y.qq.com")
        self.assertEqual(headers["User-Agent"], search_mod._QQ_UA)
        decoded_sign = base64.b64decode(headers["Sign"])
        self.assertEqual(len(decoded_sign), 32)
        self.assertEqual(decoded_sign[:12], b"N" * 12)
        self.assertEqual(len(base64.b64decode(headers["Mask"])) % 8, 0)
        body = json.loads(kwargs["data"])
        self.assertEqual(body["comm"]["OpenUDID"], "a" * 40)
        self.assertEqual(body["comm"]["tmeAppID"], "qqmusic")
        req = body["req"]
        self.assertEqual(req["module"], "music.search.SearchCgiService")
        self.assertEqual(req["method"], "DoSearchForQQMusicDesktop")
        self.assertEqual(req["param"]["query"], "海阔天空")
        self.assertEqual(req["param"]["num_per_page"], 2)
        self.assertEqual(req["param"]["page_num"], 1)
        get_method, get_url, get_kwargs = session.calls[1]
        self.assertEqual(get_method, "get")
        self.assertEqual(get_url, search_mod._QQ_VKEY_URL)
        self.assertEqual(
            get_kwargs["headers"]["Referer"], "https://y.qq.com/"
        )
        vkey_data = json.loads(get_kwargs["params"]["data"])
        self.assertEqual(
            vkey_data["req_0"]["param"]["songmid"], ["mid1", "mid2"]
        )
        self.assertEqual(vkey_data["req_0"]["param"]["songtype"], [0, 0])
        no_calls = QQSession()
        self.assertEqual(
            search_mod.search_qq(
                "海阔天空", kind="video", opts=opts, session=no_calls
            ),
            [],
        )
        self.assertEqual(no_calls.calls, [])
        with self.assertRaises(search_mod.SearchError):
            search_mod.search_qq(" ", opts=opts, session=no_calls)

    def test_qq_search_errors_and_vkey_fallback(self):
        opts = core_mod.DownloadOptions(stealth="off")
        with self.assertRaises(search_mod.SearchError) as caught:
            search_mod.search_qq(
                "测试", opts=opts, session=self._Session({}, status=500)
            )
        self.assertIn("HTTP 500", str(caught.exception))
        with self.assertRaises(search_mod.SearchError) as caught:
            search_mod.search_qq(
                "测试",
                opts=opts,
                session=self._Session({"code": -1, "message": "bad"}),
            )
        self.assertIn("code=-1", str(caught.exception))
        self.assertIn("bad", str(caught.exception))
        with self.assertRaises(search_mod.SearchError) as caught:
            search_mod.search_qq(
                "测试",
                opts=opts,
                session=self._Session(
                    {"code": 0, "req": {"code": 2001, "message": "limited"}}
                ),
            )
        self.assertIn("code=2001", str(caught.exception))
        self.assertIn("limited", str(caught.exception))
        with self.assertRaises(search_mod.SearchError) as caught:
            search_mod.search_qq(
                "测试", opts=opts, session=self._Session(["bad"])
            )
        self.assertIn("返回数据格式异常", str(caught.exception))

        class VkeyFailSession:
            def __init__(self):
                self.calls = []

            def post(self, url, **kwargs):
                self.calls.append(("post", url, kwargs))
                return TestSearch._Resp(
                    {
                        "code": 0,
                        "req": {
                            "code": 0,
                            "data": {
                                "body": {
                                    "song": {
                                        "list": [
                                            {
                                                "mid": "mid1",
                                                "name": "歌",
                                                "interval": 60,
                                                "singer": [{"name": "手"}],
                                            }
                                        ]
                                    }
                                }
                            },
                        },
                    }
                )

            def get(self, url, **kwargs):
                raise OSError("vkey down")

        with mock.patch.object(search_mod.time, "time", return_value=1700000000), \
                mock.patch.object(search_mod.secrets, "token_hex", return_value="b" * 40), \
                mock.patch.object(search_mod.secrets, "token_bytes", side_effect=lambda n: b"B" * n):
            out = search_mod.search_qq(
                "歌", opts=opts, session=VkeyFailSession()
            )
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["audio_url"], "")
        self.assertEqual(out[0]["duration"], "01:00")

    def test_kugou_search_parses_songs_and_audio_urls(self):
        class KugouSession:
            def __init__(self):
                self.calls = []

            def get(self, url, **kwargs):
                self.calls.append((url, kwargs))
                if url == search_mod._KUGOU_SEARCH_URL:
                    return TestSearch._Resp(
                        {
                            "status": 1,
                            "error_code": 0,
                            "error_msg": "",
                            "data": {
                                "total": 2,
                                "lists": [
                                    {
                                        "SongName": "<em>晴天</em>",
                                        "SingerName": "周杰伦",
                                        "AlbumName": "叶惠美",
                                        "Duration": 269,
                                        "FileHash": "hash1",
                                        "MixSongID": 32100650,
                                        "Image": "http://imge.kugou.com/stdmusic/{size}/a.jpg",
                                    },
                                    {
                                        "SongName": "第二首",
                                        "SingerName": "甲/乙",
                                        "AlbumName": "",
                                        "Duration": 65,
                                        "FileHash": "",
                                        "HQFileHash": "hash2",
                                        "trans_param": {
                                            "union_cover": "http://imge.kugou.com/stdmusic/{size}/b.jpg"
                                        },
                                    },
                                    {"SongName": "无 hash"},
                                    "bad",
                                ],
                            },
                        }
                    )
                if url == search_mod._KUGOU_PLAY_URL:
                    file_hash = kwargs["params"]["hash"]
                    url_value = (
                        "https://sharefs.example/a.mp3"
                        if file_hash == "hash1"
                        else ""
                    )
                    return TestSearch._Resp({"url": url_value})
                raise AssertionError(url)

        session = KugouSession()
        opts = core_mod.DownloadOptions(stealth="off")
        out = search_mod.search_kugou(
            "晴天", page=2, limit=5, kind="music", opts=opts, session=session
        )
        self.assertEqual(len(out), 2)
        first, second = out
        self.assertEqual(first["source"], "kugou")
        self.assertEqual(first["kind"], "music")
        self.assertEqual(first["title"], "晴天")
        self.assertEqual(first["author"], "周杰伦")
        self.assertEqual(first["album"], "叶惠美")
        self.assertEqual(first["description"], "专辑：叶惠美")
        self.assertEqual(first["duration"], "04:29")
        self.assertEqual(
            first["cover"],
            "https://imge.kugou.com/stdmusic/400/a.jpg",
        )
        self.assertEqual(first["url"], "https://www.kugou.com/mixsong/32100650.html")
        self.assertEqual(first["file_hash"], "hash1")
        self.assertEqual(first["mix_song_id"], "32100650")
        self.assertEqual(first["audio_url"], "https://sharefs.example/a.mp3")
        self.assertEqual(second["author"], "甲/乙")
        self.assertEqual(second["duration"], "01:05")
        self.assertEqual(second["url"], "https://www.kugou.com/song/#hash=hash2")
        self.assertEqual(second["file_hash"], "hash2")
        self.assertEqual(
            second["cover"],
            "https://imge.kugou.com/stdmusic/400/b.jpg",
        )
        self.assertEqual(second["audio_url"], "")
        self.assertEqual(second["description"], "")
        search_calls = [
            (url, kwargs)
            for url, kwargs in session.calls
            if url == search_mod._KUGOU_SEARCH_URL
        ]
        self.assertEqual(len(search_calls), 1)
        self.assertEqual(
            search_calls[0][1]["params"],
            {"platform": "WebFilter", "keyword": "晴天", "page": 2, "pagesize": 5},
        )
        self.assertEqual(
            search_calls[0][1]["headers"]["Referer"], "https://www.kugou.com/"
        )
        play_calls = [
            kwargs
            for url, kwargs in session.calls
            if url == search_mod._KUGOU_PLAY_URL
        ]
        self.assertEqual(
            {call["params"]["hash"] for call in play_calls}, {"hash1", "hash2"}
        )
        self.assertTrue(all(call["params"]["cmd"] == "playInfo" for call in play_calls))
        self.assertTrue(
            all(call["headers"]["Referer"] == "https://m.kugou.com/" for call in play_calls)
        )
        no_calls = KugouSession()
        self.assertEqual(
            search_mod.search_kugou(
                "晴天", kind="image", opts=opts, session=no_calls
            ),
            [],
        )
        self.assertEqual(no_calls.calls, [])
        with self.assertRaises(search_mod.SearchError):
            search_mod.search_kugou(" ", opts=opts, session=no_calls)

    def test_kugou_search_errors(self):
        opts = core_mod.DownloadOptions(stealth="off")
        with self.assertRaises(search_mod.SearchError) as caught:
            search_mod.search_kugou(
                "测试", opts=opts, session=self._Session({}, status=500)
            )
        self.assertIn("HTTP 500", str(caught.exception))
        with self.assertRaises(search_mod.SearchError) as caught:
            search_mod.search_kugou(
                "测试",
                opts=opts,
                session=self._Session(
                    {"status": 0, "error_code": 20006, "error_msg": "err"}
                ),
            )
        self.assertIn("code=20006", str(caught.exception))
        self.assertIn("err", str(caught.exception))
        with self.assertRaises(search_mod.SearchError) as caught:
            search_mod.search_kugou(
                "测试", opts=opts, session=self._Session(["bad"])
            )
        self.assertIn("返回数据格式异常", str(caught.exception))

        class PlayFailSession:
            def get(self, url, **kwargs):
                if url == search_mod._KUGOU_SEARCH_URL:
                    return TestSearch._Resp(
                        {
                            "status": 1,
                            "error_code": 0,
                            "data": {
                                "lists": [
                                    {
                                        "SongName": "歌",
                                        "SingerName": "手",
                                        "Duration": 60,
                                        "FileHash": "hash1",
                                    }
                                ]
                            },
                        }
                    )
                return TestSearch._Resp({}, status=500)

        out = search_mod.search_kugou(
            "歌", opts=opts, session=PlayFailSession()
        )
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["audio_url"], "")

    def test_cli_search_json_and_main_route(self):
        parser = cli_mod.build_parser()
        args = parser.parse_args(
            [
                "search", "测试", "关键词", "--source", "bilibili",
                "--kind", "video", "--page", "2", "--limit", "5", "--json",
            ]
        )
        self.assertEqual(args.keyword, ["测试", "关键词"])
        self.assertEqual(args.source, "bilibili")
        self.assertEqual(args.kind, "video")
        self.assertEqual(args.page, 2)
        self.assertEqual(args.limit, 5)
        self.assertTrue(args.json)
        outcome = {
            "keyword": "测试 关键词",
            "results": [
                {
                    "source": "bilibili",
                    "kind": "video",
                    "title": "视频一",
                    "author": "UP",
                    "url": "https://www.bilibili.com/video/BV1xx411c7mD",
                }
            ],
            "errors": [],
            "label": search_mod._SOURCE_LABELS,
        }
        out = io.StringIO()
        logs = []
        with mock.patch.object(search_mod, "search_all", return_value=outcome), \
                mock.patch.object(core_mod, "log", logs.append):
            with mock.patch("sys.stdout", out):
                rc = cli_mod.cmd_search(args)
        self.assertEqual(rc, 0)
        text = out.getvalue()
        self.assertIn("[搜索摘要] ", text)
        self.assertIn("[搜索结果] ", text)
        self.assertIn("视频一", text)
        summary_line = [line for line in text.splitlines() if line.startswith("[搜索摘要] ")][0]
        summary = json.loads(summary_line[len("[搜索摘要] "):])
        self.assertEqual(summary["count"], 1)
        out2 = io.StringIO()
        args_plain = parser.parse_args(["search", "测试"])
        with mock.patch.object(search_mod, "search_all", return_value=outcome), \
                mock.patch.object(core_mod, "log", logs.append):
            rc2 = cli_mod.cmd_search(args_plain)
        self.assertEqual(rc2, 0)
        self.assertTrue(any("视频一" in line for line in logs))
        self.assertTrue(
            any("https://www.bilibili.com/video/BV1xx411c7mD" in line for line in logs),
            logs,
        )
        args_music = parser.parse_args(
            ["search", "歌", "--source", "netease", "--kind", "music"]
        )
        self.assertEqual(args_music.source, "netease")
        self.assertEqual(args_music.kind, "music")
        music_outcome = {
            "keyword": "歌",
            "results": [
                {
                    "source": "netease",
                    "kind": "music",
                    "title": "歌曲一",
                    "author": "歌手",
                    "url": "https://music.163.com/song?id=1",
                }
            ],
            "errors": [],
            "label": search_mod._SOURCE_LABELS,
        }
        music_logs = []
        with mock.patch.object(search_mod, "search_all", return_value=music_outcome), \
                mock.patch.object(core_mod, "log", music_logs.append):
            rc_music = cli_mod.cmd_search(args_music)
        self.assertEqual(rc_music, 0)
        self.assertTrue(
            any("[网易云音乐·音乐]" in line and "歌曲一" in line for line in music_logs),
            music_logs,
        )
        for source in ("qq", "kugou"):
            args_more = parser.parse_args(
                ["search", "歌", "--source", source, "--kind", "music"]
            )
            self.assertEqual(args_more.source, source)
            self.assertEqual(args_more.kind, "music")
        out3 = io.StringIO()
        with mock.patch.object(sys, "argv", ["CrawlerTool.py", "search", "测试", "--json"]), \
                mock.patch.object(search_mod, "search_all", return_value=outcome) as all_mock:
            with mock.patch("sys.stdout", out3):
                rc3 = cli_mod.main()
        self.assertEqual(rc3, 0)
        self.assertEqual(all_mock.call_args[0][0], "测试")

    def test_cli_search_returns_failure_when_all_sources_fail(self):
        args = cli_mod.build_parser().parse_args(["search", "测试", "--json"])
        outcome = {
            "keyword": "测试",
            "results": [],
            "errors": [{"source": "douyin", "label": "抖音", "message": "需要登录 Cookie"}],
            "label": search_mod._SOURCE_LABELS,
        }
        logs = []
        out = io.StringIO()
        with mock.patch.object(search_mod, "search_all", return_value=outcome), \
                mock.patch.object(core_mod, "log", logs.append):
            with mock.patch("sys.stdout", out):
                rc = cli_mod.cmd_search(args)
        self.assertEqual(rc, 1)
        self.assertIn("需要登录 Cookie", out.getvalue())

    def test_search_github_and_software_routing(self):
        opts = core_mod.DownloadOptions(stealth="off", timeout=12)
        result = {
            "source": "github",
            "kind": "software",
            "title": "acme/tool v1.2.3",
            "url": "https://github.com/acme/tool/releases/tag/v1.2.3",
        }
        fake_session = mock.MagicMock()
        with mock.patch.object(opts, "session", return_value=fake_session), \
                mock.patch.object(
                    github_mod,
                    "search_release_results",
                    return_value=[result],
                ) as search_mock:
            out = search_mod.search_github(
                "acme/tool", page=2, limit=5, kind="software", opts=opts, token="tok"
            )
        self.assertEqual(out, [result])
        self.assertEqual(search_mock.call_args.args, ("acme/tool",))
        self.assertEqual(search_mock.call_args.kwargs["page"], 2)
        self.assertEqual(search_mock.call_args.kwargs["limit"], 5)
        self.assertEqual(search_mock.call_args.kwargs["token"], "tok")
        self.assertEqual(search_mock.call_args.kwargs["session"], fake_session)
        self.assertEqual(search_mock.call_args.kwargs["timeout"], 12)
        fake_session.close.assert_called_once_with()

        with mock.patch.object(opts, "session", return_value=fake_session) as session_mock:
            self.assertEqual(
                search_mod.search_github("acme/tool", kind="video", opts=opts),
                [],
            )
        session_mock.assert_not_called()

        with mock.patch.object(opts, "session", return_value=fake_session), \
                mock.patch.object(
                    github_mod,
                    "search_release_results",
                    side_effect=github_mod.GitHubReleaseError("limited"),
                ):
            with self.assertRaises(search_mod.SearchError) as ctx:
                search_mod.search_github("acme/tool", opts=opts)
        self.assertIn("limited", str(ctx.exception))

        with mock.patch.object(search_mod, "search_github", return_value=[result]) as github_mock, \
                mock.patch.object(search_mod, "search_bilibili") as bili_mock:
            outcome = search_mod.search_all(
                "acme/tool",
                sources="github",
                kind="all",
                opts=opts,
                token="tok",
            )
        self.assertEqual(outcome["sources"], ["github"])
        self.assertEqual(outcome["results"][0]["source"], "github")
        self.assertEqual(outcome["label"]["github"], "GitHub Releases")
        github_mock.assert_called_once()
        self.assertEqual(github_mock.call_args.kwargs["token"], "tok")
        bili_mock.assert_not_called()

        with mock.patch.object(search_mod, "search_github", return_value=[result]) as github_mock:
            outcome = search_mod.search_all(
                "acme/tool", sources="all", kind="software", opts=opts
            )
        self.assertEqual(outcome["sources"], ["github"])
        self.assertEqual(len(outcome["results"]), 1)
        github_mock.assert_called_once()

        with mock.patch.object(search_mod, "search_github") as github_mock, \
                mock.patch.object(search_mod, "search_bilibili", return_value=[]), \
                mock.patch.object(search_mod, "search_douyin", return_value=[]), \
                mock.patch.object(search_mod, "search_iqiyi", return_value=[]), \
                mock.patch.object(search_mod, "search_netease", return_value=[]), \
                mock.patch.object(search_mod, "search_qq", return_value=[]), \
                mock.patch.object(search_mod, "search_kugou", return_value=[]):
            outcome = search_mod.search_all(
                "猫", sources="all", kind="all", opts=opts
            )
        github_mock.assert_not_called()
        self.assertEqual(
            outcome["sources"],
            ["bilibili", "douyin", "iqiyi", "netease", "qq", "kugou"],
        )
        with mock.patch.object(search_mod, "search_github", return_value=[]) as github_mock:
            outcome_music = search_mod.search_all(
                "歌", sources="github", kind="music", opts=opts
            )
        github_mock.assert_called_once()
        self.assertEqual(github_mock.call_args.kwargs["kind"], "music")
        self.assertEqual(outcome_music["sources"], ["github"])
        self.assertEqual(outcome_music["results"], [])

    def test_cli_search_github_options_and_token(self):
        parser = cli_mod.build_parser()
        args = parser.parse_args([
            "search", "acme/tool", "--source", "github", "--kind", "software",
            "--token", "tok", "--json",
        ])
        self.assertEqual(args.source, "github")
        self.assertEqual(args.kind, "software")
        self.assertEqual(args.token, "tok")
        outcome = {
            "keyword": "acme/tool",
            "results": [
                {
                    "source": "github",
                    "kind": "software",
                    "title": "acme/tool v1.2.3",
                    "url": "https://github.com/acme/tool/releases/tag/v1.2.3",
                }
            ],
            "errors": [],
            "label": search_mod._SOURCE_LABELS,
        }
        out = io.StringIO()
        with mock.patch.object(search_mod, "search_all", return_value=outcome) as all_mock, \
                mock.patch.object(core_mod, "log", lambda msg: None):
            with mock.patch("sys.stdout", out):
                rc = cli_mod.cmd_search(args)
        self.assertEqual(rc, 0)
        self.assertEqual(all_mock.call_args.kwargs["token"], "tok")
        self.assertEqual(all_mock.call_args.kwargs["sources"], "github")
        self.assertEqual(all_mock.call_args.kwargs["kind"], "software")
        logs = []
        args_plain = parser.parse_args([
            "search", "acme/tool", "--source", "github", "--kind", "software"
        ])
        with mock.patch.object(search_mod, "search_all", return_value=outcome), \
                mock.patch.object(core_mod, "log", logs.append):
            self.assertEqual(cli_mod.cmd_search(args_plain), 0)
        self.assertTrue(any("[GitHub Releases·软件]" in line for line in logs), logs)
        self.assertTrue(any("acme/tool v1.2.3" in line for line in logs), logs)

    def test_search_uses_per_site_cookie_profiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            bili = Path(tmp) / "bili.txt"
            bili.write_text(
                "# Netscape HTTP Cookie File\n"
                ".bilibili.com\tTRUE\t/\tFALSE\t0\tSESSDATA\tabc\n",
                encoding="utf-8",
            )
            opts = core_mod.DownloadOptions(
                stealth="off",
                cookie_profiles={
                    "bilibili": {"cookie_file": str(bili), "cookie": ""},
                    "douyin": {"cookie": "sessionid=dy"},
                },
            )
            captured = {}

            def fake_get_json(url, session, timeout, stealth, **kwargs):
                captured["bili_cookie"] = kwargs.get("cookie")
                return {"result": []}

            with mock.patch.object(
                search_mod.bili_mod, "_get_json", side_effect=fake_get_json
            ):
                search_mod.search_bilibili(
                    "测试",
                    opts=opts.for_site("bilibili"),
                    session=self._Session(),
                )
            self.assertEqual(captured["bili_cookie"], "SESSDATA=abc")
            seen = {}

            def fake_douyin(keyword, page=1, limit=20, *, kind="all", opts=None):
                seen["douyin_cookie"] = opts.cookie if opts else ""
                return []

            def fake_bili(keyword, page=1, limit=20, *, kind="all", opts=None):
                seen["bili_cookie_file"] = opts.cookie_file if opts else ""
                return []

            with mock.patch.object(search_mod, "search_douyin", fake_douyin), \
                    mock.patch.object(search_mod, "search_bilibili", fake_bili):
                outcome = search_mod.search_all(
                    "测试", sources=["douyin", "bilibili"], opts=opts
                )
            self.assertEqual(outcome["errors"], [])
            self.assertEqual(seen["douyin_cookie"], "sessionid=dy")
            self.assertEqual(seen["bili_cookie_file"], str(bili))


class TestGuiMetadata(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        path = Path(__file__).with_name("crawler") / "gui.py"
        spec = importlib.util.spec_from_file_location("crawler_gui_test_module", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cls.gui = module
        from PyQt6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_cli_no_args_routes_to_gui_and_args_keep_cli(self):
        with mock.patch.object(core_mod, "ensure_data_dir") as ensure, \
                mock.patch.object(cli_mod, "_launch_gui", return_value=0) as launch, \
                mock.patch.object(sys, "argv", ["CrawlerTool.py"]):
            cli_mod.main()
        ensure.assert_called_once_with()
        launch.assert_called_once_with()
        with mock.patch.object(core_mod, "ensure_data_dir") as ensure, \
                mock.patch.object(cli_mod, "_launch_gui") as launch, \
                mock.patch.object(sys, "argv", ["CrawlerTool.py", "--version"]):
            with self.assertRaises(SystemExit) as caught:
                cli_mod.main()
        self.assertEqual(caught.exception.code, 0)
        ensure.assert_called_once_with()
        launch.assert_not_called()
        from types import ModuleType

        fake = ModuleType("crawler.gui")
        fake.main = lambda: 7
        with mock.patch.dict(sys.modules, {"crawler.gui": fake}):
            self.assertEqual(cli_mod._launch_gui(), 7)

    def test_frozen_paths_use_exe_directory_and_exe_command(self):
        gui = self.gui
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "CrawlerTool.exe"
            with mock.patch.object(gui.sys, "frozen", True, create=True), \
                    mock.patch.object(gui.sys, "executable", str(exe)):
                self.assertEqual(gui._app_dir(), tmp)
                self.assertEqual(
                    gui.worker_command("ignored", ["auto", "https://a.com/x"]),
                    [str(exe), "auto", "https://a.com/x"],
                )
                path = Path(__file__).with_name("crawler") / "gui.py"
                spec = importlib.util.spec_from_file_location(
                    "crawler_gui_frozen_probe", path
                )
                module = importlib.util.module_from_spec(spec)
                sys.modules["crawler_gui_frozen_probe"] = module
                try:
                    spec.loader.exec_module(module)
                finally:
                    sys.modules.pop("crawler_gui_frozen_probe", None)
                self.assertEqual(module.HERE, tmp)
                self.assertEqual(module.DEFAULT_TOOL, str(exe))
                self.assertEqual(
                    module.STATE_FILE,
                    str(Path(tmp) / "CrawlerTool_Data" / ".crawler_gui_state_v2.json"),
                )
                self.assertEqual(
                    module.VERSION_FILE,
                    str(Path(tmp) / "CrawlerTool_Data" / "version.json"),
                )
                self.assertEqual(
                    module.COOKIE_DIR,
                    str(Path(tmp) / "CrawlerTool_Data" / "cookies"),
                )
                self.assertEqual(module.CrawlWorker.__module__, "crawler_gui_frozen_probe")

    def test_gui_startup_creates_data_dir_and_migrates_state(self):
        gui = self.gui
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "CrawlerTool_Data"
            legacy = root / ".crawler_gui_state_v2.json"
            state = data_dir / ".crawler_gui_state_v2.json"
            version = data_dir / "version.json"
            cookie_dir = data_dir / "cookies"
            legacy.write_text(
                json.dumps({"settings": {"workers": 19}}), encoding="utf-8"
            )
            with mock.patch.object(gui, "DATA_DIR", str(data_dir)), \
                    mock.patch.object(gui, "COOKIE_DIR", str(cookie_dir)), \
                    mock.patch.object(gui, "STATE_FILE", str(state)), \
                    mock.patch.object(gui, "LEGACY_STATE_FILE", str(legacy)), \
                    mock.patch.object(gui, "VERSION_FILE", str(version)):
                result = gui.ensure_data_dir()
                again = gui.ensure_data_dir()
            self.assertEqual(result, str(data_dir))
            self.assertEqual(again, str(data_dir))
            self.assertTrue(data_dir.is_dir())
            self.assertTrue(cookie_dir.is_dir())
            self.assertTrue((data_dir / "bin").is_dir())
            self.assertEqual(
                json.loads(state.read_text(encoding="utf-8"))["settings"]["workers"],
                19,
            )
            info = json.loads(version.read_text(encoding="utf-8"))
            self.assertEqual(info["name"], gui.APP_TITLE)
            self.assertEqual(info["version"], gui.APP_VERSION)
            self.assertIn("python", info)
            self.assertIn("platform", info)

            root2 = root / "second"
            data_dir2 = root2 / "CrawlerTool_Data"
            state2 = data_dir2 / ".crawler_gui_state_v2.json"
            version2 = data_dir2 / "version.json"
            cookie_dir2 = data_dir2 / "cookies"
            with mock.patch.object(gui, "DATA_DIR", str(data_dir2)), \
                    mock.patch.object(gui, "COOKIE_DIR", str(cookie_dir2)), \
                    mock.patch.object(gui, "STATE_FILE", str(state2)), \
                    mock.patch.object(gui, "LEGACY_STATE_FILE", str(root2 / "missing")), \
                    mock.patch.object(gui, "VERSION_FILE", str(version2)):
                gui.ensure_data_dir()
            self.assertTrue(cookie_dir2.is_dir())
            data = json.loads(state2.read_text(encoding="utf-8"))
            self.assertEqual(data["settings"]["workers"], gui.DEFAULT_SETTINGS["workers"])
            self.assertIn("cookie_profiles", data["settings"])

    def test_gui_startup_migrates_cookie_files_into_cookies_folder(self):
        gui = self.gui
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "CrawlerTool_Data"
            cookie_dir = data_dir / "cookies"
            legacy = root / ".crawler_gui_state_v2.json"
            state = data_dir / ".crawler_gui_state_v2.json"
            version = data_dir / "version.json"
            external_dir = root / "external"
            external_dir.mkdir()
            external = external_dir / "douyin_cookies.json"
            external.write_text(
                json.dumps([{"name": "sid", "value": "1", "domain": ".douyin.com"}]),
                encoding="utf-8",
            )
            legacy.write_text(
                json.dumps(
                    {
                        "settings": {
                            "cookie": "a=1",
                            "cookie_file": str(external),
                            "cookie_profiles": {
                                "general": {
                                    "cookie": "a=1",
                                    "cookie_file": "",
                                    "cookies_from_browser": "",
                                },
                                "douyin": {
                                    "cookie": "",
                                    "cookie_file": str(external),
                                    "cookies_from_browser": "",
                                },
                            },
                        }
                    }
                ),
                encoding="utf-8",
            )
            with mock.patch.object(gui, "DATA_DIR", str(data_dir)), \
                    mock.patch.object(gui, "COOKIE_DIR", str(cookie_dir)), \
                    mock.patch.object(gui, "STATE_FILE", str(state)), \
                    mock.patch.object(gui, "LEGACY_STATE_FILE", str(legacy)), \
                    mock.patch.object(gui, "VERSION_FILE", str(version)):
                gui.ensure_data_dir()
                gui.ensure_data_dir()
            copied = cookie_dir / external.name
            self.assertTrue(copied.is_file())
            self.assertEqual(copied.read_bytes(), external.read_bytes())
            self.assertEqual(list(cookie_dir.iterdir()), [copied])
            saved = json.loads(state.read_text(encoding="utf-8"))["settings"]
            self.assertEqual(saved["cookie_file"], str(copied))
            self.assertEqual(saved["cookie"], "a=1")
            self.assertEqual(
                saved["cookie_profiles"]["douyin"]["cookie_file"], str(copied)
            )
            self.assertEqual(saved["cookie_profiles"]["general"]["cookie"], "a=1")

    def test_gui_main_creates_startup_data_before_window(self):
        gui = self.gui

        class FakeApp:
            @staticmethod
            def instance():
                return FakeApp()

            def exec(self):
                return 7

        with mock.patch.object(gui, "ensure_data_dir") as ensure, \
                mock.patch.object(gui, "QApplication", FakeApp), \
                mock.patch.object(gui, "CrawlerWindow") as window_cls:
            self.assertEqual(gui.main(), 7)
        ensure.assert_called_once_with()
        window_cls.assert_called_once_with()
        window_cls.return_value.show.assert_called_once_with()

    def test_gui_main_schedules_update_check_for_real_qapplication(self):
        gui = self.gui

        class FakeApplication:
            @staticmethod
            def instance():
                return FakeApplication()

            def exec(self):
                return 5

        with mock.patch.object(gui, "ensure_data_dir"), \
                mock.patch.object(
                    gui.QtWidgets, "QApplication", FakeApplication
                ), \
                mock.patch.object(gui, "QApplication", FakeApplication), \
                mock.patch.object(gui, "CrawlerWindow") as window_cls, \
                mock.patch.object(gui, "QTimer") as timer, \
                mock.patch.object(gui, "_start_gui_update_check") as start:
            self.assertEqual(gui.main(), 5)
            window_cls.assert_called_once_with()
            window_cls.return_value.show.assert_called_once_with()
            timer.singleShot.assert_called_once()
            delay, callback = timer.singleShot.call_args.args
            self.assertEqual(delay, 0)
            callback()
            start.assert_called_once_with(window_cls.return_value)

    def test_gui_startup_update_check_respects_env_and_starts(self):
        gui = self.gui
        window = mock.Mock()
        with mock.patch.dict(
            os.environ, {"CRAWLER_NO_UPDATE_CHECK": "1"}
        ), mock.patch.object(gui, "_UpdateManager") as manager_cls:
            self.assertIsNone(gui._start_gui_update_check(window))
        manager_cls.assert_not_called()

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CRAWLER_NO_UPDATE_CHECK", None)
            manager = mock.Mock()
            with mock.patch.object(
                gui, "_UpdateManager", return_value=manager
            ) as manager_cls:
                result = gui._start_gui_update_check(window)
        self.assertIs(result, manager)
        manager_cls.assert_called_once_with(window)
        manager.start.assert_called_once_with()
        self.assertIs(window._update_manager, manager)

    def test_gui_update_manager_prompts_and_downloads_on_confirmation(self):
        gui = self.gui
        updates = [
            {
                "name": "yt-dlp",
                "current": "2026.12.06",
                "latest": "2026.12.12",
            }
        ]
        fake = mock.Mock()
        fake.format_update_prompt.return_value = (
            "发现新版本：\n  yt-dlp: 2026.12.06 → 2026.12.12"
        )
        window = mock.Mock()
        window.status_label = mock.Mock()
        manager = gui._UpdateManager()
        manager._parent_window = window
        message_box = mock.Mock()
        message_box.StandardButton.Yes = 1
        message_box.StandardButton.No = 0
        message_box.question.return_value = 0
        with mock.patch.object(gui, "_load_updater", return_value=fake), \
                mock.patch.object(gui, "QMessageBox", message_box), \
                mock.patch.object(gui.threading, "Thread") as thread_cls:
            manager._on_check_finished(updates)
            message_box.question.assert_called_once()
            args = message_box.question.call_args.args
            self.assertIs(args[0], window)
            self.assertEqual(args[1], "发现新版本")
            self.assertIn("是否下载更新到 CrawlerTool_Data/bin", args[2])
            self.assertIn("2026.12.12", args[2])
            self.assertEqual(args[3], 1)
            self.assertEqual(args[4], 0)
            thread_cls.assert_not_called()
            message_box.question.return_value = 1
            manager._on_check_finished(updates)
            thread_cls.assert_called_once()
            kwargs = thread_cls.call_args.kwargs
            self.assertEqual(kwargs["target"], manager._download_worker)
            self.assertEqual(kwargs["args"], (updates,))
            self.assertTrue(kwargs["daemon"])
            thread_cls.return_value.start.assert_called_once_with()
        window.status_label.setText.assert_called_once_with("正在下载更新…")
        message_box.question.reset_mock()
        with mock.patch.object(gui, "_load_updater", return_value=fake), \
                mock.patch.object(gui, "QMessageBox", message_box), \
                mock.patch.object(gui.threading, "Thread") as thread_cls:
            manager._on_check_finished([])
            message_box.question.assert_not_called()
            thread_cls.assert_not_called()

    def test_gui_update_manager_downloads_and_reports(self):
        gui = self.gui
        updates = [
            {"name": "yt-dlp", "latest": "2026.12.12"},
            {"name": "ffprobe", "latest": "9.1"},
        ]
        results = [
            {
                "ok": True,
                "name": "yt-dlp",
                "path": "x",
                "message": "已更新 yt-dlp",
            },
            {
                "ok": False,
                "name": "ffprobe",
                "path": "y",
                "message": "下载失败",
            },
        ]
        fake = mock.Mock()
        fake.download_update.side_effect = results
        fake.format_download_result.side_effect = (
            lambda result: f"[更新] {result['message']}"
        )
        window = mock.Mock()
        window.status_label = mock.Mock()
        manager = gui._UpdateManager()
        manager._parent_window = window
        seen = []
        manager.downloadFinished.connect(seen.append)
        message_box = mock.Mock()
        with mock.patch.object(gui, "_load_updater", return_value=fake), \
                mock.patch.object(gui, "QMessageBox", message_box):
            manager._download_worker(updates)
            self.assertEqual(seen, [results])
            self.assertEqual(
                fake.download_update.call_args_list,
                [mock.call(updates[0]), mock.call(updates[1])],
            )
            message_box.information.assert_called_once()
            args = message_box.information.call_args.args
            self.assertIs(args[0], window)
            self.assertEqual(args[1], "更新提示")
            self.assertIn("[更新] 已更新 yt-dlp", args[2])
            self.assertIn("[更新] 下载失败", args[2])
            window.status_label.setText.assert_called_once_with("更新完成")
            message_box.information.reset_mock()
            window.status_label.setText.reset_mock()
            manager._on_download_finished(
                [{"ok": False, "name": "ffprobe", "message": "again"}]
            )
            message_box.information.assert_called_once()
            self.assertEqual(message_box.information.call_args.args[2], "[更新] again")
            window.status_label.setText.assert_called_once_with("更新失败")

    def test_url_input_enter_submits_and_shift_enter_keeps_newline(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest

        edit = self.gui.UrlInput()
        emitted = []
        edit.submitRequested.connect(lambda: emitted.append(True))
        edit.show()
        self.app.processEvents()
        try:
            QTest.keyClick(edit, Qt.Key.Key_Return)
            self.assertEqual(len(emitted), 1)
            QTest.keyClick(edit, Qt.Key.Key_Return, Qt.KeyboardModifier.ShiftModifier)
            self.assertEqual(len(emitted), 1)
        finally:
            edit.close()
            self.app.processEvents()

    def test_window_settings_theme_animation_state_and_command(self):
        gui = self.gui
        app = self.app
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            with mock.patch.object(gui, "STATE_FILE", str(state)), \
                    mock.patch.object(gui, "HERE", tmp):
                win = gui.CrawlerWindow()
                try:
                    win.show()
                    app.processEvents()
                    self.assertTrue(
                        bool(win.windowFlags() & gui.Qt.WindowType.FramelessWindowHint)
                    )
                    self.assertTrue(win.title_bar.isVisible())
                    self.assertTrue(win.min_btn.isVisible())
                    self.assertTrue(win.max_btn.isVisible())
                    self.assertTrue(win.close_btn.isVisible())
                    self.assertEqual(win.nav.count(), 4)
                    self.assertEqual(win.detail_stack.count(), 4)
                    self.assertIn("爬取", win.nav.item(0).text())
                    self.assertIn("搜索", win.nav.item(1).text())
                    self.assertIn("视频", win.nav.item(2).text())
                    self.assertIn("设置", win.nav.item(3).text())
                    win.url_input.setPlainText(
                        "https://example.com/a\nhttps://example.com/b"
                    )
                    win.output_edit.setText(str(Path(tmp) / "out"))
                    win.workers_spin.setValue(16)
                    win.parts_spin.setValue(6)
                    win.proxy_edit.setText("http://127.0.0.1:7890")
                    win.cookie_edit.setPlainText("a=1; b=2")
                    win.image_format_combo.setCurrentIndex(
                        win.image_format_combo.findData("png")
                    )
                    win.video_format_combo.setCurrentIndex(
                        win.video_format_combo.findData("mkv")
                    )
                    win.theme_combo.setCurrentIndex(
                        win.theme_combo.findData("white")
                    )
                    app.processEvents()
                    self.assertEqual(win._current_theme, "white")
                    self.assertIn("#f8fafc", app.styleSheet())
                    settings = win.collect_settings()
                    self.assertEqual(settings["workers"], 16)
                    self.assertEqual(settings["theme"], "white")
                    cli_args = win.build_cli_args(["https://example.com/a"])
                    self.assertEqual(cli_args[0], "auto")
                    for token in (
                        "https://example.com/a",
                        "-n",
                        "16",
                        "--parts",
                        "6",
                        "--proxy",
                        "http://127.0.0.1:7890",
                        "--cookie",
                        "a=1; b=2",
                        "-o",
                        str(Path(tmp) / "out"),
                        "--image-format",
                        "png",
                        "--video-format",
                        "mkv",
                    ):
                        self.assertIn(token, cli_args)
                    command = win.build_command(["https://example.com/a"])
                    self.assertIn("auto", command)
                    self.assertIn("https://example.com/a", command)
                    win._validate_cookie()
                    self.assertIn("2", win.cookie_status_label.text())
                    win._on_worker_output(
                        "10% start\n45% downloading\r100% done\n"
                    )
                    self.assertEqual(win.progress_bar.value(), 100)
                    self.assertIn("done", win.log_view.toPlainText())
                    win.nav.setCurrentRow(3)
                    app.processEvents()
                    self.assertEqual(win.detail_stack.currentIndex(), 3)
                    self.assertIsNotNone(win._page_animation)
                    win._save_settings()
                    self.assertTrue(state.is_file())
                    saved = json.loads(state.read_text(encoding="utf-8"))
                    self.assertEqual(saved["settings"]["workers"], 16)
                    self.assertEqual(saved["settings"]["theme"], "white")
                    win.nav.setCurrentRow(0)
                    app.processEvents()
                finally:
                    win.close()
                    app.processEvents()
                win2 = gui.CrawlerWindow()
                try:
                    self.assertEqual(win2.workers_spin.value(), 16)
                    self.assertEqual(win2.theme_combo.currentData(), "white")
                    self.assertEqual(win2.cookie_edit.toPlainText(), "a=1; b=2")
                    self.assertEqual(
                        win2.output_edit.text(), str(Path(tmp) / "out")
                    )
                finally:
                    win2.close()
                    app.processEvents()

    def test_cookie_multi_import_site_selection_and_cli_profiles(self):
        gui = self.gui
        app = self.app
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "CrawlerTool_Data"
            cookie_dir = data_dir / "cookies"
            state = data_dir / ".crawler_gui_state_v2.json"
            dy = root / "cookies_douyin.json"
            dy.write_text(
                json.dumps([{"name": "sid", "value": "1", "domain": ".douyin.com"}]),
                encoding="utf-8",
            )
            bili = root / "bilibili_cookies.txt"
            bili.write_text(
                "# Netscape HTTP Cookie File\n"
                ".bilibili.com\tTRUE\t/\tFALSE\t0\tSESSDATA\tabc\n",
                encoding="utf-8",
            )
            qq = root / "qq_music.json"
            qq.write_text(
                json.dumps([{"name": "uin", "value": "1", "domain": ".y.qq.com"}]),
                encoding="utf-8",
            )
            dy_saved = cookie_dir / dy.name
            bili_saved = cookie_dir / bili.name
            qq_saved = cookie_dir / qq.name
            with mock.patch.object(gui, "DATA_DIR", str(data_dir)), \
                    mock.patch.object(gui, "COOKIE_DIR", str(cookie_dir)), \
                    mock.patch.object(gui, "STATE_FILE", str(state)), \
                    mock.patch.object(gui, "HERE", tmp):
                win = gui.CrawlerWindow()
                try:
                    self.assertEqual(win.cookie_site_combo.count(), 7)
                    self.assertEqual(win.cookie_site_combo.currentData(), "general")
                    with mock.patch.object(
                        gui.QFileDialog,
                        "getOpenFileNames",
                        return_value=([str(dy), str(bili), str(qq)], ""),
                    ):
                        win._import_cookie_files()
                    self.assertEqual(win.cookie_profile_list.count(), 3)
                    self.assertEqual(win._cookie_site, "douyin")
                    self.assertEqual(win.cookie_file_edit.text(), str(dy_saved))
                    self.assertEqual(dy_saved.read_bytes(), dy.read_bytes())
                    self.assertEqual(bili_saved.read_bytes(), bili.read_bytes())
                    self.assertEqual(qq_saved.read_bytes(), qq.read_bytes())
                    self.assertTrue(dy.exists() and bili.exists() and qq.exists())
                    self.assertIn(
                        "douyin.json",
                        win.cookie_profile_list.item(0).text(),
                    )
                    self.assertIn("抖音", win.cookie_status_label.text())
                    win._select_cookie_site("bilibili")
                    self.assertEqual(win.cookie_file_edit.text(), str(bili_saved))
                    self.assertIn("哔哩哔哩", win.cookie_status_label.text())
                    win.cookie_edit.setPlainText("SESSDATA=typed")
                    win._select_cookie_site("qq")
                    self.assertEqual(win.cookie_file_edit.text(), str(qq_saved))
                    self.assertIn("QQ 音乐", win.cookie_status_label.text())
                    win._select_cookie_site("bilibili")
                    self.assertEqual(win.cookie_edit.toPlainText(), "SESSDATA=typed")
                    self.assertEqual(win.cookie_file_edit.text(), str(bili_saved))
                    args = win.build_cli_args(["https://www.douyin.com/video/1"])
                    for token in (
                        "--cookie-profile-file",
                        f"douyin={dy_saved}",
                        "--cookie-profile",
                        "bilibili=SESSDATA=typed",
                        "--cookie-profile-file",
                        f"bilibili={bili_saved}",
                        "--cookie-profile-file",
                        f"qq={qq_saved}",
                    ):
                        self.assertIn(token, args)
                    search_args = win.build_search_cli_args("猫", "all", "all")
                    self.assertIn(f"bilibili={bili_saved}", search_args)
                    self.assertIn(f"qq={qq_saved}", search_args)
                    win._save_settings()
                    saved = json.loads(state.read_text(encoding="utf-8"))["settings"]
                    self.assertEqual(saved["cookie_site"], "bilibili")
                    self.assertEqual(
                        saved["cookie_profiles"]["bilibili"]["cookie"],
                        "SESSDATA=typed",
                    )
                    self.assertEqual(
                        saved["cookie_profiles"]["douyin"]["cookie_file"],
                        str(dy_saved),
                    )
                finally:
                    win.close()
                    app.processEvents()
                win2 = gui.CrawlerWindow()
                try:
                    self.assertEqual(win2._cookie_site, "bilibili")
                    self.assertEqual(win2.cookie_edit.toPlainText(), "SESSDATA=typed")
                    self.assertEqual(win2.cookie_profile_list.count(), 3)
                    win2._select_cookie_site("qq")
                    win2._clear_cookie()
                    self.assertNotIn("qq", win2._cookie_profiles)
                    self.assertIn("bilibili", win2._cookie_profiles)
                    self.assertEqual(win2.cookie_profile_list.count(), 2)
                finally:
                    win2.close()
                    app.processEvents()

    def test_cookie_files_copy_to_data_cookies_with_unique_names(self):
        gui = self.gui
        app = self.app
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_dir = root / "CrawlerTool_Data"
            cookie_dir = data_dir / "cookies"
            state = data_dir / ".crawler_gui_state_v2.json"
            src_a = root / "a" / "cookies.txt"
            src_b = root / "b" / "cookies.txt"
            src_q = root / "manual" / "qq_music.json"
            src_a.parent.mkdir()
            src_b.parent.mkdir()
            src_q.parent.mkdir()
            raw_a = (
                "# Netscape HTTP Cookie File\n"
                ".douyin.com\tTRUE\t/\tFALSE\t0\tsid\t1\n"
            )
            raw_b = (
                "# Netscape HTTP Cookie File\n"
                ".bilibili.com\tTRUE\t/\tFALSE\t0\tSESSDATA\t2\n"
            )
            src_a.write_text(raw_a, encoding="utf-8")
            src_b.write_text(raw_b, encoding="utf-8")
            src_q.write_text(
                json.dumps([{"name": "uin", "value": "9", "domain": ".y.qq.com"}]),
                encoding="utf-8",
            )
            with mock.patch.object(gui, "DATA_DIR", str(data_dir)), \
                    mock.patch.object(gui, "COOKIE_DIR", str(cookie_dir)), \
                    mock.patch.object(gui, "STATE_FILE", str(state)), \
                    mock.patch.object(gui, "HERE", tmp):
                win = gui.CrawlerWindow()
                try:
                    with mock.patch.object(
                        gui.QFileDialog,
                        "getOpenFileName",
                        return_value=(str(src_a), ""),
                    ):
                        win._pick_cookie_file()
                    first = cookie_dir / src_a.name
                    self.assertEqual(win._cookie_site, "douyin")
                    self.assertEqual(win.cookie_file_edit.text(), str(first))
                    self.assertEqual(first.read_text(encoding="utf-8"), raw_a)
                    win._select_cookie_site("general")
                    with mock.patch.object(
                        gui.QFileDialog,
                        "getOpenFileName",
                        return_value=(str(src_b), ""),
                    ):
                        win._pick_cookie_file()
                    second = cookie_dir / f"{src_b.stem}_1{src_b.suffix}"
                    self.assertEqual(win._cookie_site, "bilibili")
                    self.assertEqual(win.cookie_file_edit.text(), str(second))
                    self.assertEqual(second.read_text(encoding="utf-8"), raw_b)
                    dup_dir = root / "dup"
                    dup_dir.mkdir()
                    dup = dup_dir / src_a.name
                    dup.write_text(raw_a, encoding="utf-8")
                    self.assertEqual(gui._copy_cookie_file(str(dup)), str(first))
                    win._select_cookie_site("qq")
                    win.cookie_file_edit.setText(str(src_q))
                    win._save_settings()
                    manual = cookie_dir / src_q.name
                    self.assertEqual(win.cookie_file_edit.text(), str(manual))
                    self.assertEqual(manual.read_bytes(), src_q.read_bytes())
                    saved = json.loads(state.read_text(encoding="utf-8"))["settings"]
                    self.assertEqual(
                        saved["cookie_profiles"]["qq"]["cookie_file"], str(manual)
                    )
                    self.assertEqual(saved["cookie_file"], str(manual))
                    self.assertEqual(
                        sorted(p.name for p in cookie_dir.iterdir()),
                        sorted(["cookies.txt", "cookies_1.txt", "qq_music.json"]),
                    )
                finally:
                    win.close()
                    app.processEvents()

    def test_crawl_output_path_and_theme_matched_list_style(self):
        gui = self.gui
        app = self.app
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            with mock.patch.object(gui, "STATE_FILE", str(state)), \
                    mock.patch.object(gui, "HERE", tmp):
                win = gui.CrawlerWindow()
                try:
                    crawl_page = win.detail_stack.widget(0)
                    settings_page = win.detail_stack.widget(3)
                    self.assertTrue(crawl_page.isAncestorOf(win.output_edit))
                    self.assertFalse(settings_page.isAncestorOf(win.output_edit))
                    self.assertTrue(crawl_page.isAncestorOf(win.open_out_btn))
                    dark = gui.build_stylesheet("dark")
                    self.assertIn(
                        "QListWidget#videoList, QListWidget#cookieProfileList {",
                        dark,
                    )
                    self.assertIn("QListWidget#cookieProfileList::item", dark)
                    self.assertNotIn("@@", dark)
                finally:
                    win.close()
                    app.processEvents()

    def test_douyin_homepage_picker_selects_and_downloads_checked_videos(self):
        from PyQt6.QtCore import Qt

        gui = self.gui
        app = self.app
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            with mock.patch.object(gui, "STATE_FILE", str(state)), \
                    mock.patch.object(gui, "HERE", tmp):
                win = gui.CrawlerWindow()
                try:
                    win.show()
                    app.processEvents()
                    homepage = "https://www.douyin.com/user/MS4wLjABAAAA_test"
                    self.assertEqual(
                        gui.douyin_homepage_sec_uid(homepage),
                        "MS4wLjABAAAA_test",
                    )
                    self.assertIsNone(
                        gui.douyin_homepage_sec_uid("https://example.com/user/x")
                    )
                    listing = (
                        "       [分析] https://www.douyin.com/user/MS4wLjABAAAA_test\n"
                        "       [抖音] 共 3 个作品\n"
                        "       001. 作品一  (111)\n"
                        "       002. 作品二  (222)\n"
                        "       003. 作品三  (333)\n"
                        "       [dry-run] 仅分析, 不下载。\n"
                    )
                    self.assertEqual(
                        gui.parse_douyin_list_output(listing),
                        [
                            {"aweme_id": "111", "title": "作品一"},
                            {"aweme_id": "222", "title": "作品二"},
                            {"aweme_id": "333", "title": "作品三"},
                        ],
                    )
                    win.url_input.setPlainText(homepage)
                    listed = {}

                    def fake_list_launch(cli_args, mode, status):
                        listed["args"] = list(cli_args)
                        listed["mode"] = mode
                        win._active_mode = "list"
                        win._worker_output_chunks = []
                        win._on_worker_output(listing)
                        win._on_worker_finished(0, False)

                    with mock.patch.object(
                        win, "_launch_worker", side_effect=fake_list_launch
                    ) as launch:
                        win._start_crawl()
                    launch.assert_called_once()
                    self.assertEqual(listed["mode"], "list")
                    self.assertIn(homepage, listed["args"])
                    self.assertIn("--dry-run", listed["args"])
                    self.assertNotIn("--douyin-ids", listed["args"])
                    self.assertFalse(win.picker_card.isHidden())
                    self.assertEqual(win.video_list.count(), 3)
                    self.assertEqual(win.picker_count_label.text(), "已选 3 / 3")
                    self.assertTrue(win.download_selected_btn.isEnabled())
                    win.select_no_videos()
                    self.assertEqual(win.picker_count_label.text(), "已选 0 / 3")
                    self.assertFalse(win.download_selected_btn.isEnabled())
                    win.video_list.item(0).setCheckState(Qt.CheckState.Checked)
                    win.video_list.item(2).setCheckState(Qt.CheckState.Checked)
                    self.assertEqual(win.picker_count_label.text(), "已选 2 / 3")
                    selected = {}
                    with mock.patch.object(
                        win,
                        "_launch_worker",
                        side_effect=lambda cli_args, mode, status: selected.update(
                            args=list(cli_args), mode=mode, status=status
                        ),
                    ) as download_launch:
                        win._start_selected_download()
                    download_launch.assert_called_once()
                    self.assertEqual(selected["mode"], "download")
                    self.assertIn(homepage, selected["args"])
                    index = selected["args"].index("--douyin-ids")
                    self.assertEqual(selected["args"][index + 1], "111,333")
                    self.assertNotIn("--dry-run", selected["args"])
                    win.select_all_videos()
                    self.assertEqual(win.picker_count_label.text(), "已选 3 / 3")
                    win.url_input.setPlainText(homepage + "\n")
                    app.processEvents()
                    self.assertTrue(win.picker_card.isHidden())
                    self.assertEqual(win.video_list.count(), 0)
                    normal = {}
                    win.url_input.setPlainText("https://example.com/video")
                    with mock.patch.object(
                        win,
                        "_launch_worker",
                        side_effect=lambda cli_args, mode, status: normal.update(
                            args=list(cli_args), mode=mode
                        ),
                    ):
                        win._start_crawl()
                    self.assertEqual(normal["mode"], "download")
                    self.assertNotIn("--dry-run", normal["args"])
                finally:
                    win.close()
                    app.processEvents()

    def test_bilibili_collection_picker_selects_and_downloads_checked_videos(self):
        from PyQt6.QtCore import Qt

        gui = self.gui
        app = self.app
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            with mock.patch.object(gui, "STATE_FILE", str(state)), \
                    mock.patch.object(gui, "HERE", tmp):
                win = gui.CrawlerWindow()
                try:
                    win.show()
                    app.processEvents()
                    homepage = (
                        "https://space.bilibili.com/123/channel/collectiondetail?sid=456"
                    )
                    self.assertEqual(
                        gui.bilibili_picker_url(homepage), homepage
                    )
                    self.assertEqual(
                        gui.bilibili_picker_url(
                            "https://www.bilibili.com/video/BV1EVC7zzEFw"
                        ),
                        "https://www.bilibili.com/video/BV1EVC7zzEFw",
                    )
                    self.assertIsNone(
                        gui.bilibili_picker_url("https://example.com/video/BV1EVC7zzEFw")
                    )
                    listing = (
                        "       [bilibili] 合集「合集名」共 3 个视频\n"
                        "         01. 第一集  https://www.bilibili.com/video/BV1YBwpzkERw\n"
                        "         02. 第二集  https://www.bilibili.com/video/BV1nrCizAE1Z\n"
                        "         03. 第三集  https://www.bilibili.com/video/BV1EVC7zzEFw\n"
                        "       [dry-run] 仅分析, 不下载。\n"
                    )
                    self.assertEqual(
                        gui.parse_bilibili_list_output(listing),
                        [
                            {
                                "index": 1,
                                "bvid": "BV1YBwpzkERw",
                                "page": 1,
                                "title": "第一集",
                                "url": "https://www.bilibili.com/video/BV1YBwpzkERw",
                            },
                            {
                                "index": 2,
                                "bvid": "BV1nrCizAE1Z",
                                "page": 1,
                                "title": "第二集",
                                "url": "https://www.bilibili.com/video/BV1nrCizAE1Z",
                            },
                            {
                                "index": 3,
                                "bvid": "BV1EVC7zzEFw",
                                "page": 1,
                                "title": "第三集",
                                "url": "https://www.bilibili.com/video/BV1EVC7zzEFw",
                            },
                        ],
                    )
                    win.url_input.setPlainText(homepage)
                    listed = {}

                    def fake_list_launch(cli_args, mode, status):
                        listed["args"] = list(cli_args)
                        listed["mode"] = mode
                        win._active_mode = "list"
                        win._worker_output_chunks = []
                        win._on_worker_output(listing)
                        win._on_worker_finished(0, False)

                    with mock.patch.object(
                        win, "_launch_worker", side_effect=fake_list_launch
                    ) as launch:
                        win._start_crawl()
                    launch.assert_called_once()
                    self.assertEqual(listed["mode"], "list")
                    self.assertIn(homepage, listed["args"])
                    self.assertIn("--collection", listed["args"])
                    self.assertIn("--dry-run", listed["args"])
                    self.assertNotIn("--bilibili-picks", listed["args"])
                    self.assertFalse(win.picker_card.isHidden())
                    self.assertEqual(win.video_list.count(), 3)
                    self.assertEqual(win.picker_count_label.text(), "已选 3 / 3")
                    self.assertTrue(win.download_selected_btn.isEnabled())
                    win.select_no_videos()
                    self.assertEqual(win.picker_count_label.text(), "已选 0 / 3")
                    self.assertFalse(win.download_selected_btn.isEnabled())
                    win.video_list.item(0).setCheckState(Qt.CheckState.Checked)
                    win.video_list.item(2).setCheckState(Qt.CheckState.Checked)
                    self.assertEqual(win.picker_count_label.text(), "已选 2 / 3")
                    selected = {}
                    with mock.patch.object(
                        win,
                        "_launch_worker",
                        side_effect=lambda cli_args, mode, status: selected.update(
                            args=list(cli_args), mode=mode, status=status
                        ),
                    ) as download_launch:
                        win._start_selected_download()
                    download_launch.assert_called_once()
                    self.assertEqual(selected["mode"], "download")
                    self.assertIn(homepage, selected["args"])
                    self.assertIn("--collection", selected["args"])
                    index = selected["args"].index("--bilibili-picks")
                    self.assertEqual(
                        selected["args"][index + 1],
                        "https://www.bilibili.com/video/BV1YBwpzkERw,"
                        "https://www.bilibili.com/video/BV1EVC7zzEFw",
                    )
                    self.assertNotIn("--dry-run", selected["args"])
                    win.select_all_videos()
                    self.assertEqual(win.picker_count_label.text(), "已选 3 / 3")
                    win.url_input.setPlainText(homepage + "\n")
                    app.processEvents()
                    self.assertTrue(win.picker_card.isHidden())
                    self.assertEqual(win.video_list.count(), 0)
                finally:
                    win.close()
                    app.processEvents()

    def test_log_toggle_hides_and_filters_progress_noise(self):
        gui = self.gui
        app = self.app
        noise = (
            "[进度] 45%\n[下载 003/010] 测试视频\r"
            "25%|##        | 2/4 [00:01<00:02, 1.5it/s]\n"
            "[download]  12.3% of 10.00MiB at 1.00MiB/s\n正常日志\n"
        )
        cleaned = gui.filter_worker_log(noise)
        self.assertIn("正常日志", cleaned)
        self.assertIn("测试视频", cleaned)
        self.assertNotIn("[进度]", cleaned)
        self.assertNotIn("it/s", cleaned)
        self.assertNotIn("[download]", cleaned)
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            with mock.patch.object(gui, "STATE_FILE", str(state)), \
                    mock.patch.object(gui, "HERE", tmp):
                win = gui.CrawlerWindow()
                try:
                    win.show()
                    app.processEvents()
                    self.assertEqual(win.toggle_log_btn.text(), "隐藏日志")
                    win.toggle_log_btn.click()
                    app.processEvents()
                    self.assertFalse(win._log_visible)
                    self.assertTrue(win.log_view.isHidden())
                    self.assertEqual(win.toggle_log_btn.text(), "显示日志")
                    win._on_worker_output(noise)
                    self.assertEqual(win.progress_bar.value(), 45)
                    self.assertIn("测试视频", win.status_label.text())
                    self.assertEqual(win.log_view.toPlainText(), "")
                    win._on_worker_output("100% done\n")
                    self.assertEqual(win.progress_bar.value(), 100)
                    self.assertEqual(win.log_view.toPlainText(), "")
                    win.toggle_log_btn.click()
                    app.processEvents()
                    self.assertTrue(win._log_visible)
                    self.assertFalse(win.log_view.isHidden())
                    self.assertEqual(win.toggle_log_btn.text(), "隐藏日志")
                    text = win.log_view.toPlainText()
                    self.assertIn("正常日志", text)
                    self.assertIn("测试视频", text)
                    self.assertNotIn("[进度]", text)
                    self.assertNotIn("it/s", text)
                    win.toggle_log_btn.click()
                    win.append_log("隐藏日志内容")
                    win.clear_log()
                    win.toggle_log_btn.click()
                    app.processEvents()
                    self.assertNotIn("隐藏日志内容", win.log_view.toPlainText())
                finally:
                    win.close()
                    app.processEvents()

    def test_progress_flag_builds_callback_and_throttled_log(self):
        args = cli_mod.build_parser().parse_args(
            ["auto", "https://example.com/a", "--progress"]
        )
        self.assertTrue(args.progress)
        opts = core_mod.DownloadOptions.from_args(args)
        self.assertTrue(callable(opts.progress))
        logs = []
        with mock.patch.object(core_mod, "log", logs.append):
            opts.progress(10.0)
            opts.progress(12.0)
            opts.progress(40.0)
        self.assertTrue(logs)
        self.assertTrue(all(line.startswith("[进度] ") for line in logs), logs)
        self.assertTrue(any("40%" in line for line in logs), logs)

    def test_worker_log_removes_blank_lines_and_reports_failure(self):
        gui = self.gui
        app = self.app
        cleaned = gui.filter_worker_log(
            "\n[进度] 10%\n\n[下载 001/002] 标题\r\n\r\n"
            "50%|#####     | 1/2\r\n[download]  30.0% of 1MiB\n\n正常日志\n\n"
        )
        self.assertIn("正常日志", cleaned)
        self.assertIn("标题", cleaned)
        self.assertNotIn("\n\n", cleaned)
        self.assertFalse(cleaned.startswith("\n"))
        self.assertTrue(cleaned.endswith("\n"))
        self.assertTrue(gui.output_indicates_failure("[错误] 处理失败: x"))
        self.assertTrue(
            gui.output_indicates_failure("[bilibili] 合集下载完成: 成功 1, 失败 1")
        )
        self.assertTrue(
            gui.output_indicates_failure("[抖音] 主页下载完成: 成功 1/2")
        )
        self.assertFalse(
            gui.output_indicates_failure("[bilibili] 收藏夹下载完成: 成功 2, 失败 0")
        )
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            with mock.patch.object(gui, "STATE_FILE", str(state)), \
                    mock.patch.object(gui, "HERE", tmp):
                win = gui.CrawlerWindow()
                try:
                    win.show()
                    app.processEvents()
                    win._on_worker_output("\n\n[错误] 处理失败: boom\n\n")
                    win._on_worker_finished(0, False)
                    app.processEvents()
                    self.assertIn("失败", win.status_label.text())
                    self.assertNotIn("完成", win.status_label.text())
                    log_text = win.log_view.toPlainText()
                    self.assertIn("处理失败", log_text)
                    self.assertNotIn("\n\n", log_text)
                    self.assertFalse(log_text.startswith("\n"))
                    win._on_worker_output("步骤一\n\n\n步骤二\n")
                    self.assertNotIn("\n\n", win.log_view.toPlainText())
                finally:
                    win.close()
                    app.processEvents()

    def test_overlapping_download_tasks_run_and_finish_independently(self):
        gui = self.gui
        app = self.app
        from PyQt6.QtCore import QObject, pyqtSignal

        class FakeWorker(QObject):
            outputText = pyqtSignal(str)
            taskFinished = pyqtSignal(int, bool)
            instances = []

            def __init__(self, argv, cwd=None):
                super().__init__()
                self.argv = list(argv)
                self.cwd = cwd
                self._running = False
                self.stopped = False
                self.deleted = False
                FakeWorker.instances.append(self)

            def start(self):
                self._running = True

            def isRunning(self):
                return self._running

            def stop(self):
                self.stopped = True
                self._running = False
                self.taskFinished.emit(1, True)

            def deleteLater(self):
                self.deleted = True

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            with mock.patch.object(gui, "STATE_FILE", str(state)), \
                    mock.patch.object(gui, "HERE", tmp), \
                    mock.patch.object(gui, "CrawlWorker", FakeWorker):
                win = gui.CrawlerWindow()
                try:
                    win.show()
                    app.processEvents()
                    win.url_input.setPlainText("https://example.com/a")
                    win._launch_worker(["auto", "a"], "download", "任务一")
                    win.url_input.setPlainText("https://example.com/b")
                    win._launch_worker(["auto", "b"], "download", "任务二")
                    self.assertEqual(len(FakeWorker.instances), 2)
                    first, second = FakeWorker.instances
                    self.assertTrue(win.submit_btn.isEnabled())
                    self.assertTrue(win.stop_btn.isEnabled())
                    self.assertEqual(win.worker, second)
                    self.assertEqual(win.status_label.text(), "任务二")
                    first.outputText.emit("[进度] 30%\n[下载 001/002] 一号\n")
                    app.processEvents()
                    self.assertEqual(win.progress_bar.value(), 0)
                    self.assertEqual(win.status_label.text(), "任务二")
                    second.outputText.emit("[进度] 10%\n[下载 001/001] 二号\n")
                    app.processEvents()
                    self.assertEqual(win.progress_bar.value(), 10)
                    self.assertIn("二号", win.status_label.text())
                    first.outputText.emit("[进度] 80%\n")
                    app.processEvents()
                    self.assertEqual(win.progress_bar.value(), 10)
                    first.taskFinished.emit(0, False)
                    app.processEvents()
                    self.assertTrue(win._worker_running())
                    self.assertEqual(win.worker, second)
                    self.assertIn("二号", win.status_label.text())
                    self.assertTrue(first.deleted)
                    self.assertIn("成功", win.log_view.toPlainText())
                    second.taskFinished.emit(1, False)
                    app.processEvents()
                    self.assertFalse(win._worker_running())
                    self.assertIsNone(win.worker)
                    self.assertFalse(win.stop_btn.isEnabled())
                    self.assertIn("失败", win.status_label.text())
                    self.assertNotIn("完成", win.status_label.text())
                    self.assertTrue(second.deleted)
                    self.assertNotIn("\n\n", win.log_view.toPlainText())
                    FakeWorker.instances.clear()
                    win._launch_worker(["auto", "c"], "download", "任务三")
                    win._launch_worker(["auto", "d"], "download", "任务四")
                    third, fourth = FakeWorker.instances
                    win._stop_crawl()
                    app.processEvents()
                    self.assertTrue(third.stopped and fourth.stopped)
                    self.assertFalse(win._worker_running())
                    self.assertIn("已停止", win.status_label.text())
                finally:
                    win.close()
                    app.processEvents()

    def test_search_page_results_preview_download_and_worker(self):
        gui = self.gui
        app = self.app
        results = [
            {
                "source": "bilibili",
                "kind": "video",
                "title": "B站视频",
                "author": "UP",
                "url": "https://www.bilibili.com/video/BV1xx411c7mD",
                "duration": "03:20",
            },
            {
                "source": "bilibili",
                "kind": "image",
                "title": "B站图文",
                "author": "作者",
                "url": "https://www.bilibili.com/read/cv123",
                "image_urls": [
                    "https://i0.hdslb.com/1.jpg",
                    "https://i0.hdslb.com/2.jpg",
                ],
            },
            {
                "source": "douyin",
                "kind": "image",
                "title": "抖音图文",
                "author": "抖主",
                "url": "https://www.douyin.com/note/222",
                "image_urls": ["https://p3.douyinpic.com/1.webp"],
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            with mock.patch.object(gui, "STATE_FILE", str(state)), \
                    mock.patch.object(gui, "HERE", tmp):
                win = gui.CrawlerWindow()
                try:
                    win.show()
                    app.processEvents()
                    win.nav.setCurrentRow(1)
                    app.processEvents()
                    self.assertEqual(win.detail_stack.currentIndex(), 1)
                    self.assertEqual(win.search_result_list.count(), 0)
                    self.assertFalse(win.search_download_btn.isEnabled())
                    preview_requests = []
                    with mock.patch.object(
                        win,
                        "_load_preview_image",
                        side_effect=lambda url, source="": preview_requests.append(
                            (url, source)
                        ),
                    ):
                        win._populate_search_results(results)
                    app.processEvents()
                    self.assertEqual(preview_requests, [])
                    self.assertEqual(win.search_preview_title.text(), results[0]["title"])
                    self.assertIn(
                        "B站 · 视频", win.search_preview_meta.text()
                    )
                    self.assertEqual(win.search_result_list.count(), 3)
                    self.assertEqual(win.search_count_label.text(), "已选 3 / 3")
                    self.assertTrue(win.search_download_btn.isEnabled())
                    win.search_result_list.item(1).setCheckState(
                        gui.Qt.CheckState.Unchecked
                    )
                    app.processEvents()
                    self.assertEqual(win.search_count_label.text(), "已选 2 / 3")
                    with mock.patch.object(gui.webbrowser, "open") as opened:
                        previewed = win.preview_selected_search()
                    self.assertEqual(previewed, results[0]["url"])
                    opened.assert_called_once_with(results[0]["url"])
                    with mock.patch.object(gui.webbrowser, "open") as opened:
                        previewed = win._preview_search_item(
                            win.search_result_list.item(1)
                        )
                    self.assertEqual(previewed, results[1]["url"])
                    opened.assert_called_once_with(results[1]["url"])
                    with mock.patch.object(gui.webbrowser, "open") as opened:
                        previewed = win._preview_search_item(
                            {"title": "仅图片", "image_urls": ["https://i0.hdslb.com/x.jpg"]}
                        )
                    self.assertEqual(previewed, "https://i0.hdslb.com/x.jpg")
                    opened.assert_called_once_with("https://i0.hdslb.com/x.jpg")
                    win.select_all_search()
                    self.assertEqual(win.search_count_label.text(), "已选 3 / 3")
                    win.select_no_search()
                    self.assertEqual(win.search_count_label.text(), "已选 0 / 3")
                    self.assertFalse(win.search_download_btn.isEnabled())
                    win.select_all_search()
                    win.cookie_edit.setPlainText("sessionid=abc")
                    search_args = win.build_search_cli_args("猫", "bilibili", "video")
                    self.assertIn("search", search_args)
                    self.assertIn("猫", search_args)
                    self.assertIn("--json", search_args)
                    self.assertEqual(
                        search_args[search_args.index("--source") + 1], "bilibili"
                    )
                    self.assertEqual(
                        search_args[search_args.index("--kind") + 1], "video"
                    )
                    self.assertIn("--cookie", search_args)
                    captured = {}

                    def fake_launch(cli_args, mode, status):
                        captured["cli_args"] = list(cli_args)
                        captured["mode"] = mode
                        captured["status"] = status

                    with mock.patch.object(win, "_launch_worker", side_effect=fake_launch):
                        win._start_search_download()
                    self.assertEqual(captured["mode"], "download")
                    cli = captured["cli_args"]
                    self.assertIn(results[0]["url"], cli)
                    self.assertIn(results[1]["image_urls"][0], cli)
                    self.assertIn(results[1]["image_urls"][1], cli)
                    self.assertIn(results[2]["url"], cli)
                    self.assertNotIn(results[1]["url"], cli)
                    fake_worker = mock.MagicMock()
                    fake_worker.isRunning.return_value = False
                    with mock.patch.object(
                        gui, "CrawlWorker", return_value=fake_worker
                    ) as worker_cls:
                        win.search_input.setText("猫")
                        win._start_search()
                    self.assertTrue(worker_cls.called)
                    argv = worker_cls.call_args[0][0]
                    self.assertIn("search", argv)
                    self.assertIn("猫", argv)
                    self.assertIn("--json", argv)
                    fake_worker.outputText.connect.assert_called_once_with(
                        win._on_search_output
                    )
                    fake_worker.taskFinished.connect.assert_called_once_with(
                        win._on_search_finished
                    )
                    fake_worker.start.assert_called_once()
                    self.assertFalse(win.search_btn.isEnabled())
                    self.assertEqual(win.search_btn.text(), "搜索中…")
                    self.assertTrue(win.search_stop_btn.isEnabled())
                    self.assertFalse(win.search_clear_btn.isEnabled())
                    win._clear_search_results()
                    self.assertEqual(win.search_result_list.count(), 3)
                    marker = json.dumps(results[0], ensure_ascii=False)
                    win._on_search_output(
                        "[搜索摘要] "
                        + json.dumps({"count": 1, "errors": []}, ensure_ascii=False)
                        + "\n[搜索结果] "
                        + marker
                        + "\n"
                    )
                    win._on_search_finished(0, False)
                    app.processEvents()
                    self.assertIsNone(win.search_worker)
                    self.assertTrue(win.search_btn.isEnabled())
                    self.assertEqual(win.search_btn.text(), "搜索")
                    self.assertFalse(win.search_stop_btn.isEnabled())
                    self.assertTrue(win.search_clear_btn.isEnabled())
                    self.assertEqual(
                        win.search_status_label.text(), "找到 1 条结果"
                    )
                    self.assertEqual(win.search_result_list.count(), 1)
                    win.search_worker = fake_worker
                    win._search_output_chunks = [
                        "[搜索摘要] "
                        + json.dumps(
                            {
                                "errors": [
                                    {
                                        "source": "douyin",
                                        "label": "抖音",
                                        "message": "需要登录 Cookie",
                                    }
                                ]
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                    ]
                    win._on_search_finished(1, False)
                    self.assertIn("需要登录 Cookie", win.search_status_label.text())
                    self.assertEqual(win.search_result_list.count(), 0)
                    win._clear_search_results()
                    self.assertEqual(win.search_status_label.text(), "已清空搜索结果")
                finally:
                    win.search_worker = None
                    win.close()
                    app.processEvents()

    def test_search_inline_preview_loads_renders_caches_and_handles_errors(self):
        gui = self.gui
        app = self.app
        png = (
            b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8"
            b"\xcf\xc0\xf0\x1f\x00\x05\x00\x01\xff\x89\x99=\x1d\x00\x00\x00\x00IEND"
            b"\xaeB`\x82"
        )
        results = [
            {
                "source": "bilibili",
                "kind": "video",
                "title": "带封面视频",
                "author": "UP",
                "url": "https://www.bilibili.com/video/BV1xx411c7mD",
                "cover": "https://i0.hdslb.com/cover.jpg",
            },
            {
                "source": "douyin",
                "kind": "image",
                "title": "图文第二",
                "author": "抖主",
                "url": "https://www.douyin.com/note/222",
                "image_urls": ["https://p3.douyinpic.com/1.webp"],
            },
            {
                "source": "iqiyi",
                "kind": "video",
                "title": "无图",
                "url": "https://www.iqiyi.com/v_1.html",
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            with mock.patch.object(gui, "STATE_FILE", str(state)), \
                    mock.patch.object(gui, "HERE", tmp):
                win = gui.CrawlerWindow()
                try:
                    win.show()
                    app.processEvents()
                    win.nav.setCurrentRow(1)
                    app.processEvents()
                    requests_seen = []
                    with mock.patch.object(
                        win,
                        "_load_preview_image",
                        side_effect=lambda url, source="": requests_seen.append(
                            (url, source)
                        ),
                    ):
                        win._populate_search_results(results)
                        app.processEvents()
                        self.assertEqual(
                            requests_seen,
                            [
                                ("https://i0.hdslb.com/cover.jpg", "bilibili"),
                            ],
                        )
                        self.assertEqual(
                            win.search_preview_title.text(), "带封面视频"
                        )
                        self.assertIn("作者：UP", win.search_preview_meta.text())
                        self.assertEqual(
                            win.search_preview_label.text(), "正在加载预览…"
                        )
                        win._on_preview_image_ready(
                            "https://i0.hdslb.com/cover.jpg", png
                        )
                        app.processEvents()
                        self.assertIsNotNone(
                            win.search_preview_label._source_pixmap
                        )
                        self.assertFalse(
                            win.search_preview_label._source_pixmap.isNull()
                        )
                        self.assertIn(
                            "https://i0.hdslb.com/cover.jpg", win._preview_cache
                        )
                        requests_seen.clear()
                        win.search_result_list.setCurrentRow(1)
                        app.processEvents()
                        self.assertEqual(
                            requests_seen,
                            [("https://p3.douyinpic.com/1.webp", "douyin")],
                        )
                        self.assertEqual(
                            win.search_preview_title.text(), "图文第二"
                        )
                        win._on_preview_image_failed(
                            "https://p3.douyinpic.com/1.webp", "HTTP 403"
                        )
                        self.assertIn(
                            "预览加载失败", win.search_preview_label.text()
                        )
                        requests_seen.clear()
                        win.search_result_list.setCurrentRow(0)
                        app.processEvents()
                        self.assertEqual(requests_seen, [])
                        self.assertIsNotNone(
                            win.search_preview_label._source_pixmap
                        )
                        win.search_result_list.setCurrentRow(2)
                        app.processEvents()
                        self.assertIn(
                            "没有可预览", win.search_preview_label.text()
                        )
                        self.assertEqual(win.search_preview_title.text(), "无图")
                        win._on_preview_image_failed(
                            "https://i0.hdslb.com/old-cover.jpg", "stale"
                        )
                        self.assertIn(
                            "没有可预览", win.search_preview_label.text()
                        )
                        win.search_result_list.setCurrentRow(0)
                        app.processEvents()
                        self.assertIsNotNone(
                            win.search_preview_label._source_pixmap
                        )
                        win._clear_search_results()
                        app.processEvents()
                        self.assertIsNone(
                            win.search_preview_label._source_pixmap
                        )
                        self.assertEqual(win.search_preview_title.text(), "")
                finally:
                    for worker in list(win._preview_workers):
                        try:
                            if worker.isRunning():
                                worker.wait(1000)
                        except Exception:
                            pass
                    win.close()
                    app.processEvents()

    def test_search_worker_sender_guard_stop_and_clear_guard(self):
        gui = self.gui
        app = self.app
        results = [
            {
                "source": "bilibili",
                "kind": "video",
                "title": "结果一",
                "url": "https://www.bilibili.com/video/BV1xx411c7mD",
            },
            {
                "source": "iqiyi",
                "kind": "video",
                "title": "结果二",
                "url": "https://www.iqiyi.com/v_1.html",
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            with mock.patch.object(gui, "STATE_FILE", str(state)), \
                    mock.patch.object(gui, "HERE", tmp):
                win = gui.CrawlerWindow()
                try:
                    win.show()
                    app.processEvents()
                    with mock.patch.object(win, "_load_preview_image"):
                        win._populate_search_results(results)
                    app.processEvents()
                    self.assertTrue(win.search_clear_btn.isEnabled())
                    self.assertFalse(win.search_stop_btn.isEnabled())
                    fake_worker = mock.MagicMock()
                    fake_worker.isRunning.return_value = False
                    fake_worker2 = mock.MagicMock()
                    with mock.patch.object(
                        gui, "CrawlWorker", return_value=fake_worker
                    ) as worker_cls:
                        win.search_input.setText("猫")
                        win._start_search()
                    self.assertEqual(win.search_worker, fake_worker)
                    self.assertTrue(win.search_stop_btn.isEnabled())
                    self.assertFalse(win.search_clear_btn.isEnabled())
                    with mock.patch.object(
                        gui, "CrawlWorker", return_value=fake_worker2
                    ) as worker_cls2:
                        win._start_search()
                    self.assertFalse(worker_cls2.called)
                    self.assertEqual(win.search_worker, fake_worker)
                    stale = object()
                    with mock.patch.object(win, "sender", return_value=stale):
                        win._on_search_output("stale-output")
                        win._on_search_finished(0, False)
                    self.assertEqual(win.search_worker, fake_worker)
                    self.assertEqual(win._search_output_chunks, [])
                    fake_worker.deleteLater.assert_not_called()
                    self.assertTrue(win.search_stop_btn.isEnabled())
                    self.assertFalse(win.search_clear_btn.isEnabled())
                    win._on_search_output("live-output")
                    self.assertEqual(win._search_output_chunks, ["live-output"])
                    win._clear_search_results()
                    self.assertEqual(win.search_result_list.count(), 2)
                    win._stop_search()
                    fake_worker.stop.assert_called_once()
                    self.assertFalse(win.search_stop_btn.isEnabled())
                    self.assertEqual(win.search_status_label.text(), "正在停止搜索…")
                    win._on_search_finished(0, True)
                    app.processEvents()
                    self.assertIsNone(win.search_worker)
                    self.assertTrue(win.search_btn.isEnabled())
                    self.assertEqual(win.search_btn.text(), "搜索")
                    self.assertEqual(win.search_status_label.text(), "搜索已停止")
                    self.assertTrue(win.search_clear_btn.isEnabled())
                    fake_worker.deleteLater.assert_called_once()
                    win._on_search_output("late-output")
                    win._on_search_finished(1, False)
                    self.assertIsNone(win.search_worker)
                    self.assertEqual(win.search_status_label.text(), "搜索已停止")
                    replace_worker = mock.MagicMock()
                    win.search_worker = replace_worker
                    win._update_search_count()
                    with mock.patch.object(win, "append_log") as append_log:
                        win._stop_crawl()
                    replace_worker.stop.assert_called_once()
                    self.assertFalse(win.search_stop_btn.isEnabled())
                    self.assertEqual(win.search_status_label.text(), "正在停止搜索…")
                    self.assertTrue(append_log.called)
                    win._on_search_finished(0, True)
                    app.processEvents()
                    self.assertIsNone(win.search_worker)
                    win._clear_search_results()
                    self.assertEqual(win.search_status_label.text(), "已清空搜索结果")
                    self.assertEqual(win.search_result_list.count(), 0)
                finally:
                    win.search_worker = None
                    win.close()
                    app.processEvents()

    def test_search_preview_image_priority_webp_fallback_and_multi_image_pager(self):
        gui = self.gui
        app = self.app
        from io import BytesIO
        from PIL import Image

        webp_buffer = BytesIO()
        Image.new("RGB", (2, 2), (255, 0, 0)).save(webp_buffer, format="WEBP")
        webp = webp_buffer.getvalue()
        pixmap = gui._decode_preview_pixmap(webp)
        self.assertFalse(pixmap.isNull())
        pil_pixmap = gui._decode_preview_with_pil(webp)
        self.assertFalse(pil_pixmap.isNull())
        results = [
            {
                "source": "bilibili",
                "kind": "image",
                "title": "多图图文",
                "author": "作者",
                "url": "https://www.bilibili.com/read/cv123",
                "cover": "https://i0.hdslb.com/cover.jpg",
                "image_urls": [
                    "https://i0.hdslb.com/1.webp",
                    "https://i0.hdslb.com/2.jpg",
                ],
            },
            {
                "source": "douyin",
                "kind": "image",
                "title": "双图图文",
                "url": "https://www.douyin.com/note/222",
                "image_urls": [
                    "https://p3.douyinpic.com/a.webp",
                    "https://p3.douyinpic.com/b.jpg",
                ],
            },
            {
                "source": "iqiyi",
                "kind": "video",
                "title": "无图视频",
                "url": "https://www.iqiyi.com/v_1.html",
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            with mock.patch.object(gui, "STATE_FILE", str(state)), \
                    mock.patch.object(gui, "HERE", tmp):
                win = gui.CrawlerWindow()
                try:
                    win.show()
                    app.processEvents()
                    win.nav.setCurrentRow(1)
                    app.processEvents()
                    requests_seen = []
                    with mock.patch.object(
                        win,
                        "_load_preview_image",
                        side_effect=lambda url, source="": requests_seen.append(
                            (url, source)
                        ),
                    ):
                        win._populate_search_results(results)
                        app.processEvents()
                        self.assertEqual(
                            requests_seen,
                            [("https://i0.hdslb.com/1.webp", "bilibili")],
                        )
                        self.assertEqual(
                            win.search_preview_pager_label.text(), "1 / 3"
                        )
                        self.assertFalse(win.search_preview_prev_btn.isEnabled())
                        self.assertTrue(win.search_preview_next_btn.isEnabled())
                        win._show_next_preview_image()
                        self.assertEqual(
                            requests_seen[-1], ("https://i0.hdslb.com/2.jpg", "bilibili")
                        )
                        self.assertEqual(
                            win.search_preview_pager_label.text(), "2 / 3"
                        )
                        self.assertTrue(win.search_preview_prev_btn.isEnabled())
                        self.assertTrue(win.search_preview_next_btn.isEnabled())
                        win._on_preview_image_failed(
                            "https://i0.hdslb.com/2.jpg", "HTTP 403"
                        )
                        self.assertEqual(
                            requests_seen[-1],
                            ("https://i0.hdslb.com/cover.jpg", "bilibili"),
                        )
                        self.assertEqual(
                            win.search_preview_pager_label.text(), "3 / 3"
                        )
                        self.assertTrue(win.search_preview_prev_btn.isEnabled())
                        self.assertFalse(win.search_preview_next_btn.isEnabled())
                        win._render_preview_image(
                            "https://i0.hdslb.com/cover.jpg", webp
                        )
                        self.assertIsNotNone(
                            win.search_preview_label._source_pixmap
                        )
                        self.assertFalse(
                            win.search_preview_label._source_pixmap.isNull()
                        )
                        win._show_prev_preview_image()
                        self.assertEqual(
                            win.search_preview_pager_label.text(), "2 / 3"
                        )
                        self.assertEqual(
                            requests_seen[-1], ("https://i0.hdslb.com/2.jpg", "bilibili")
                        )
                        requests_seen.clear()
                        win.search_result_list.setCurrentRow(1)
                        app.processEvents()
                        self.assertEqual(
                            requests_seen,
                            [("https://p3.douyinpic.com/a.webp", "douyin")],
                        )
                        self.assertEqual(
                            win.search_preview_pager_label.text(), "1 / 2"
                        )
                        self.assertFalse(win.search_preview_prev_btn.isEnabled())
                        self.assertTrue(win.search_preview_next_btn.isEnabled())
                        requests_seen.clear()
                        win.search_result_list.setCurrentRow(0)
                        app.processEvents()
                        self.assertEqual(
                            requests_seen,
                            [("https://i0.hdslb.com/1.webp", "bilibili")],
                        )
                        self.assertEqual(
                            win.search_preview_pager_label.text(), "1 / 3"
                        )
                        win.search_result_list.setCurrentRow(2)
                        app.processEvents()
                        self.assertEqual(win.search_preview_pager_label.text(), "")
                        self.assertFalse(win.search_preview_prev_btn.isEnabled())
                        self.assertFalse(win.search_preview_next_btn.isEnabled())
                        win._clear_search_results()
                        self.assertEqual(win.search_preview_pager_label.text(), "")
                        self.assertFalse(win.search_preview_prev_btn.isEnabled())
                        self.assertFalse(win.search_preview_next_btn.isEnabled())
                finally:
                    for worker in list(win._preview_workers):
                        try:
                            if worker.isRunning():
                                worker.wait(1000)
                        except Exception:
                            pass
                    win.close()
                    app.processEvents()

    def test_search_context_menu_open_copy_and_single_download(self):
        gui = self.gui
        app = self.app
        from PyQt6.QtCore import QPoint

        results = [
            {
                "source": "bilibili",
                "kind": "image",
                "title": "B站图文",
                "url": "https://www.bilibili.com/read/cv123",
                "image_urls": [
                    "https://i0.hdslb.com/1.jpg",
                    "https://i0.hdslb.com/2.jpg",
                ],
            },
            {
                "source": "douyin",
                "kind": "image",
                "title": "抖音图文",
                "url": "https://www.douyin.com/note/222",
                "image_urls": ["https://p3.douyinpic.com/1.webp"],
            },
            {
                "source": "iqiyi",
                "kind": "video",
                "title": "无链接视频",
            },
        ]
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            with mock.patch.object(gui, "STATE_FILE", str(state)), \
                    mock.patch.object(gui, "HERE", tmp):
                win = gui.CrawlerWindow()
                try:
                    win.show()
                    app.processEvents()
                    win.nav.setCurrentRow(1)
                    app.processEvents()
                    with mock.patch.object(win, "_load_preview_image"):
                        win._populate_search_results(results)
                    app.processEvents()
                    self.assertEqual(
                        win.search_result_list.contextMenuPolicy(),
                        gui.Qt.ContextMenuPolicy.CustomContextMenu,
                    )
                    item0 = win.search_result_list.item(0)
                    menu = win._create_search_context_menu(item0)
                    self.assertEqual(
                        [action.text() for action in menu.actions()],
                        ["打开", "复制链接", "单条下载"],
                    )
                    with mock.patch.object(gui.webbrowser, "open") as opened:
                        menu.actions()[0].trigger()
                    opened.assert_called_once_with(results[0]["url"])
                    gui.QApplication.clipboard().clear()
                    menu.actions()[1].trigger()
                    self.assertEqual(
                        gui.QApplication.clipboard().text(), results[0]["url"]
                    )
                    self.assertIn("已复制链接", win.search_status_label.text())
                    self.assertEqual(
                        win._copy_search_item_link(
                            {
                                "title": "仅封面",
                                "cover": "https://i0.hdslb.com/c.jpg",
                            }
                        ),
                        "https://i0.hdslb.com/c.jpg",
                    )
                    self.assertEqual(
                        gui.QApplication.clipboard().text(),
                        "https://i0.hdslb.com/c.jpg",
                    )
                    self.assertEqual(
                        win._copy_search_item_link(
                            {
                                "title": "仅图片",
                                "image_urls": ["https://i0.hdslb.com/x.jpg"],
                            }
                        ),
                        "https://i0.hdslb.com/x.jpg",
                    )
                    self.assertEqual(
                        win._copy_search_item_link({"title": "空"}), ""
                    )
                    self.assertIn("没有可复制", win.search_status_label.text())
                    captured = {}

                    def fake_launch(cli_args, mode, status):
                        captured["cli_args"] = list(cli_args)
                        captured["mode"] = mode
                        captured["status"] = status

                    with mock.patch.object(
                        win, "_launch_worker", side_effect=fake_launch
                    ):
                        menu.actions()[2].trigger()
                    self.assertEqual(captured["mode"], "download")
                    cli = captured["cli_args"]
                    self.assertIn(results[0]["image_urls"][0], cli)
                    self.assertIn(results[0]["image_urls"][1], cli)
                    self.assertNotIn(results[0]["url"], cli)
                    self.assertNotIn(results[1]["url"], cli)
                    self.assertIn("1 项结果", win.search_status_label.text())
                    item1 = win.search_result_list.item(1)
                    menu1 = win._create_search_context_menu(item1)
                    captured.clear()
                    with mock.patch.object(
                        win, "_launch_worker", side_effect=fake_launch
                    ):
                        menu1.actions()[2].trigger()
                    cli = captured["cli_args"]
                    self.assertIn(results[1]["url"], cli)
                    self.assertNotIn(results[1]["image_urls"][0], cli)
                    item2 = win.search_result_list.item(2)
                    menu2 = win._create_search_context_menu(item2)
                    with mock.patch.object(win, "_launch_worker") as launch:
                        menu2.actions()[2].trigger()
                    self.assertFalse(launch.called)
                    self.assertIn("没有可下载", win.search_status_label.text())
                    win.search_result_list.setCurrentRow(0)
                    fake_menu = mock.MagicMock()
                    with mock.patch.object(
                        win,
                        "_create_search_context_menu",
                        return_value=fake_menu,
                    ):
                        win._show_search_context_menu(
                            win.search_result_list.visualItemRect(item1).center()
                        )
                    fake_menu.exec.assert_called_once()
                    self.assertEqual(
                        win.search_result_list.currentItem(), item1
                    )
                    with mock.patch.object(
                        win, "_create_search_context_menu"
                    ) as create_menu:
                        win._show_search_context_menu(QPoint(-10, -10))
                    self.assertFalse(create_menu.called)
                finally:
                    win.close()
                    app.processEvents()

    def test_search_page_music_source_kind_preview_and_download_entries(self):
        gui = self.gui
        app = self.app
        song = {
            "source": "netease",
            "kind": "music",
            "title": "海阔天空",
            "author": "Beyond",
            "url": "https://music.163.com/song?id=347230",
            "cover": "https://p1.music.126.net/a.jpg",
            "duration": "05:26",
            "description": "专辑：乐与怒",
        }
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            with mock.patch.object(gui, "STATE_FILE", str(state)), \
                    mock.patch.object(gui, "HERE", tmp):
                win = gui.CrawlerWindow()
                try:
                    win.show()
                    app.processEvents()
                    win.nav.setCurrentRow(1)
                    app.processEvents()
                    self.assertEqual(
                        win.search_source_combo.findData("netease"), 4
                    )
                    self.assertEqual(
                        win.search_kind_combo.findData("music"), 3
                    )
                    self.assertEqual(win.search_source_combo.findData("qq"), 5)
                    self.assertEqual(win.search_source_combo.findData("kugou"), 6)
                    self.assertEqual(gui._search_source_name("netease"), "网易云音乐")
                    self.assertEqual(gui._search_source_name("qq"), "QQ音乐")
                    self.assertEqual(gui._search_source_name("kugou"), "酷狗音乐")
                    self.assertEqual(gui._search_kind_name("music"), "音乐")
                    self.assertEqual(
                        gui.SEARCH_REFERERS["netease"], "https://music.163.com/"
                    )
                    self.assertEqual(
                        gui.SEARCH_REFERERS["qq"], "https://y.qq.com/"
                    )
                    self.assertEqual(
                        gui.SEARCH_REFERERS["kugou"], "https://www.kugou.com/"
                    )
                    with mock.patch.object(win, "_load_preview_image") as load:
                        win._populate_search_results([song])
                    app.processEvents()
                    load.assert_called_once_with(
                        "https://p1.music.126.net/a.jpg", "netease"
                    )
                    self.assertEqual(win.search_result_list.count(), 1)
                    row = win.search_result_list.item(0)
                    self.assertIn("[网易云音乐/音乐]", row.text())
                    self.assertIn("海阔天空", row.text())
                    self.assertIn("Beyond", row.text())
                    self.assertIn("网易云音乐 · 音乐", win.search_preview_meta.text())
                    self.assertEqual(win._search_preview_url(song), song["cover"])
                    self.assertEqual(
                        win._search_download_entries(row), [song["url"]]
                    )
                    song_direct = dict(
                        song,
                        source="qq",
                        audio_url="https://dl.example/a.m4a",
                    )
                    self.assertEqual(
                        win._search_download_entries(song_direct),
                        ["https://dl.example/a.m4a"],
                    )
                    self.assertEqual(win._search_result_link(song_direct), song["url"])
                    self.assertEqual(win._search_result_link(song), song["url"])
                    argv = win.build_search_cli_args("歌", "netease", "music")
                    self.assertIn("--source", argv)
                    self.assertIn("netease", argv)
                    self.assertIn("--kind", argv)
                    self.assertIn("music", argv)
                finally:
                    win.close()
                    app.processEvents()

    def test_search_page_github_versions_selection_and_preview(self):
        gui = self.gui
        app = self.app
        result = {
            "source": "github",
            "kind": "software",
            "title": "acme/tool v1.2.3",
            "author": "Tool 1.2.3",
            "url": "https://github.com/acme/tool/releases/tag/v1.2.3",
            "page_url": "https://github.com/acme/tool/releases/tag/v1.2.3",
            "cover": "https://github.com/acme.png?size=128",
            "description": "发布：2026-12-24；当前系统推荐：Tool-Setup.exe (10 B)；资产 2 个",
            "tag": "v1.2.3",
            "owner": "acme",
            "repo": "tool",
            "assets": [{"name": "Tool-Setup.exe"}],
            "asset_name": "Tool-Setup.exe",
        }
        pre = dict(
            result,
            title="acme/tool v2.0.0-beta (预发布)",
            url="https://github.com/acme/tool/releases/tag/v2.0.0-beta",
            tag="v2.0.0-beta",
            prerelease=True,
        )
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            with mock.patch.object(gui, "STATE_FILE", str(state)), \
                    mock.patch.object(gui, "HERE", tmp):
                win = gui.CrawlerWindow()
                try:
                    win.show()
                    app.processEvents()
                    win.nav.setCurrentRow(1)
                    app.processEvents()
                    self.assertEqual(win.search_source_combo.findData("github"), 7)
                    self.assertEqual(win.search_kind_combo.findData("software"), 4)
                    self.assertEqual(gui._search_source_name("github"), "GitHub Releases")
                    self.assertEqual(gui._search_kind_name("software"), "软件")
                    self.assertEqual(gui.SEARCH_REFERERS["github"], "https://github.com/")
                    with mock.patch.object(win, "_load_preview_image") as load:
                        win._populate_search_results([result, pre])
                    app.processEvents()
                    load.assert_called_once_with(result["cover"], "github")
                    self.assertEqual(win.search_result_list.count(), 2)
                    row = win.search_result_list.item(0)
                    self.assertIn("[GitHub Releases/软件]", row.text())
                    self.assertIn("acme/tool v1.2.3", row.text())
                    self.assertIn("v1.2.3", row.text())
                    self.assertIn("v2.0.0-beta", win.search_result_list.item(1).text())
                    self.assertIn("GitHub Releases · 软件", win.search_preview_meta.text())
                    self.assertIn("当前系统推荐", win.search_preview_meta.text())
                    self.assertEqual(win._search_preview_url(result), result["cover"])
                    self.assertEqual(
                        win._search_download_entries(row), [result["url"]]
                    )
                    self.assertEqual(
                        win._collect_search_download_entries([row, win.search_result_list.item(1)]),
                        [result["url"], pre["url"]],
                    )
                    argv = win.build_search_cli_args("acme/tool", "github", "software")
                    self.assertIn("--source", argv)
                    self.assertIn("github", argv)
                    self.assertIn("software", argv)
                    self.assertIn("acme/tool", argv)
                finally:
                    win.close()
                    app.processEvents()

    def test_preview_image_loader_uses_system_ca_and_closes_session(self):
        gui = self.gui

        class Response:
            status_code = 200
            content = b"img"

        class FakeSession:
            def __init__(self):
                self.mounted = []
                self.calls = []
                self.closed = False

            def mount(self, prefix, adapter):
                self.mounted.append((prefix, adapter))

            def get(self, url, **kwargs):
                self.calls.append((url, kwargs))
                return Response()

            def close(self):
                self.closed = True

        fake = FakeSession()
        loaded = []
        loader = gui.ImageLoader(
            "https://github.com/acme.png",
            headers={"X-Test": "1"},
            proxy="http://127.0.0.1:1",
            timeout=5,
        )
        loader.imageLoaded.connect(lambda url, data: loaded.append((url, data)))
        with mock.patch.object(gui.requests, "Session", return_value=fake):
            loader.run()
        self.assertEqual(loaded, [("https://github.com/acme.png", b"img")])
        self.assertEqual([item[0] for item in fake.mounted], ["http://", "https://"])
        self.assertIsInstance(fake.mounted[1][1], gui._PreviewCAAdapter)
        self.assertIsNotNone(gui._preview_ssl_context())
        self.assertEqual(fake.calls[0][1]["proxies"]["https"], "http://127.0.0.1:1")
        self.assertTrue(fake.closed)

    def test_video_page_cli_and_worker_flow(self):
        gui = self.gui
        app = self.app
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            with mock.patch.object(gui, "STATE_FILE", str(state)), \
                    mock.patch.object(gui, "HERE", tmp):
                win = gui.CrawlerWindow()
                try:
                    win.show()
                    app.processEvents()
                    win.nav.setCurrentRow(2)
                    app.processEvents()
                    self.assertEqual(win.detail_stack.currentIndex(), 2)
                    self.assertIsInstance(win.detail_stack.widget(2), gui.QScrollArea)
                    self.assertEqual(win.detail_stack.widget(2).widget().objectName(), "scrollContent")
                    self.assertEqual(win.video_mode_combo.currentData(), "convert")
                    self.assertEqual(win.video_codec_combo.currentData(), "libx264")
                    first = str(Path(tmp) / "a.mp4")
                    second = str(Path(tmp) / "b.mp4")
                    win._video_add_path(first)
                    self.assertEqual(win._video_collect_inputs(), [first])
                    self.assertEqual(
                        win.video_output_edit.text(), str(Path(tmp) / "a_processed.mp4")
                    )
                    win.video_width_spin.setValue(640)
                    win.video_fps_spin.setValue(24)
                    win.video_no_audio_check.setChecked(True)
                    args = win.video_cli_args()
                    self.assertEqual(args[:3], ["video", "convert", first])
                    self.assertIn("640", args)
                    self.assertIn("24", args)
                    self.assertIn("--no-audio", args)
                    win._video_add_path(second)
                    self.assertEqual(win.video_source_list.count(), 2)
                    win.video_mode_combo.setCurrentIndex(
                        win.video_mode_combo.findData("merge")
                    )
                    win.video_reencode_check.setChecked(True)
                    merge_args = win.video_cli_args()
                    self.assertEqual(merge_args[:4], ["video", "merge", first, second])
                    self.assertIn("--reencode", merge_args)
                    win.video_mode_combo.setCurrentIndex(
                        win.video_mode_combo.findData("convert")
                    )
                    win.video_source_list.takeItem(1)
                    worker = mock.Mock()
                    worker.isRunning.return_value = False
                    with mock.patch.object(gui, "CrawlWorker", return_value=worker) as worker_cls, \
                            mock.patch.object(
                                gui,
                                "worker_command",
                                side_effect=lambda token, cli: [token, *cli],
                            ):
                        win._start_video_process()
                    worker_cls.assert_called_once()
                    self.assertIn("convert", worker_cls.call_args.args[0])
                    worker.outputText.connect.assert_called_once_with(win._on_video_output)
                    worker.taskFinished.connect.assert_called_once_with(win._on_video_finished)
                    worker.start.assert_called_once_with()
                    self.assertIs(win.video_worker, worker)
                    self.assertFalse(win.video_start_btn.isEnabled())
                    self.assertTrue(win.video_stop_btn.isEnabled())
                    win._stop_video_process()
                    worker.stop.assert_called_once_with()
                    win._on_video_output("line1\n")
                    win._on_video_finished(0, False)
                    self.assertEqual(win.video_status_label.text(), "视频处理完成")
                    self.assertTrue(win.video_start_btn.isEnabled())
                    self.assertIsNone(win.video_worker)
                    log_text = win.video_log_view.toPlainText()
                    self.assertIn("line1", log_text)
                    self.assertIn("视频处理完成", log_text)
                    with self.assertRaises(ValueError):
                        gui.build_video_cli_args(
                            "convert", ["a.mp4", "b.mp4"], "out.mp4"
                        )
                finally:
                    win.close()
                    app.processEvents()

    def test_video_page_batch_convert_and_stop(self):
        gui = self.gui
        app = self.app
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state.json"
            with mock.patch.object(gui, "STATE_FILE", str(state)), \
                    mock.patch.object(gui, "HERE", tmp):
                win = gui.CrawlerWindow()
                try:
                    first = str(Path(tmp) / "a.mp4")
                    second = str(Path(tmp) / "b.mp4")
                    win._video_add_path(first)
                    win._video_add_path(second)
                    tasks = win.video_cli_tasks()
                    self.assertEqual(len(tasks), 2)
                    self.assertEqual(tasks[0][2], first)
                    self.assertEqual(
                        tasks[0][4], str(Path(tmp) / "a_processed.mp4")
                    )
                    self.assertEqual(tasks[1][2], second)
                    self.assertEqual(
                        tasks[1][4], str(Path(tmp) / "b_processed.mp4")
                    )
                    workers = []

                    def make_worker(argv, cwd=None):
                        worker = mock.Mock()
                        worker.isRunning.return_value = False
                        worker.argv = argv
                        workers.append(worker)
                        return worker

                    with mock.patch.object(
                        gui, "CrawlWorker", side_effect=make_worker
                    ), mock.patch.object(
                        gui,
                        "worker_command",
                        side_effect=lambda token, cli: [token, *cli],
                    ):
                        win._start_video_process()
                        self.assertEqual(len(workers), 1)
                        self.assertIn(first, workers[0].argv)
                        win._on_video_finished(0, False)
                        self.assertEqual(len(workers), 2)
                        self.assertIn(second, workers[1].argv)
                        win._on_video_output("second done\n")
                        win._on_video_finished(0, False)
                    self.assertEqual(
                        win.video_status_label.text(),
                        "视频处理完成 (成功 2 个)",
                    )
                    self.assertIsNone(win.video_worker)
                    self.assertTrue(win.video_start_btn.isEnabled())
                    log_text = win.video_log_view.toPlainText()
                    self.assertIn("[1/2]", log_text)
                    self.assertIn("[2/2]", log_text)
                    self.assertIn("second done", log_text)
                    with mock.patch.object(
                        gui, "CrawlWorker", side_effect=make_worker
                    ), mock.patch.object(
                        gui,
                        "worker_command",
                        side_effect=lambda token, cli: [token, *cli],
                    ):
                        workers.clear()
                        win._start_video_process()
                        self.assertEqual(len(workers), 1)
                        win._stop_video_process()
                        win._on_video_finished(0, True)
                    self.assertEqual(
                        win.video_status_label.text(), "视频处理已停止"
                    )
                    self.assertIsNone(win.video_worker)
                    plan = gui.build_video_cli_plan(
                        "convert",
                        [first, second],
                        str(Path(tmp) / "out.webm"),
                    )
                    self.assertEqual(
                        [task[4] for task in plan],
                        [
                            str(Path(tmp) / "a_processed.webm"),
                            str(Path(tmp) / "b_processed.webm"),
                        ],
                    )
                    batch_dir = Path(tmp) / "batch"
                    batch_dir.mkdir()
                    dir_plan = gui.build_video_cli_plan(
                        "convert", [first, second], str(batch_dir)
                    )
                    self.assertEqual(
                        [task[4] for task in dir_plan],
                        [
                            str(batch_dir / "a_processed.mp4"),
                            str(batch_dir / "b_processed.mp4"),
                        ],
                    )
                    source_named_like_output = str(Path(tmp) / "a_processed.mp4")
                    collision_plan = gui.build_video_cli_plan(
                        "convert",
                        [first, source_named_like_output],
                        str(Path(tmp) / "out.mp4"),
                    )
                    self.assertEqual(
                        [task[4] for task in collision_plan],
                        [
                            str(Path(tmp) / "a_processed_2.mp4"),
                            str(Path(tmp) / "a_processed_processed.mp4"),
                        ],
                    )
                finally:
                    win.close()
                    app.processEvents()

    def test_video_output_naming_log_filter_and_cleanup(self):
        gui = self.gui
        app = self.app
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = str(root / "a.mp4")
            second = str(root / "b.mp4")
            named = gui.build_video_cli_args(
                "convert", [first], str(root / "out.mp4"), name="我的视频"
            )
            self.assertEqual(named[4], str(root / "我的视频.mp4"))
            named_ext = gui.build_video_cli_args(
                "convert", [first], str(root / "out.mp4"), name="片段.webm"
            )
            self.assertEqual(named_ext[4], str(root / "片段.webm"))
            index_plan = gui.build_video_cli_plan(
                "convert",
                [first, second],
                str(root / "out.mp4"),
                name="成片_{index}",
            )
            self.assertEqual(
                [task[4] for task in index_plan],
                [str(root / "成片_1.mp4"), str(root / "成片_2.mp4")],
            )
            plain_plan = gui.build_video_cli_plan(
                "convert", [first, second], str(root / "out.mp4"), name="合集"
            )
            self.assertEqual(
                [task[4] for task in plain_plan],
                [str(root / "合集_1.mp4"), str(root / "合集_2.mp4")],
            )
            template_plan = gui.build_video_cli_plan(
                "convert", [first, second], str(root / "out.mp4"), name="{name}_新"
            )
            self.assertEqual(
                [task[4] for task in template_plan],
                [str(root / "a_新.mp4"), str(root / "b_新.mp4")],
            )
            merge_plan = gui.build_video_cli_plan(
                "merge", [first, second], str(root / "out.mp4"), name="合并结果"
            )
            merge_args = merge_plan[0]
            self.assertEqual(
                merge_args[merge_args.index("-o") + 1], str(root / "合并结果.mp4")
            )
            with self.assertRaises(ValueError):
                gui.build_video_cli_args(
                    "convert", [first], str(root / "out.mp4"), name="a/b"
                )
            with self.assertRaises(ValueError):
                gui.build_video_cli_args("convert", [first], first)
            with self.assertRaises(ValueError):
                gui.build_video_cli_args("merge", [first, second], second)
            noise = (
                "ffmpeg version 6.0\n"
                "  libavcodec 60\n"
                "frame=  10 fps=5 q=20 size=100kB time=00:00:01.00 "
                "bitrate=10kbits/s speed=1x\r"
                "frame=  20 fps=10 q=20 size=200kB time=00:00:02.00 "
                "bitrate=10kbits/s speed=1x\r"
                "[转码] a -> b\n"
                "[完成] 转码成功。\n"
            )
            cleaned = gui.filter_video_log(noise)
            self.assertIn("[转码]", cleaned)
            self.assertIn("[完成]", cleaned)
            self.assertNotIn("frame=", cleaned)
            self.assertNotIn("ffmpeg version", cleaned)
            state = root / "state.json"
            with mock.patch.object(gui, "STATE_FILE", str(state)), \
                    mock.patch.object(gui, "HERE", tmp):
                win = gui.CrawlerWindow()
                try:
                    win._video_add_path(first)
                    win.video_name_edit.setText("自定义")
                    self.assertEqual(win.video_cli_args()[4], str(root / "自定义.mp4"))
                    win.video_name_edit.setText("")
                    workers = []

                    def make_worker(argv, cwd=None):
                        worker = mock.Mock()
                        worker.isRunning.return_value = False
                        worker.argv = argv
                        workers.append(worker)
                        return worker

                    with mock.patch.object(
                        gui, "CrawlWorker", side_effect=make_worker
                    ), mock.patch.object(
                        gui,
                        "worker_command",
                        side_effect=lambda token, cli: [token, *cli],
                    ):
                        win._start_video_process()
                        output = Path(win.video_cli_args()[4])
                        output.write_bytes(b"partial")
                        win._on_video_output(
                            "frame= 1 fps=1 size=1kB time=00:00:00.10 "
                            "bitrate=1kbits/s speed=1x\r[转码] a -> b\n"
                        )
                        win._stop_video_process()
                        win._on_video_finished(1, True)
                    self.assertFalse(output.exists())
                    self.assertEqual(win.video_status_label.text(), "视频处理已停止")
                    log_text = win.video_log_view.toPlainText()
                    self.assertIn("[转码]", log_text)
                    self.assertNotIn("frame=", log_text)
                    self.assertIn("已删除未完成的输出", log_text)
                    with mock.patch.object(
                        gui, "CrawlWorker", side_effect=make_worker
                    ), mock.patch.object(
                        gui,
                        "worker_command",
                        side_effect=lambda token, cli: [token, *cli],
                    ):
                        win._start_video_process()
                        output.write_bytes(b"partial")
                        win._on_video_finished(1, False)
                    self.assertFalse(output.exists())
                    self.assertEqual(
                        win.video_status_label.text(), "视频处理失败 (退出码 1)"
                    )
                    with mock.patch.object(
                        gui, "CrawlWorker", side_effect=make_worker
                    ), mock.patch.object(
                        gui,
                        "worker_command",
                        side_effect=lambda token, cli: [token, *cli],
                    ):
                        win._start_video_process()
                        output.write_bytes(b"done")
                        win._on_video_finished(0, False)
                    self.assertTrue(output.exists())
                    self.assertEqual(win.video_status_label.text(), "视频处理完成")
                finally:
                    win.close()
                    app.processEvents()

    def test_crawl_worker_runs_in_thread_and_stops(self):
        gui = self.gui
        app = self.app
        code = (
            "import time; print('12% start', flush=True); "
            "time.sleep(0.05); print('100% done', flush=True)"
        )
        worker = gui.CrawlWorker(
            [sys.executable, "-c", code],
            cwd=str(Path(__file__).resolve().parent),
        )
        outputs = []
        finished = []
        worker.outputText.connect(outputs.append)
        worker.taskFinished.connect(
            lambda exit_code, stopped: finished.append((exit_code, stopped))
        )
        worker.start()
        deadline = time.time() + 5
        while time.time() < deadline and not finished:
            app.processEvents()
            time.sleep(0.02)
        worker.wait(1000)
        app.processEvents()
        text = "".join(outputs)
        self.assertEqual(finished, [(0, False)])
        self.assertIn("12% start", text)
        self.assertIn("100% done", text)
        self.assertEqual(gui.extract_progress(text), 100)
        self.assertEqual(
            gui.parse_entries("https://a.com/x 文本\nhttps://b.com/y"),
            ["https://a.com/x", "https://b.com/y"],
        )

        sleeper = gui.CrawlWorker(
            [
                sys.executable,
                "-c",
                "import time; print('ready', flush=True); time.sleep(30)",
            ],
            cwd=str(Path(__file__).resolve().parent),
        )
        sleep_output = []
        sleep_finished = []
        sleeper.outputText.connect(sleep_output.append)
        sleeper.taskFinished.connect(
            lambda exit_code, stopped: sleep_finished.append((exit_code, stopped))
        )
        sleeper.start()
        deadline = time.time() + 5
        while time.time() < deadline and "ready" not in "".join(sleep_output):
            app.processEvents()
            time.sleep(0.02)
        sleeper.stop()
        deadline = time.time() + 5
        while time.time() < deadline and not sleep_finished:
            app.processEvents()
            time.sleep(0.02)
        sleeper.wait(1000)
        self.assertTrue(sleep_finished)
        self.assertTrue(sleep_finished[0][1] or sleep_finished[0][0] != 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
