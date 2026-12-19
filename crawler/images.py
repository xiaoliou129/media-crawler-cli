"""图片: 网页图片提取、批量并发下载与 images 子命令。"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from PIL import Image
from tqdm import tqdm

from . import core
from . import native
from . import stealth as stealth_bridge
from .headers import navigation_headers
from .core import (
    DownloadOptions,
    DownloadResult,
    _HTML_EXT,
    download,
    human_size,
    local_path_from_url,
    name_from_url,
    safe_name,
)
from .downloader import RateLimiter


def log(msg: str) -> None:
    """转发到 core.log, 便于统一打补丁。"""
    core.log(msg)

__all__ = [
    "_IMG_EXT",
    "_IMG_RE",
    "normalize_image_format",
    "convert_image_file",
    "extract_image_urls",
    "download_image_list",
    "cmd_images",
]


# ============================ 命令: images (图片批量下载) ============================
_IMG_EXT = ("jpg", "jpeg", "png", "gif", "webp", "bmp", "svg", "ico")
_IMAGE_FORMATS = {"jpg": "jpg", "jpeg": "jpg", "png": "png", "webp": "webp", "bmp": "bmp"}
_IMAGE_PIL_FORMAT = {"jpg": "JPEG", "png": "PNG", "webp": "WEBP", "bmp": "BMP"}
MAX_IMAGE_WORKERS = 64


def _is_image_response(content_type: str | None, url: str) -> bool:
    """非图片 Content-Type 一律拒绝, 不能因为 URL 以 .jpg 结尾就放行错误页。"""
    ctype = (content_type or "").strip().lower()
    if ctype:
        return "image" in ctype
    # 服务端未给 Content-Type 时才退回扩展名判断
    return urlparse(url).path.lower().endswith(tuple(_IMG_EXT))


def normalize_image_format(fmt: str | None, default: str | None = None) -> str | None:
    """规范化图片目标格式 (jpg/jpeg -> jpg, png/webp/bmp)。"""
    if fmt is None or not str(fmt).strip():
        return default
    value = str(fmt).strip().lower().lstrip(".")
    if value not in _IMAGE_FORMATS:
        raise ValueError(f"不支持的图片格式: {fmt} (可选: jpg, png, webp, bmp)")
    return _IMAGE_FORMATS[value]


def convert_image_file(path: Path, target_format: str) -> None:
    """用 Pillow 把图片转为目标格式并原子替换原文件。"""
    target = normalize_image_format(target_format)
    if not target:
        return
    pil_format = _IMAGE_PIL_FORMAT[target]
    with Image.open(path) as img:
        if (img.format or "").upper() == pil_format:
            return
        img.load()
        if target in ("jpg", "bmp"):
            if target == "jpg" and (
                img.mode in ("RGBA", "LA") or "transparency" in img.info
            ):
                rgba = img.convert("RGBA")
                out = Image.new("RGB", rgba.size, (255, 255, 255))
                out.paste(rgba, mask=rgba.getchannel("A"))
            else:
                out = img.convert("RGB")
        else:
            out = img.copy()
        fd, temp_name = tempfile.mkstemp(
            prefix=".crawler_img_", suffix=f".{target}", dir=str(path.parent)
        )
        os.close(fd)
        temp_path = Path(temp_name)
        try:
            if target == "jpg":
                out.save(temp_path, format="JPEG", quality=92, optimize=True)
            elif target == "png":
                out.save(temp_path, format="PNG", optimize=True)
            elif target == "webp":
                out.save(temp_path, format="WEBP", quality=90, method=6)
            else:
                out.save(temp_path, format="BMP")
            os.replace(temp_path, path)
        except Exception:
            temp_path.unlink(missing_ok=True)
            raise
_IMG_RE = re.compile(
    r'https?://[^\s"\'<>]+?\.(?:' + "|".join(_IMG_EXT) + r')(?:\?[^\s"\'<>]*)?', re.I
)


def extract_image_urls(
    html: str, base_url: str, exts: set[str], allow_file: bool = False
) -> list[str]:
    """从 HTML 提取图片地址; allow_file=True 时保留 file:// (用于本地 HTML)。"""
    if len(html) >= native.MIN_HTML_CHARS:
        got = native.extract_images(html, base_url, exts, allow_file)
        if got is not None:
            return got
    return _extract_image_urls_py(html, base_url, exts, allow_file)


def _extract_image_urls_py(
    html: str, base_url: str, exts: set[str], allow_file: bool = False
) -> list[str]:
    """纯 Python 实现 (BeautifulSoup + 全页正则); 原生模块不可用时使用。"""
    found: list[str] = []
    schemes = ("http", "https", "file") if allow_file else ("http", "https")

    def add(u: str) -> None:
        if not u:
            return
        u = u.strip()
        if u.startswith("data:") or u.startswith("javascript:"):
            return
        if allow_file and base_url.startswith("file:") and u.startswith("/") and not u.startswith("//"):
            # 本地 HTML 里 /a.jpg 通常指"页面所在目录", 而不是磁盘根目录
            u = u.lstrip("/")
        u = urljoin(base_url, u)
        if urlparse(u).scheme in schemes:
            found.append(u)

    soup = BeautifulSoup(html, "html.parser")
    for img in soup.find_all("img"):
        for attr in ("src", "data-src", "data-original", "data-url", "data-echo"):
            add(img.get(attr, ""))
        srcset = img.get("srcset", "")
        if srcset:
            candidates = [part.strip().split(" ")[0] for part in srcset.split(",") if part.strip()]
            if candidates:
                add(candidates[-1])
    for match in _IMG_RE.findall(html):
        add(match)

    result, seen = [], set()
    for u in found:
        ext = urlparse(u).path.rsplit(".", 1)[-1].lower()
        if ext not in exts:
            continue
        if u not in seen:
            seen.add(u)
            result.append(u)
    return result


def download_image_list(
    urls: list[str],
    opts: DownloadOptions,
    names: list[str] | None = None,
    *,
    convert_format: str | None = None,
) -> DownloadResult:
    """并发下载一组图片, 返回统一下载结果。

    names 可选: 与 urls 一一对应的文件名 (如 001.jpg), 用于抖音图文按序命名。
    convert_format 可选: 下载后统一转成 jpg/png/webp/bmp。
    """
    target_format = normalize_image_format(convert_format)
    out_dir = Path(opts.out_dir).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    workers = min(max(1, int(opts.workers)), MAX_IMAGE_WORKERS, max(1, len(urls)))
    limiter = RateLimiter(opts.speed_limit)
    log(f"[下载] 共 {len(urls)} 张图片 -> {out_dir}  (并发 {workers})")

    used: set[str] = set()
    name_lock = threading.Lock()
    batched_names = None
    if names is not None:
        from . import native as native_mod

        batched_names = native_mod.safe_names(names, "")

    def reserve_name(base: str, idx: int) -> str:
        """在锁内完成判重 + 占用, 避免并发线程写同名文件。"""
        stem, ext = os.path.splitext(base)
        with name_lock:
            name = base
            n = 1
            while name in used:
                name = f"{stem}_{idx}_{n}{ext}"
                n += 1
            used.add(name)
        return name

    def normalize_base(raw: str, idx: int) -> str:
        base = safe_name(raw, f"image_{idx}")
        if target_format:
            stem = os.path.splitext(base)[0] or f"image_{idx}"
            base = f"{stem}.{target_format}"
        elif "." not in base:
            base += ".jpg"
        return base

    def save_one(item: tuple[int, str]) -> str:
        idx, url = item
        if names is not None and 0 < idx <= len(names):
            # 显式文件名同样要经过判重, 否则同名列表会并发写同一个文件
            raw = batched_names[idx - 1] if batched_names is not None and idx <= len(batched_names) else names[idx - 1]
            name = reserve_name(normalize_base(raw, idx), idx)
        else:
            name = reserve_name(normalize_base(name_from_url(url, f"image_{idx}"), idx), idx)
        dest = out_dir / name
        try:
            if url.lower().startswith("file:"):
                src = local_path_from_url(url)
                if not src.is_file():
                    return f"[失败] 本地文件不存在: {src}"
                shutil.copyfile(src, dest)
            else:
                resp = stealth_bridge.download(
                    url,
                    dest,
                    headers=opts.headers,
                    cookie=opts.cookie,
                    timeout=opts.timeout,
                    backend=opts.stealth,
                )
                if resp is not None and resp.status < 400:
                    if not _is_image_response(getattr(resp, "content_type", ""), url):
                        dest.unlink(missing_ok=True)
                        return f"[跳过] 非图片内容: {url}"
                    limiter.consume(dest.stat().st_size)
                else:
                    s = opts.session()
                    try:
                        r = s.get(url, stream=True, timeout=opts.timeout)
                        try:
                            r.raise_for_status()
                            if not _is_image_response(r.headers.get("Content-Type", ""), url):
                                return f"[跳过] 非图片内容: {url}"
                            with open(dest, "wb") as f:
                                for chunk in r.iter_content(1024 * 32):
                                    if chunk:
                                        limiter.consume(len(chunk))
                                        f.write(chunk)
                        finally:
                            close_r = getattr(r, "close", None)
                            if close_r is not None:
                                close_r()
                    finally:
                        close_s = getattr(s, "close", None)
                        if close_s is not None:
                            close_s()
            if target_format:
                convert_image_file(dest, target_format)
            if opts.min_kb > 0 and dest.stat().st_size < opts.min_kb * 1024:
                dest.unlink(missing_ok=True)
                return f"[跳过] 过小: {url}"
            return f"[OK] {name} ({human_size(dest.stat().st_size)})"
        except Exception as exc:  # noqa: BLE001
            dest.unlink(missing_ok=True)
            return f"[失败] {url} -> {exc}"

    ok = fail = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(save_one, item) for item in enumerate(urls, 1)]
        with tqdm(total=len(futures), desc="图片", unit="张") as bar:
            for fut in as_completed(futures):
                msg = fut.result()
                if msg.startswith("[OK]"):
                    ok += 1
                else:
                    fail += 1
                    log(msg)
                bar.update(1)
    log(f"[完成] 成功 {ok} 张, 失败/跳过 {fail} 张。")
    return DownloadResult(fail == 0 and ok > 0, ok, fail)


def cmd_images(args: argparse.Namespace) -> None:
    opts = DownloadOptions.from_args(args, out_dir=args.output)
    session = opts.session()
    try:
        _cmd_images_with_session(args, opts, session)
    finally:
        close = getattr(session, "close", None)
        if close is not None:
            close()


def _cmd_images_with_session(
    args: argparse.Namespace,
    opts: DownloadOptions,
    session,
) -> None:
    exts = {e.strip().lower().lstrip(".") for e in args.ext.split(",") if e.strip()} or set(_IMG_EXT)

    pages: list[str] = []   # 需要抓取的网页
    direct: list[str] = []  # 已确定的图片地址 (http/https/file)
    for target in args.target:
        p = Path(target)
        if p.is_file():
            text = p.read_text(encoding="utf-8", errors="ignore")
            if p.suffix.lower().lstrip(".") in _HTML_EXT:
                # 用本地目录作为基准, 正确解析 /a.jpg、a.jpg 等相对地址
                base_url = p.resolve().parent.as_uri() + "/"
                urls = extract_image_urls(text, base_url, exts, allow_file=True)
                log(f"[解析] 本地 HTML {p.name}: 发现 {len(urls)} 张图片")
                direct.extend(urls)
            else:
                for line in text.splitlines():
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if line.lower().startswith(("http://", "https://", "file://")):
                        direct.append(line)
                    else:
                        direct.append((p.parent / line).resolve().as_uri())
        elif target.lower().startswith(("http://", "https://")):
            pages.append(target)
        else:
            log(f"[跳过] 无法识别的目标: {target}")

    all_urls: list[str] = []
    for page in pages:
        log(f"[解析] 正在抓取页面: {page}")
        try:
            page_html = ""
            page_url = page
            nav_headers = navigation_headers(url=page, extra=opts.headers)
            resp = stealth_bridge.get(
                page,
                headers=nav_headers,
                cookie=opts.cookie,
                timeout=opts.timeout,
                backend=opts.stealth,
            )
            if resp is not None and resp.status < 400 and resp.body:
                page_html = resp.text
                page_url = resp.url or page
            if not page_html:
                r = session.get(page, headers=nav_headers, timeout=opts.timeout)
                try:
                    r.raise_for_status()
                    r.encoding = r.apparent_encoding or r.encoding
                    page_html = r.text
                    page_url = r.url
                finally:
                    close_r = getattr(r, "close", None)
                    if close_r is not None:
                        close_r()
            urls = extract_image_urls(page_html, page_url, exts)
            log(f"       发现 {len(urls)} 张图片")
            all_urls.extend(urls)
        except Exception as exc:  # noqa: BLE001
            log(f"[错误] 页面抓取失败 {page}: {exc}")
    for url in direct:
        ext = urlparse(url).path.rsplit(".", 1)[-1].lower()
        if ext in exts:
            all_urls.append(url)

    # 去重
    seen: set[str] = set()
    all_urls = [u for u in all_urls if not (u in seen or seen.add(u))]  # type: ignore[list-item]
    if not all_urls:
        log("[提示] 没有找到可下载的图片。")
        return

    download(
        "images",
        all_urls,
        opts,
        convert_format=getattr(args, "image_format", None),
    )


