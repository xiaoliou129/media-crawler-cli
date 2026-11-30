#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CrawlerTool - 通用下载 / 爬虫 CLI 工具 (Windows + Python 3.14)
-------------------------------------------------------------
功能:
  1. auto    自动分析网址: 判断是文件下载、视频/音频、图片还是网页媒体爬取, 自动选择策略
             (也可直接 python CrawlerTool.py <网址> 使用; 抖音可直接粘贴分享口令/短链,
              视频按标题保存为 mp4, 图文作品按标题建目录下载全部无水印图片;
              抖音主页可配合 --douyin-limit 批量下载, 列表接口需签名,
              会自动用无头 Edge 注入 Cookie 并滚动加载, 不弹窗不占鼠标)
  2. file    通用文件下载器: 动态分块、校验续传、直接落盘、限速、进度条、自定义 Header/Cookie/代理
  3. images  图片批量下载: 解析网页中的图片链接并并发下载, 支持尺寸/扩展名过滤
  4. video   视频/音频下载与处理: 直链/m3u8 用桌面 ffmpeg 下载合并转码, 也可调用 yt-dlp
             - download  下载 (ffmpeg 或 yt-dlp)
             - merge     合并多个视频 (concat)
             - convert   转码 / 缩放 / 去音频
             - audio     提取音频 (mp3/m4a/wav)
             - info      ffprobe 查看媒体信息
  5. music   音乐下载: 单曲/专辑/播放列表, 自动提取音频并写入标签/封面
             (YouTube Music、SoundCloud、Bandcamp、Mixcloud 等 yt-dlp 支持的站点)
  6. config  查看 / 设置 ffmpeg、ffprobe、ffplay 路径 (默认自动探测桌面 ffmpeg 文件夹)
  7. deps    检查第三方库是否齐全 (只检查, 不自动安装)

依赖策略: 只检测不自动安装, 便于打包。首次使用请先运行:
         python -m pip install -r requirements.txt
ffmpeg 策略: 优先使用桌面 ffmpeg-8.1.2-essentials_build/bin 中的程序, 其次 PATH, 也可手动配置。
接口约定: file/images/video/music 共用 download() 统一下载入口与 DownloadOptions/DownloadResult,
         网络参数 (-H/--cookie/--proxy/--timeout/--retries/--ua/--speed-limit) 在所有下载命令中一致。

用法示例见文件末尾或运行: python CrawlerTool.py --help
"""

from __future__ import annotations

import sys as _sys

# Windows 控制台默认 GBK, 强制 UTF-8 输出避免中文乱码
for _stream in (_sys.stdout, _sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

import argparse
import base64
import hashlib
import importlib.util
import json
import os
import queue
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote

# ============================ 依赖检查 (只检查, 不自动安装) ============================
_REQUIRED = {
    "requests": "requests",
    "bs4": "beautifulsoup4",
    "tqdm": "tqdm",
    "urllib3": "urllib3",
}
_missing = [pkg for mod, pkg in _REQUIRED.items() if importlib.util.find_spec(mod) is None]
if _missing:
    print(f"[依赖] 缺少: {', '.join(_missing)}")
    print("[依赖] 请先安装依赖: python -m pip install -r requirements.txt")
    print(f"[依赖] 或: python -m pip install {' '.join(_missing)}")
    sys.exit(1)

import requests  # noqa: E402
from requests.adapters import HTTPAdapter  # noqa: E402
from urllib3.util.retry import Retry  # noqa: E402
from bs4 import BeautifulSoup  # noqa: E402
from tqdm import tqdm  # noqa: E402

# ============================ 全局常量 ============================
DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
APP_DIR = Path(__file__).resolve().parent
CONFIG_FILE = APP_DIR / "crawler_tool_config.json"
DEFAULT_CONFIG = {"ffmpeg": "", "ffprobe": "", "ffplay": ""}
DEBUG = False

ILLEGAL = re.compile(r'[\\/:*?"<>|\r\n\t]+')


# ============================ 通用工具函数 ============================
def log(msg: str) -> None:
    print(msg, flush=True)


def safe_name(name: str, fallback: str = "download") -> str:
    name = unquote(name).strip()
    name = ILLEGAL.sub("_", name).strip(" .")
    return name or fallback


def human_size(n: float) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def parse_headers(header_list: list[str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for item in header_list or []:
        if ":" in item:
            key, val = item.split(":", 1)
            result[key.strip()] = val.strip()
    return result


def make_session(
    headers: dict[str, str] | None = None,
    cookie: str | None = None,
    proxy: str | None = None,
    timeout: float = 30,
    retries: int = 3,
    ua: str = DEFAULT_UA,
) -> requests.Session:
    session = requests.Session()
    session.headers.update({"User-Agent": ua, "Accept": "*/*"})
    if headers:
        session.headers.update(headers)
    if cookie:
        session.headers["Cookie"] = cookie
    if proxy:
        session.proxies.update({"http": proxy, "https": proxy})
    retry = Retry(
        total=retries,
        connect=retries,
        read=retries,
        backoff_factor=0.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=None,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("http://", adapter)
    session.mount("https://", adapter)
    return session


def name_from_url(url: str, default: str = "download") -> str:
    path = urlparse(url).path
    base = os.path.basename(path)
    return safe_name(base, default)


def local_path_from_url(url: str) -> Path:
    """把 file:// URL 转成本地路径 (兼容 Windows 下的 /C:/... 形式)。"""
    path = unquote(urlparse(url).path)
    if os.name == "nt" and re.match(r"^/[A-Za-z]:", path):
        path = path[1:]
    return Path(path)


def ffmpeg_header_string(headers: dict[str, str] | None) -> str | None:
    if not headers:
        return None
    return "".join(f"{k}: {v}\r\n" for k, v in headers.items())


# ============================ ffmpeg 配置与调用 ============================
def load_config() -> dict[str, str]:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            cfg.update({k: str(data.get(k, "")) for k in DEFAULT_CONFIG})
        except Exception as exc:  # noqa: BLE001
            log(f"[配置] 读取配置失败 ({exc})，使用默认值。")
    return cfg


def save_config(cfg: dict[str, str]) -> None:
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def resolve_bin(name: str, cfg: dict[str, str] | None = None) -> str | None:
    """按 手动配置 -> 桌面 ffmpeg 文件夹 -> PATH 的顺序查找可执行文件。"""
    cfg = cfg or load_config()
    explicit = cfg.get(name, "")
    if explicit and Path(explicit).exists():
        return str(Path(explicit))
    desktop = Path.home() / "Desktop"
    exe = name + (".exe" if os.name == "nt" else "")
    guess = desktop / "ffmpeg-8.1.2-essentials_build" / "bin" / exe
    if guess.exists():
        return str(guess)
    return shutil.which(name)


def require_bin(name: str) -> str:
    path = resolve_bin(name)
    if not path:
        raise RuntimeError(
            f"未找到 {name}。请先运行:\n"
            f"  python {Path(__file__).name} config --{name} <完整路径>\n"
            f"或把 ffmpeg 文件夹放到桌面。"
        )
    return path


def run_command(cmd: list[str], capture: bool = False) -> subprocess.CompletedProcess:
    if DEBUG:
        log("[RUN] " + " ".join(f'"{c}"' if " " in c else c for c in cmd))
    if capture:
        return subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace"
        )
    return subprocess.run(cmd)


# ============================ 统一下载接口 ============================
@dataclass
class DownloadOptions:
    """所有下载器共用的选项。

    网络参数 (headers/cookie/proxy/timeout/retries/ua/speed_limit) 与
    输出参数 (out_dir/parts/workers/keep_parts/min_kb) 统一放在这里,
    file / images / media / music 四种下载都只接收这一个选项对象。
    """

    out_dir: Path = field(default_factory=Path.cwd)
    headers: dict[str, str] = field(default_factory=dict)
    cookie: str | None = None
    proxy: str | None = None
    timeout: float = 30.0
    retries: int = 3
    ua: str = DEFAULT_UA
    speed_limit: int = 0
    parts: int = 8
    workers: int = 12
    keep_parts: bool = False
    min_kb: int = 0
    cookies_from_browser: str | None = None
    cookie_file: str | None = None

    @classmethod
    def from_args(
        cls, args: argparse.Namespace, *, out_dir: str | Path | None = None
    ) -> "DownloadOptions":
        """从命令行参数生成统一选项; 缺失的字段用默认值。"""
        if out_dir is None:
            out_dir = getattr(args, "output", None)
        target = Path(out_dir).expanduser() if out_dir else Path.cwd()
        return cls(
            out_dir=target,
            headers=parse_headers(getattr(args, "header", None) or []),
            cookie=getattr(args, "cookie", None),
            proxy=getattr(args, "proxy", None),
            timeout=float(getattr(args, "timeout", 30) or 30),
            retries=int(getattr(args, "retries", 3) or 0),
            ua=getattr(args, "ua", DEFAULT_UA) or DEFAULT_UA,
            speed_limit=int(getattr(args, "speed_limit", 0) or 0),
            parts=int(getattr(args, "parts", 8) or 8),
            workers=int(getattr(args, "workers", 12) or 12),
            keep_parts=bool(getattr(args, "keep_parts", False)),
            min_kb=int(getattr(args, "min_kb", 0) or 0),
            cookies_from_browser=getattr(args, "cookies_from_browser", None),
            cookie_file=getattr(args, "cookie_file", None),
        )

    def session(self) -> requests.Session:
        return make_session(
            self.headers, self.cookie, self.proxy, self.timeout, self.retries, self.ua
        )

    def ffmpeg_headers(self) -> str | None:
        """ffmpeg / yt-dlp 共用的请求头文本 (含 Cookie)。"""
        text = ffmpeg_header_string(self.headers)
        if self.cookie:
            text = (text or "") + f"Cookie: {self.cookie}\r\n"
        return text


@dataclass
class DownloadResult:
    """统一下载结果; 布尔判断等价于 ok。"""

    ok: bool
    succeeded: int = 0
    failed: int = 0

    def __bool__(self) -> bool:  # 允许 if result: ...
        return self.ok


def download(
    kind: str,
    urls: list[str],
    opts: DownloadOptions,
    *,
    target: Path | None = None,
    **kwargs,
) -> DownloadResult:
    """统一下载入口。

    kind:
      - "file":   多线程断点续传文件下载 (target 可为文件或目录)
      - "images": 批量图片下载
      - "media":  视频/音频 (ffmpeg 直链 或 yt-dlp)
      - "music":  音乐 (yt-dlp 提取音频 + 标签/封面)
    其余关键字参数原样传给对应的下载器。
    """
    kind = kind.lower()
    if kind == "file":
        dest = Path(target).expanduser() if target else opts.out_dir
        if len(urls) > 1:
            if dest.is_file():
                log("[错误] 多个 URL 时 -o 必须是目录。")
                return DownloadResult(False)
            dest.mkdir(parents=True, exist_ok=True)
            targets = [dest / name_from_url(u) for u in urls]
        else:
            if dest.exists() and dest.is_dir():
                dest = dest / name_from_url(urls[0])
            targets = [dest]
        ok = fail = 0
        for url, out in zip(urls, targets):
            out.parent.mkdir(parents=True, exist_ok=True)
            if download_one(url, out, opts):
                ok += 1
            else:
                fail += 1
        return DownloadResult(fail == 0 and ok > 0, ok, fail)

    if kind == "images":
        return download_image_list(urls, opts, **kwargs)

    if kind == "media":
        return video_download_urls(urls, opts, **kwargs)

    if kind == "music":
        return music_download(urls, opts, **kwargs)

    raise ValueError(f"未知下载类型: {kind} (可选 file/images/media/music)")


# ============================ 命令: config / deps ============================
def cmd_config(args: argparse.Namespace) -> None:
    cfg = load_config()
    if args.autodetect:
        for name in DEFAULT_CONFIG:
            cfg[name] = resolve_bin(name, {}) or ""  # 跳过手动配置, 纯自动探测
        save_config(cfg)
        log("[配置] 已自动探测并保存。")
    changed = False
    for name in DEFAULT_CONFIG:
        value = getattr(args, name, None)
        if value:
            cfg[name] = value
            changed = True
    if changed:
        save_config(cfg)
    log("当前 ffmpeg 工具配置:")
    for name in DEFAULT_CONFIG:
        resolved = resolve_bin(name, cfg)
        state = resolved if resolved else "未找到"
        log(f"  {name:<8}: {state}")
    log(f"配置文件: {CONFIG_FILE}")


def cmd_deps(_args: argparse.Namespace) -> None:
    log("检查第三方库:")
    missing: list[str] = []
    for mod, pkg in _REQUIRED.items():
        spec = importlib.util.find_spec(mod)
        log(f"  {pkg:<18}: {'已安装' if spec else '缺失'}")
        if spec is None:
            missing.append(pkg)
    ytdlp = importlib.util.find_spec("yt_dlp")
    log(f"  {'yt-dlp':<18}: {'已安装' if ytdlp else '缺失'}")
    if ytdlp is None:
        missing.append("yt-dlp")
    if missing:
        log(f"缺少: {', '.join(missing)}")
        log("安装命令: python -m pip install -r requirements.txt")
    else:
        log("全部依赖就绪。")
    ffmpeg = resolve_bin("ffmpeg")
    log(f"ffmpeg: {ffmpeg or '未找到 (请运行 config --autodetect)'}")


# ============================ 命令: file (多线程文件下载) ============================
def cmd_file(args: argparse.Namespace) -> None:
    opts = DownloadOptions.from_args(args)
    download("file", args.urls, opts)


# ============================ 下载引擎 (对标 MDM: 动态分块 / 校验续传 / 直接落盘 / 限速) ============================
_MULTI_MIN = 1024 * 1024          # 小于 1 MiB 不走多连接
_CHUNK_MIN = 256 * 1024
_CHUNK_MAX = 4 * 1024 * 1024
_STATE_SUFFIX = ".crawler.json"


def parse_rate(value: str | None) -> int:
    """把 2M / 500K / 1.5MB 解析为字节/秒; 0 表示不限速。"""
    if value is None:
        return 0
    text = str(value).strip().lower().replace(" ", "")
    if text in ("", "0", "none", "off", "unlimited"):
        return 0
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([kmgt]?)(?:i?b)?(?:/s)?", text)
    if not match:
        raise argparse.ArgumentTypeError(f"无效限速: {value} (示例: 500K, 2M, 1.5MB)")
    number = float(match.group(1))
    factor = {"": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3, "t": 1024 ** 4}[match.group(2)]
    return max(0, int(number * factor))


def _rate_text(rate: int) -> str:
    """把字节/秒转成 yt-dlp 能识别的 2M / 500K 形式。"""
    if rate <= 0:
        return "0"
    for unit, size in (("G", 1024 ** 3), ("M", 1024 ** 2), ("K", 1024)):
        if rate >= size:
            value = rate / size
            text = f"{value:.1f}".rstrip("0").rstrip(".")
            return f"{text}{unit}"
    return str(rate)


def _probe_duration(path: str | Path, ffprobe: str | None = None) -> float | None:
    """用 ffprobe 读取媒体时长(秒), 失败返回 None。"""
    target = Path(path).expanduser()
    if not target.is_file():
        return None
    probe = ffprobe or resolve_bin("ffprobe")
    if not probe:
        return None
    result = run_command(
        [probe, "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(target)],
        capture=True,
    )
    if result.returncode != 0:
        return None
    try:
        return float(result.stdout.strip())
    except ValueError:
        return None


def _warn_preview_clips(info_path: Path) -> None:
    """检查下载结果是否只是源站的试听片段(如网易云未授权时的 30 秒)。

    分隔符用 \x1f: 路径和标题里都可能出现 | , 用它避免字段错位。
    """
    if not info_path.is_file():
        return
    probe = resolve_bin("ffprobe")
    if not probe:
        return
    clips: list[tuple[str, float, float]] = []
    text = info_path.read_text(encoding="utf-8", errors="replace")
    for line in text.splitlines():
        parts = line.split("\x1f", 2)
        if len(parts) < 2:
            continue
        expected, filepath = parts[0].strip(), parts[1].strip()
        title = parts[2].strip() if len(parts) > 2 else Path(filepath).stem
        try:
            full = float(expected)
        except ValueError:
            continue
        if full <= 0:
            continue
        actual = _probe_duration(filepath, probe)
        if actual is None:
            continue
        if actual <= 60 and actual + 10 < full:
            clips.append((title, actual, full))
    if not clips:
        return
    log("\n[提示] 以下文件只是试听片段, 不是完整歌曲:")
    for title, actual, full in clips:
        log(f"       {title}  实际 {actual:.1f}s / 完整 {full:.1f}s")
    log("       源站对未授权/未登录账号只返回试听片段(如网易云非 VIP 歌曲)。")
    log("       请用有权限的账号导出该站点 Cookie 后重试:")
    log('         python CrawlerTool.py music "<链接>" --cookies-file cookies.json')
    log("       网易云需包含 MUSIC_U; 会员歌曲需会员账号。")


class RateLimiter:
    """跨线程共享的令牌桶限速器。rate=0 表示不限速。"""

    def __init__(self, rate: int):
        self.rate = max(0, int(rate))
        self._tokens = float(self.rate)
        self._last = time.monotonic()
        self._lock = threading.Lock()

    def consume(self, amount: int) -> None:
        if not self.rate or amount <= 0:
            return
        remaining = amount
        while remaining > 0:
            with self._lock:
                now = time.monotonic()
                self._tokens = min(self.rate, self._tokens + (now - self._last) * self.rate)
                self._last = now
                take = min(remaining, self.rate, int(self._tokens))
                if take > 0:
                    self._tokens -= take
                    remaining -= take
                    continue
                need = (min(remaining, self.rate) - self._tokens) / self.rate
            time.sleep(min(max(need, 0.001), 0.5))


@dataclass
class _DownloadCtx:
    url: str
    output: Path
    total: int
    range_ok: bool
    etag: str | None
    last_modified: str | None
    headers: dict[str, str]
    cookie: str | None
    proxy: str | None
    timeout: float
    retries: int
    ua: str
    parts: int
    keep_parts: bool
    limiter: RateLimiter
    state_path: Path


def _choose_chunk_size(total: int, parts: int) -> int:
    size = total // max(parts * 8, 1)
    size = max(_CHUNK_MIN, min(_CHUNK_MAX, size))
    size = ((size + 65535) // 65536) * 65536
    while (total + size - 1) // size > 20000:
        size *= 2
    return max(size, 1)


def _chunk_len(index: int, chunk_size: int, total: int) -> int:
    return min(chunk_size, total - index * chunk_size)


def _state_matches(state: dict, url: str, info: dict) -> bool:
    if state.get("url") != url:
        return False
    total = int(info.get("total") or 0)
    if total and int(state.get("total") or 0) != total:
        return False
    etag = info.get("etag")
    if etag and state.get("etag") and etag != state.get("etag"):
        return False
    last_modified = info.get("last_modified")
    if last_modified and state.get("last_modified") and last_modified != state.get("last_modified"):
        return False
    return True


def probe_download(session: requests.Session, url: str, timeout: float) -> dict:
    """用 Range: bytes=0-0 实际探测; HEAD 不返回 Accept-Ranges 的服务器也能识别。

    注意: 与 analyze_url 的 HEAD→GET 探测不同, 这里先发 Range GET 是为了拿到
    真实的总长度和是否支持分块, 不做媒体类型判断, 两者不要合并。
    """
    info = {"total": 0, "range": False, "etag": None, "last_modified": None}
    try:
        with session.get(
            url,
            headers={"Range": "bytes=0-0", "Accept-Encoding": "identity"},
            stream=True,
            timeout=timeout,
        ) as r:
            info["etag"] = r.headers.get("ETag")
            info["last_modified"] = r.headers.get("Last-Modified")
            if r.status_code == 206:
                info["range"] = True
                match = re.search(r"/\s*(\d+)\s*$", r.headers.get("Content-Range", ""))
                if match:
                    info["total"] = int(match.group(1))
            elif r.status_code == 416:
                info["range"] = True
                match = re.search(r"/\s*(\d+)\s*$", r.headers.get("Content-Range", ""))
                if match:
                    info["total"] = int(match.group(1))
            elif r.status_code == 200:
                info["total"] = int(r.headers.get("Content-Length", 0) or 0)
                # 已经发了 Range 仍返回 200，说明服务器没有真正按范围响应。
                info["range"] = False
            else:
                r.raise_for_status()
            if r.headers.get("Content-Encoding") not in (None, "identity"):
                log("[提示] 服务器返回压缩内容，改用单线程。")
                info["range"] = False
                info["total"] = 0
    except Exception as exc:  # noqa: BLE001
        log(f"[提示] Range 探测失败 ({exc})，改用 HEAD。")
        try:
            r = session.head(
                url,
                headers={"Accept-Encoding": "identity"},
                allow_redirects=True,
                timeout=timeout,
            )
            info["etag"] = r.headers.get("ETag")
            info["last_modified"] = r.headers.get("Last-Modified")
            info["total"] = int(r.headers.get("Content-Length", 0) or 0)
            info["range"] = r.headers.get("Accept-Ranges", "").lower() == "bytes"
            if r.headers.get("Content-Encoding") not in (None, "identity"):
                info["range"] = False
                info["total"] = 0
        except Exception as exc2:  # noqa: BLE001
            log(f"[提示] HEAD 也失败 ({exc2})，将尝试单线程流式下载。")
    return info


def _payload(
    ctx: _DownloadCtx,
    mode: str,
    chunk_size: int = 0,
    done: set[int] | None = None,
) -> dict:
    return {
        "version": 1,
        "url": ctx.url,
        "total": ctx.total,
        "etag": ctx.etag,
        "last_modified": ctx.last_modified,
        "mode": mode,
        "chunk_size": chunk_size,
        "done": sorted(done or []),
    }


def _save_state(path: Path, payload: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception as exc:  # noqa: BLE001
        log(f"[警告] 保存续传状态失败: {exc}")


def _load_state(path: Path) -> dict | None:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) and data else None
    except FileNotFoundError:
        return None
    except Exception as exc:  # noqa: BLE001
        log(f"[警告] 读取续传状态失败: {exc}")
        return None


def _remove_state(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass


def _finish_state(
    ctx: _DownloadCtx,
    mode: str,
    chunk_size: int = 0,
    done: set[int] | None = None,
) -> None:
    if ctx.keep_parts:
        _save_state(ctx.state_path, _payload(ctx, mode, chunk_size, done))
        log(f"[提示] 已保留状态文件: {ctx.state_path}")
    else:
        _remove_state(ctx.state_path)


def _download_single(ctx: _DownloadCtx) -> bool:
    start = ctx.output.stat().st_size if ctx.output.exists() else 0
    if ctx.total and start == ctx.total:
        log(f"[跳过] 文件已存在且大小一致: {ctx.output}")
        _finish_state(ctx, "single")
        return True
    if ctx.total and start > ctx.total:
        log("[续传] 本地文件大于服务器文件，重新下载。")
        start = 0
    if start and not ctx.range_ok:
        log("[续传] 服务器不支持 Range，从头下载。")
        start = 0
    if start:
        log(f"[续传] 从 {human_size(start)} 处继续。")

    bar = tqdm(
        total=ctx.total or None,
        initial=start,
        unit="B",
        unit_scale=True,
        desc=ctx.output.name[:30],
        dynamic_ncols=True,
    )
    session = make_session(ctx.headers, ctx.cookie, ctx.proxy, ctx.timeout, ctx.retries, ctx.ua)
    req_headers = {"Accept-Encoding": "identity"}
    if start:
        req_headers["Range"] = f"bytes={start}-"
    mode = "ab" if start else "wb"
    try:
        with session.get(ctx.url, headers=req_headers, stream=True, timeout=ctx.timeout) as r:
            if start and r.status_code == 416:
                match = re.search(r"/\s*(\d+)\s*$", r.headers.get("Content-Range", ""))
                if match and start >= int(match.group(1)):
                    bar.close()
                    log(f"[跳过] 文件已完整: {ctx.output}")
                    _finish_state(ctx, "single")
                    return True
                r.raise_for_status()
            r.raise_for_status()
            if start and r.status_code != 206:
                log("[续传] 服务器忽略 Range，从头下载。")
                start = 0
                mode = "wb"
                bar.reset(total=ctx.total or None)
            if start and r.status_code == 206:
                match = re.match(r"bytes\s+(\d+)-", r.headers.get("Content-Range", ""))
                if match and int(match.group(1)) != start:
                    raise RuntimeError(
                        f"Content-Range 起始位置不符: {r.headers.get('Content-Range')}"
                    )
            if r.headers.get("Content-Encoding") not in (None, "identity"):
                raise RuntimeError("服务器返回了压缩内容，无法按字节续传")
            with open(ctx.output, mode) as f:
                for data in r.iter_content(64 * 1024):
                    if data:
                        ctx.limiter.consume(len(data))
                        f.write(data)
                        bar.update(len(data))
    except Exception as exc:  # noqa: BLE001
        bar.close()
        _save_state(ctx.state_path, _payload(ctx, "single"))
        log(f"[错误] 下载失败: {exc} (已保留进度，重跑可续传)")
        return False

    bar.close()
    size = ctx.output.stat().st_size if ctx.output.exists() else 0
    if ctx.total and size != ctx.total:
        _save_state(ctx.state_path, _payload(ctx, "single"))
        log(f"[错误] 下载不完整: {human_size(size)} / {human_size(ctx.total)}，重跑可续传。")
        return False
    _finish_state(ctx, "single")
    log(f"[完成] {ctx.output}  ({human_size(size)})")
    return True


def _download_multi(ctx: _DownloadCtx, state: dict | None) -> bool:
    chunk_size = 0
    state_chunk_ok = False
    if state and state.get("mode") == "multi":
        try:
            chunk_size = int(state.get("chunk_size") or 0)
            state_chunk_ok = 0 < chunk_size <= ctx.total
        except (TypeError, ValueError):
            chunk_size = 0
    if not state_chunk_ok:
        chunk_size = _choose_chunk_size(ctx.total, ctx.parts)
    nchunks = (ctx.total + chunk_size - 1) // chunk_size

    done: set[int] = set()
    if state and state.get("mode") == "multi" and state_chunk_ok:
        try:
            done = {int(i) for i in state.get("done", []) if 0 <= int(i) < nchunks}
        except (TypeError, ValueError):
            done = set()

    # 多连接模式要求目标文件已预分配为完整大小; 大小不符说明状态不可信。
    if not ctx.output.exists() or ctx.output.stat().st_size != ctx.total:
        if ctx.output.exists():
            ctx.output.unlink()
        with open(ctx.output, "wb") as f:
            f.truncate(ctx.total)
        done = set()

    missing = [i for i in range(nchunks) if i not in done]
    if not missing:
        log(f"[跳过] 文件已完整: {ctx.output}")
        _finish_state(ctx, "multi", chunk_size, done)
        return True

    initial = sum(_chunk_len(i, chunk_size, ctx.total) for i in done)
    if initial:
        log(f"[续传] 已完成 {human_size(initial)} / {human_size(ctx.total)}，剩余 {len(missing)} 块。")
    bar = tqdm(
        total=ctx.total,
        initial=initial,
        unit="B",
        unit_scale=True,
        desc=ctx.output.name[:30],
        dynamic_ncols=True,
    )

    q: queue.Queue = queue.Queue()
    for index in missing:
        q.put(index)
    done_lock = threading.Lock()
    save_lock = threading.Lock()
    failed: list[int] = []
    range_lost = [False]
    last_save = [0.0]

    def save_if_needed(force: bool = False) -> None:
        with save_lock:
            now = time.monotonic()
            if not force and now - last_save[0] < 2:
                return
            last_save[0] = now
            with done_lock:
                snapshot = sorted(done)
            _save_state(ctx.state_path, _payload(ctx, "multi", chunk_size, set(snapshot)))

    def worker() -> None:
        session = make_session(
            ctx.headers, ctx.cookie, ctx.proxy, ctx.timeout, ctx.retries, ctx.ua
        )
        handle = open(ctx.output, "r+b", buffering=0)
        try:
            while not range_lost[0]:
                try:
                    index = q.get_nowait()
                except queue.Empty:
                    break
                offset = index * chunk_size
                end = min(ctx.total - 1, offset + chunk_size - 1)
                need = end - offset + 1
                attempt = 0
                # 同一个工作线程原地重试该分块，避免把分块重新入队后
                # 其他线程已经退出、导致队列里的重试任务无人处理。
                while not range_lost[0]:
                    try:
                        r = session.get(
                            ctx.url,
                            headers={
                                "Range": f"bytes={offset}-{end}",
                                "Accept-Encoding": "identity",
                            },
                            stream=True,
                            timeout=ctx.timeout,
                        )
                        try:
                            if r.status_code == 200:
                                range_lost[0] = True
                                return
                            if r.status_code != 206:
                                raise RuntimeError(f"HTTP {r.status_code}")
                            content_range = r.headers.get("Content-Range", "")
                            match = re.match(r"bytes\s+(\d+)-(\d+)/", content_range)
                            if (
                                not match
                                or int(match.group(1)) != offset
                                or int(match.group(2)) != end
                            ):
                                raise RuntimeError(f"Content-Range 不符: {content_range}")
                            if r.headers.get("Content-Encoding") not in (None, "identity"):
                                raise RuntimeError("服务器返回了压缩内容")
                            buf = bytearray()
                            for data in r.iter_content(64 * 1024):
                                if data:
                                    ctx.limiter.consume(len(data))
                                    buf.extend(data)
                            if len(buf) != need:
                                raise RuntimeError(f"分块长度不符: {len(buf)} != {need}")
                            handle.seek(offset)
                            view = memoryview(buf)
                            while view:
                                written = handle.write(view)
                                if not written:
                                    raise RuntimeError("写入失败")
                                view = view[written:]
                            handle.flush()
                            with done_lock:
                                done.add(index)
                                bar.update(len(buf))
                            save_if_needed()
                            break
                        finally:
                            r.close()
                    except Exception as exc:  # noqa: BLE001
                        attempt += 1
                        if attempt <= ctx.retries:
                            log(f"[重试] 分块 {index} 第 {attempt} 次失败: {exc}")
                            time.sleep(min(2 ** (attempt - 1), 5))
                            continue
                        with done_lock:
                            failed.append(index)
                        log(f"[错误] 分块 {index} 失败: {exc}")
                        break
        finally:
            handle.close()

    threads = [
        threading.Thread(target=worker, daemon=True)
        for _ in range(min(ctx.parts, len(missing)))
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    bar.close()

    if range_lost[0]:
        log("[提示] 服务器中途不再支持 Range，改为单线程重新下载。")
        _remove_state(ctx.state_path)
        ctx.output.unlink(missing_ok=True)
        return _download_single(ctx)

    save_if_needed(force=True)
    if failed:
        log(f"[错误] 有 {len(failed)} 个分块下载失败，已保留进度，重跑可续传。")
        return False
    with done_lock:
        missing_after = [i for i in range(nchunks) if i not in done]
    if missing_after:
        log(f"[错误] 仍有 {len(missing_after)} 个分块未完成，重跑可续传。")
        return False
    size = ctx.output.stat().st_size
    if size != ctx.total:
        log(f"[错误] 文件大小不符: {human_size(size)} / {human_size(ctx.total)}")
        return False
    _finish_state(ctx, "multi", chunk_size, done)
    log(f"[完成] {ctx.output}  ({human_size(size)})")
    return True


def download_one(url: str, output: Path, opts: DownloadOptions) -> bool:
    output = Path(output)
    if output.exists() and output.is_dir():
        output = output / name_from_url(url)
    output.parent.mkdir(parents=True, exist_ok=True)
    parts = min(max(1, int(opts.parts)), 128)
    retries = max(0, int(opts.retries))
    limiter = RateLimiter(opts.speed_limit)

    log(f"\n[下载] {url}")
    session = opts.session()
    info = probe_download(session, url, opts.timeout)
    total = int(info.get("total") or 0)
    range_ok = bool(info.get("range"))
    log(
        f"[探测] 大小: {human_size(total) if total else '未知'} | "
        f"Range: {'支持' if range_ok else '不支持/未知'}"
    )

    state_path = Path(str(output) + _STATE_SUFFIX)
    state = _load_state(state_path)
    if state and not _state_matches(state, url, info):
        log("[续传] 服务器文件已变化或链接不同，重新下载。")
        state = None
        _remove_state(state_path)
        output.unlink(missing_ok=True)

    mode = "multi" if (range_ok and total >= _MULTI_MIN and parts > 1) else "single"
    if state and state.get("mode") != mode:
        log("[续传] 下载模式变化，重新下载。")
        state = None
        _remove_state(state_path)
        output.unlink(missing_ok=True)

    if output.exists() and total and output.stat().st_size == total:
        if not state or state.get("mode") == "single":
            log(f"[跳过] 文件已存在且大小一致: {output}")
            if not opts.keep_parts:
                _remove_state(state_path)
            return True

    if output.exists() and total and output.stat().st_size > total:
        log("[续传] 本地文件大于服务器文件，重新下载。")
        output.unlink(missing_ok=True)
        state = None
        _remove_state(state_path)

    if state and not output.exists():
        state = None
        _remove_state(state_path)

    ctx = _DownloadCtx(
        url=url,
        output=output,
        total=total,
        range_ok=range_ok,
        etag=info.get("etag"),
        last_modified=info.get("last_modified"),
        headers=opts.headers,
        cookie=opts.cookie,
        proxy=opts.proxy,
        timeout=opts.timeout,
        retries=retries,
        ua=opts.ua,
        parts=parts,
        keep_parts=opts.keep_parts,
        limiter=limiter,
        state_path=state_path,
    )
    limit_text = f"{human_size(opts.speed_limit)}/s" if opts.speed_limit else "不限"
    if mode == "multi":
        log(f"[引擎] 动态分块 | 最大连接: {parts} | 限速: {limit_text}")
        return _download_multi(ctx, state)
    log(f"[引擎] 单线程流式 | 限速: {limit_text}")
    return _download_single(ctx)


# ============================ 命令: images (图片批量下载) ============================
_IMG_EXT = ("jpg", "jpeg", "png", "gif", "webp", "bmp", "svg")
_IMG_RE = re.compile(
    r'https?://[^\s"\'<>]+?\.(?:' + "|".join(_IMG_EXT) + r')(?:\?[^\s"\'<>]*)?', re.I
)


def extract_image_urls(
    html: str, base_url: str, exts: set[str], allow_file: bool = False
) -> list[str]:
    """从 HTML 提取图片地址; allow_file=True 时保留 file:// (用于本地 HTML)。"""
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
    urls: list[str], opts: DownloadOptions, names: list[str] | None = None
) -> DownloadResult:
    """并发下载一组图片, 返回统一下载结果。

    names 可选: 与 urls 一一对应的文件名 (如 001.webp), 用于抖音图文按序命名。
    """
    out_dir = Path(opts.out_dir).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    workers = max(1, int(opts.workers))
    limiter = RateLimiter(opts.speed_limit)
    log(f"[下载] 共 {len(urls)} 张图片 -> {out_dir}  (并发 {workers})")

    used: set[str] = set()
    name_lock = threading.Lock()

    def reserve_name(url: str, idx: int) -> str:
        """在锁内完成判重 + 占用, 避免并发线程写同名文件。"""
        base = safe_name(name_from_url(url, f"image_{idx}"))
        if "." not in base:
            base += ".jpg"
        stem, ext = os.path.splitext(base)
        with name_lock:
            name = base
            n = 1
            while name in used:
                name = f"{stem}_{idx}_{n}{ext}"
                n += 1
            used.add(name)
        return name

    def save_one(item: tuple[int, str]) -> str:
        idx, url = item
        if names is not None and 0 < idx <= len(names):
            name = safe_name(names[idx - 1], f"image_{idx}")
            if "." not in name:
                name += ".jpg"
        else:
            name = reserve_name(url, idx)
        dest = out_dir / name
        try:
            if url.lower().startswith("file:"):
                src = local_path_from_url(url)
                if not src.is_file():
                    return f"[失败] 本地文件不存在: {src}"
                shutil.copyfile(src, dest)
            else:
                s = opts.session()
                r = s.get(url, stream=True, timeout=opts.timeout)
                r.raise_for_status()
                ctype = r.headers.get("Content-Type", "")
                if "image" not in ctype and not urlparse(url).path.lower().endswith(tuple(_IMG_EXT)):
                    return f"[跳过] 非图片内容: {url}"
                with open(dest, "wb") as f:
                    for chunk in r.iter_content(1024 * 32):
                        if chunk:
                            limiter.consume(len(chunk))
                            f.write(chunk)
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
                    if DEBUG:
                        log(msg)
                bar.update(1)
    log(f"[完成] 成功 {ok} 张, 失败/跳过 {fail} 张。")
    return DownloadResult(fail == 0 and ok > 0, ok, fail)


def cmd_images(args: argparse.Namespace) -> None:
    opts = DownloadOptions.from_args(args, out_dir=args.output)
    session = opts.session()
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
            r = session.get(page, timeout=opts.timeout)
            r.raise_for_status()
            r.encoding = r.apparent_encoding or r.encoding
            urls = extract_image_urls(r.text, r.url, exts)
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

    download("images", all_urls, opts)


# ============================ 命令: video ============================
def cmd_video(args: argparse.Namespace) -> None:
    sub = getattr(args, "vcmd", None)
    if sub == "download":
        video_download(args)
    elif sub == "merge":
        video_merge(args)
    elif sub == "convert":
        video_convert(args)
    elif sub == "audio":
        video_audio(args)
    elif sub == "info":
        video_info(args)
    else:
        log("[提示] 请用 video download / merge / convert / audio / info 子命令。")


def video_download(args: argparse.Namespace) -> None:
    opts = DownloadOptions.from_args(args)
    video_download_urls(
        args.urls,
        opts,
        method=args.method,
        name=args.name,
        fmt=args.format,
        audio_only=args.audio_only,
        audio_format=args.audio_format,
        container=args.container,
        codec=args.codec,
        crf=args.crf,
        width=args.width,
        height=args.height,
        aac_adtstoasc=args.aac_adtstoasc,
    )


def video_download_urls(
    urls: list[str],
    opts: DownloadOptions,
    *,
    method: str = "ffmpeg",
    name: str | None = None,
    fmt: str | None = None,
    audio_only: bool = False,
    audio_format: str = "mp3",
    container: str = "mp4",
    codec: str = "copy",
    crf: int = 23,
    width: int | None = None,
    height: int | None = None,
    aac_adtstoasc: bool = False,
) -> DownloadResult:
    """下载一组视频/音频链接 (ffmpeg 直链/m3u8 或 yt-dlp)。返回统一下载结果。

    proxy / timeout / retries / ua / speed_limit 作用于 yt-dlp 分支;
    ffmpeg 直链分支只使用 headers / cookie。
    """
    out_dir = Path(opts.out_dir).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    hdr_str = opts.ffmpeg_headers()

    succeeded = failed = 0
    for url in urls:
        out_name = name or name_from_url(url, "video")
        # 避免 URL 自带扩展名再拼一次 (如 a.mp4 -> a.mp4.mp4)
        stem, url_suffix = os.path.splitext(out_name)
        if stem and url_suffix.lstrip(".").lower() in _VIDEO_EXT:
            out_name = stem
        if method == "yt-dlp":
            # 未指定 --name 时用视频标题命名, 避免所有下载都叫 video.mp4
            if name:
                outtmpl = str(out_dir / (out_name + ".%(ext)s"))
            else:
                outtmpl = str(out_dir / "%(title)s.%(ext)s")
            base_cmd = [*ytdlp_command(), "--no-playlist"]
            ffmpeg_bin = resolve_bin("ffmpeg")
            if ffmpeg_bin:
                base_cmd += ["--ffmpeg-location", str(Path(ffmpeg_bin).parent)]
            if opts.cookies_from_browser:
                base_cmd += ["--cookies-from-browser", opts.cookies_from_browser]
            if opts.cookie_file:
                base_cmd += ["--cookies", normalize_cookie_file(opts.cookie_file)]
            if opts.proxy:
                base_cmd += ["--proxy", opts.proxy]
            if hdr_str:
                base_cmd += ["--add-headers", hdr_str]
            if opts.timeout:
                base_cmd += ["--socket-timeout", str(opts.timeout)]
            if opts.retries:
                base_cmd += ["--retries", str(opts.retries), "--fragment-retries", str(opts.retries)]
            if opts.ua and opts.ua != DEFAULT_UA:
                base_cmd += ["--user-agent", opts.ua]
            if opts.speed_limit:
                base_cmd += ["--limit-rate", _rate_text(opts.speed_limit)]
            if fmt:
                base_cmd += ["-f", fmt]
            if audio_only:
                base_cmd += ["-x", "--audio-format", audio_format]
            base_cmd += ["-o", outtmpl]
            cmd = base_cmd + [url]
        else:
            ffmpeg = require_bin("ffmpeg")
            ext = container
            if audio_only:
                ext = audio_format
            output = out_dir / f"{out_name}.{ext}"
            base_cmd = [ffmpeg, "-y"]
            if hdr_str:
                base_cmd += ["-headers", hdr_str]
            base_cmd += ["-i", url]
            if audio_only:
                codec = {"mp3": "libmp3lame", "m4a": "aac", "wav": "pcm_s16le", "flac": "flac"}[
                    audio_format
                ]
                base_cmd += ["-vn", "-c:a", codec]
                if audio_format == "mp3":
                    base_cmd += ["-q:a", "2"]
            elif codec == "copy":
                base_cmd += ["-c", "copy", "-movflags", "+faststart"]
                if aac_adtstoasc:
                    base_cmd += ["-bsf:a", "aac_adtstoasc"]
            else:
                base_cmd += ["-c:v", codec, "-crf", str(crf), "-preset", "veryfast", "-c:a", "aac"]
            if not audio_only:
                if width and height:
                    base_cmd += ["-vf", f"scale={width}:{height}"]
                elif width:
                    base_cmd += ["-vf", f"scale={width}:-2"]
                elif height:
                    base_cmd += ["-vf", f"scale=-2:{height}"]
            base_cmd += [str(output)]
            cmd = base_cmd
        log(f"\n[下载视频] {url}")
        result = run_command(cmd)

        # 站点要求 Cookie 时 (如抖音), 自动尝试从本机浏览器读取
        if result.returncode != 0 and method == "yt-dlp" and not opts.cookies_from_browser and not opts.cookie_file:
            for browser in ("edge", "chrome", "firefox"):
                if not _browser_available(browser):
                    continue
                if _browser_running(browser):
                    log(f"[提示] {browser} 正在运行, Cookie 数据库被占用, 已跳过。请完全退出后重试。")
                    continue
                log(f"[重试] 使用 {browser} 的 Cookie 重试 ...")
                result = run_command(
                    base_cmd + ["--cookies-from-browser", browser, url]
                )
                if result.returncode == 0:
                    break

        if result.returncode != 0:
            if method == "yt-dlp":
                log(f"[错误] yt-dlp 下载失败 (退出码 {result.returncode})。")
                log("[提示] 该站点可能需要 Cookie 才能解析, 可任选其一:")
                log("       1) 完全关闭浏览器后重试: --cookies-from-browser edge")
                log("       2) 用浏览器扩展导出 cookies.txt 或 JSON: --cookies-file cookies.txt")
                log("       注: Edge/Chrome 新版 Cookie 为 App-Bound 加密, 解密失败时请用方案 2。")
            else:
                log(f"[错误] 下载失败 (退出码 {result.returncode})。若是 m3u8 的 AAC 问题, 试试 --aac-adtstoasc。")
        else:
            log("[完成] 下载成功。")
        if result.returncode == 0:
            succeeded += 1
        else:
            failed += 1

    return DownloadResult(failed == 0 and succeeded > 0, succeeded, failed)


def music_download(
    urls: list[str],
    opts: DownloadOptions,
    *,
    audio_format: str = "mp3",
    audio_quality: str = "0",
    playlist: bool = False,
    name: str | None = None,
    source_format: str | None = None,
    embed_metadata: bool = True,
    embed_thumbnail: bool = True,
    write_thumbnail: bool = False,
    archive: str | None = None,
    detect_preview: bool = True,
) -> DownloadResult:
    """用 yt-dlp 下载音乐, 提取音频并写入标签/封面。"""
    if not ensure_ytdlp():
        return DownloadResult(False)
    ffmpeg_bin = resolve_bin("ffmpeg")
    if not ffmpeg_bin:
        log("[错误] 音乐下载需要 ffmpeg, 请先运行: python CrawlerTool.py config --autodetect")
        return DownloadResult(False)

    out_dir = Path(opts.out_dir).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    hdr_str = opts.ffmpeg_headers()

    if name:
        if playlist:
            outtmpl = str(
                out_dir
                / safe_name(name, "music")
                / "%(playlist_index)02d - %(title)s.%(ext)s"
            )
        else:
            outtmpl = str(out_dir / (safe_name(name, "music") + ".%(ext)s"))
    elif playlist:
        outtmpl = str(
            out_dir
            / "%(playlist_title,album,artist,uploader)s"
            / "%(playlist_index)02d - %(title)s.%(ext)s"
        )
    else:
        outtmpl = str(out_dir / "%(artist,uploader,channel)s - %(title)s.%(ext)s")

    base_cmd = ytdlp_command()
    base_cmd += ["--yes-playlist"] if playlist else ["--no-playlist"]
    base_cmd += ["--ffmpeg-location", str(Path(ffmpeg_bin).parent)]
    if opts.cookies_from_browser:
        base_cmd += ["--cookies-from-browser", opts.cookies_from_browser]
    if opts.cookie_file:
        base_cmd += ["--cookies", normalize_cookie_file(opts.cookie_file)]
    if opts.proxy:
        base_cmd += ["--proxy", opts.proxy]
    if hdr_str:
        base_cmd += ["--add-headers", hdr_str]
    if opts.ua and opts.ua != DEFAULT_UA:
        base_cmd += ["--user-agent", opts.ua]
    if opts.timeout:
        base_cmd += ["--socket-timeout", str(opts.timeout)]
    if opts.retries:
        base_cmd += ["--retries", str(opts.retries), "--fragment-retries", str(opts.retries)]
    if opts.speed_limit:
        base_cmd += ["--limit-rate", _rate_text(opts.speed_limit)]
    base_cmd += ["-f", source_format or "bestaudio/best", "-x", "--audio-format", audio_format]
    if audio_quality and audio_format in ("mp3", "m4a", "opus"):
        base_cmd += ["--audio-quality", str(audio_quality)]
    if embed_metadata:
        base_cmd += ["--embed-metadata"]
    if embed_thumbnail or write_thumbnail:
        base_cmd += ["--convert-thumbnails", "jpg"]
    if embed_thumbnail and audio_format in ("mp3", "m4a", "flac"):
        base_cmd += ["--embed-thumbnail"]
    if write_thumbnail:
        base_cmd += ["--write-thumbnail"]
    if archive:
        archive_path = Path(archive).expanduser()
        archive_path.parent.mkdir(parents=True, exist_ok=True)
        base_cmd += ["--download-archive", str(archive_path)]
    info_path: Path | None = None
    if detect_preview and resolve_bin("ffprobe"):
        fd, info_name = tempfile.mkstemp(prefix="crawler_music_", suffix=".txt")
        os.close(fd)
        info_path = Path(info_name)
        base_cmd += [
            "--print-to-file",
            "after_move:%(duration)s\x1f%(filepath)s\x1f%(title)s",
            str(info_path),
        ]
    base_cmd += ["--windows-filenames", "--no-overwrites", "-o", outtmpl]
    cmd = base_cmd + urls

    log(f"\n[音乐] 下载 {len(urls)} 个链接 -> {out_dir}")
    log(
        f"       格式: {audio_format} | 质量: {audio_quality or '默认'} | "
        f"播放列表: {'是' if playlist else '否'}"
    )
    result = run_command(cmd)

    if result.returncode != 0 and not opts.cookies_from_browser and not opts.cookie_file:
        for browser in ("edge", "chrome", "firefox"):
            if not _browser_available(browser):
                continue
            if _browser_running(browser):
                log(f"[提示] {browser} 正在运行, Cookie 数据库被占用, 已跳过。请完全退出后重试。")
                continue
            log(f"[重试] 使用 {browser} 的 Cookie 重试 ...")
            result = run_command(
                base_cmd + ["--cookies-from-browser", browser] + urls
            )
            if result.returncode == 0:
                break

    if result.returncode != 0:
        log(f"[错误] 音乐下载失败 (退出码 {result.returncode})。")
        log("[提示] 该站点可能需要 Cookie 才能解析, 可任选其一:")
        log("       1) 完全关闭浏览器后重试: --cookies-from-browser edge")
        log("       2) 用浏览器扩展导出 cookies.txt 或 JSON: --cookies-file cookies.txt")
        log("       注: Spotify/Apple Music/Tidal 等有 DRM, 不支持直接下载; 请用 YouTube Music/SoundCloud/Bandcamp 等。")
        if info_path is not None:
            info_path.unlink(missing_ok=True)
        return DownloadResult(False)
    log("[完成] 音乐下载成功。")
    if info_path is not None:
        try:
            _warn_preview_clips(info_path)
        finally:
            info_path.unlink(missing_ok=True)
    return DownloadResult(True, len(urls), 0)


def cmd_music(args: argparse.Namespace) -> None:
    opts = DownloadOptions.from_args(args, out_dir=args.output)
    music_download(
        args.urls,
        opts,
        audio_format=args.audio_format,
        audio_quality=args.quality,
        playlist=args.playlist,
        name=args.name,
        source_format=args.source_format,
        embed_metadata=not args.no_metadata,
        embed_thumbnail=not args.no_cover,
        write_thumbnail=args.write_cover,
        archive=args.archive,
        detect_preview=not args.no_preview_check,
    )


def video_merge(args: argparse.Namespace) -> None:
    ffmpeg = require_bin("ffmpeg")
    output = Path(args.output).expanduser()
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = output.parent / f".crawlertool_merge_{int(time.time())}"
    tmp_dir.mkdir(exist_ok=True)
    try:
        inputs = list(args.files)
        if args.reencode:
            new_inputs = []
            for i, src in enumerate(inputs):
                ts = tmp_dir / f"seg_{i}.ts"
                log(f"[转码] {src} -> ts")
                cmd = [
                    ffmpeg, "-y", "-i", src,
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", str(args.crf),
                    "-c:a", "aac", "-b:a", "128k",
                    "-f", "mpegts", str(ts),
                ]
                if run_command(cmd).returncode != 0:
                    log(f"[错误] 转码失败: {src}")
                    return
                new_inputs.append(ts)
            inputs = new_inputs
        list_file = tmp_dir / "list.txt"
        list_file.write_text(
            "".join(f"file '{str(Path(p).resolve()).replace(chr(92), '/')}'\n" for p in inputs),
            encoding="utf-8",
        )
        cmd = [ffmpeg, "-y", "-f", "concat", "-safe", "0", "-i", str(list_file), "-c", "copy"]
        if output.suffix.lower() in (".mp4", ".mov", ".m4a"):
            cmd += ["-bsf:a", "aac_adtstoasc", "-movflags", "+faststart"]
        cmd += [str(output)]
        log(f"[合并] {len(inputs)} 个文件 -> {output}")
        result = run_command(cmd)
        log("[完成] 合并成功。" if result.returncode == 0 else "[错误] 合并失败。")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def video_convert(args: argparse.Namespace) -> None:
    ffmpeg = require_bin("ffmpeg")
    output = Path(args.output).expanduser()
    output.parent.mkdir(parents=True, exist_ok=True)
    cmd = [ffmpeg, "-y", "-i", args.input, "-c:v", args.codec, "-crf", str(args.crf), "-preset", "veryfast"]
    if args.width and args.height:
        cmd += ["-vf", f"scale={args.width}:{args.height}"]
    elif args.width:
        cmd += ["-vf", f"scale={args.width}:-2"]
    elif args.height:
        cmd += ["-vf", f"scale=-2:{args.height}"]
    if args.fps:
        cmd += ["-r", str(args.fps)]
    cmd += ["-an"] if args.no_audio else ["-c:a", "aac", "-b:a", "128k"]
    cmd += [str(output)]
    log(f"[转码] {args.input} -> {output}")
    result = run_command(cmd)
    log("[完成] 转码成功。" if result.returncode == 0 else "[错误] 转码失败。")


def video_audio(args: argparse.Namespace) -> None:
    ffmpeg = require_bin("ffmpeg")
    output = Path(args.output).expanduser()
    output.parent.mkdir(parents=True, exist_ok=True)
    codec = {"mp3": "libmp3lame", "m4a": "aac", "wav": "pcm_s16le", "flac": "flac"}[args.format]
    cmd = [ffmpeg, "-y", "-i", args.input, "-vn", "-c:a", codec]
    if args.format == "mp3":
        cmd += ["-b:a", args.bitrate]
    elif args.format == "m4a":
        cmd += ["-b:a", args.bitrate]
    cmd += [str(output)]
    log(f"[提取音频] {args.input} -> {output}")
    result = run_command(cmd)
    log("[完成] 提取成功。" if result.returncode == 0 else "[错误] 提取失败。")


def video_info(args: argparse.Namespace) -> None:
    ffprobe = require_bin("ffprobe")
    cmd = [
        ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(args.input)
    ]
    result = run_command(cmd, capture=True)
    if result.returncode != 0:
        log(f"[错误] ffprobe 失败: {result.stderr.strip()}")
        return
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        log(f"[错误] 解析 ffprobe 输出失败: {exc}")
        return
    fmt = data.get("format", {})
    log(f"文件: {args.input}")
    log(f"时长: {float(fmt.get('duration', 0)):.1f} 秒")
    log(f"大小: {human_size(int(fmt.get('size', 0)))}")
    log(f"码率: {human_size(int(fmt.get('bit_rate', 0)))}/s")
    log("流信息:")
    for stream in data.get("streams", []):
        kind = stream.get("codec_type")
        codec = stream.get("codec_name")
        if kind == "video":
            log(f"  [视频] {codec}  {stream.get('width')}x{stream.get('height')}  "
                f"{stream.get('r_frame_rate')} fps")
        elif kind == "audio":
            log(f"  [音频] {codec}  {stream.get('sample_rate')} Hz  "
                f"{stream.get('channels')} 声道")
        else:
            log(f"  [{kind}] {codec}")


# ============================ 命令: auto (自动分析网址) ============================
_VIDEO_EXT = (
    "mp4", "webm", "mkv", "flv", "mov", "avi", "m4v", "ts", "m3u8", "mpd",
    "mp3", "m4a", "aac", "wav", "flac", "ogg",
)
_STREAM_EXT = ("m3u8", "mpd")
_HTML_EXT = ("html", "htm", "shtml", "xhtml")
# 这些站点页面里通常没有直链, 需要 yt-dlp 解析
_VIDEO_SITES = (
    "bilibili.com", "b23.tv",
    "youtube.com", "youtu.be",
    "douyin.com", "iesdouyin.com",
    "tiktok.com",
    "kuaishou.com",
    "x.com", "twitter.com",
    "vimeo.com",
    "weibo.com", "weibo.cn",
    "iqiyi.com", "youku.com", "mgtv.com", "v.qq.com",
    "dailymotion.com",
    "twitch.tv",
    "acfun.cn",
    "ixigua.com",
)
_VIDEO_RE = re.compile(
    r'https?://[^\s"\'<>]+?\.(?:' + "|".join(_VIDEO_EXT) + r')(?:\?[^\s"\'<>]*)?', re.I
)

_KIND_LABELS = {
    "image": "图片",
    "video": "视频/音频",
    "stream": "流媒体 (m3u8/mpd)",
    "page": "网页 (需要解析其中的媒体)",
    "file": "普通文件",
    "unknown": "未知",
}


def _url_ext(url: str) -> str:
    path = urlparse(url).path
    if "." not in os.path.basename(path):
        return ""
    return path.rsplit(".", 1)[-1].lower()


# 这些音乐站点可由 yt-dlp 解析; Spotify/Apple Music/Tidal 等有 DRM, 不在其中
_MUSIC_SITES = (
    "music.youtube.com",
    "soundcloud.com",
    "bandcamp.com",
    "mixcloud.com",
    "audiomack.com",
    "jamendo.com",
    "music.163.com",
)

_DRM_MUSIC_SITES = (
    "spotify.com",
    "music.apple.com",
    "tidal.com",
    "music.amazon.com",
)


def _is_video_site(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == site or host.endswith("." + site) for site in _VIDEO_SITES)


def _is_music_site(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == site or host.endswith("." + site) for site in _MUSIC_SITES)


def _is_drm_music_site(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == site or host.endswith("." + site) for site in _DRM_MUSIC_SITES)


def _is_douyin(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == site or host.endswith("." + site) for site in ("douyin.com", "iesdouyin.com"))


_MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)


def ytdlp_available() -> bool:
    """yt-dlp 是否可用: Python 模块, 或同目录/PATH 里的 yt-dlp 可执行文件。"""
    if importlib.util.find_spec("yt_dlp") is not None:
        return True
    if any((APP_DIR / name).is_file() for name in ("yt-dlp.exe", "yt-dlp")):
        return True
    return shutil.which("yt-dlp") is not None


def ytdlp_command() -> list[str]:
    """返回调用 yt-dlp 的命令前缀; 打包成 exe 后优先用同目录的 yt-dlp。"""
    if getattr(sys, "frozen", False):
        for name in ("yt-dlp.exe", "yt-dlp"):
            candidate = APP_DIR / name
            if candidate.is_file():
                return [str(candidate)]
        found = shutil.which("yt-dlp")
        if found:
            return [found]
    return [sys.executable, "-m", "yt_dlp"]


def ensure_ytdlp() -> bool:
    """检查 yt-dlp 是否可用 (不自动安装, 便于打包)。"""
    if ytdlp_available():
        return True
    log("[依赖] 未找到 yt-dlp, 无法下载视频/音乐。")
    log("       请先安装: python -m pip install -r requirements.txt")
    log("       或: python -m pip install yt-dlp")
    return False


def normalize_cookie_file(path: str) -> str:
    """yt-dlp 只认 Netscape 格式; 若是浏览器扩展导出的 JSON, 自动转换。"""
    p = Path(path).expanduser()
    if not p.is_file():
        log(f"[Cookie] 找不到 Cookie 文件: {p}")
        return path
    try:
        raw = p.read_text(encoding="utf-8-sig")
    except Exception:  # noqa: BLE001
        return path
    if raw.lstrip()[:1] not in ("[", "{"):
        return path  # 已经是 Netscape 或其它格式
    try:
        data = json.loads(raw)
    except Exception:  # noqa: BLE001
        return path
    if isinstance(data, dict):
        data = data.get("cookies", data)
    if not isinstance(data, list):
        return path

    lines = ["# Netscape HTTP Cookie File", "# Converted from JSON by CrawlerTool", ""]
    count = 0
    for item in data:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        if not name:
            continue
        domain = str(item.get("domain", "") or "").strip()
        if not domain:
            continue
        host_only = item.get("hostOnly")
        if host_only is None:
            host_only = not domain.startswith(".")
        host_only = bool(host_only)
        flag = "FALSE" if host_only else "TRUE"

        cpath = str(item.get("path", "/") or "/")
        secure = item.get("secure", False)
        if isinstance(secure, str):
            secure = secure.strip().lower() in ("1", "true", "yes")
        exp = item.get("expirationDate", item.get("expires", item.get("expiration", 0)))
        try:
            exp = int(float(exp)) if exp not in (None, "") else 0
        except (TypeError, ValueError):
            exp = 0
        if exp < 0:
            exp = 0

        value = str(item.get("value", "")).replace("\t", " ").replace("\r", "").replace("\n", "")
        lines.append(f"{domain}\t{flag}\t{cpath}\t{'TRUE' if secure else 'FALSE'}\t{exp}\t{name}\t{value}")
        count += 1

    if not count:
        return path
    out = (
        Path(tempfile.gettempdir())
        / f"crawler_cookies_{hashlib.md5(str(p.resolve()).encode('utf-8')).hexdigest()[:8]}.txt"
    )
    try:
        out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        log(f"[Cookie] JSON 转换失败: {exc}")
        return path
    log(f"[Cookie] 已将 JSON 转换为 Netscape 格式: {out} ({count} 条)")
    return str(out)


def _parse_cookie_string(cookie: str | None) -> dict[str, str]:
    """把 "a=1; b=2" 形式的 Cookie 字符串转成字典。"""
    result: dict[str, str] = {}
    for part in (cookie or "").split(";"):
        if "=" not in part:
            continue
        key, value = part.split("=", 1)
        key = key.strip()
        if key:
            result[key] = value.strip()
    return result


def load_cookie_dict(
    path: str | None, domains: tuple[str, ...] | None = None
) -> dict[str, str]:
    """读取 JSON / Netscape Cookie 文件, 返回 {name: value}。

    domains 非空时只保留域名中包含这些关键字的 Cookie。
    """
    if not path:
        return {}
    p = Path(path).expanduser()
    if not p.is_file():
        return {}
    try:
        raw = p.read_text(encoding="utf-8-sig", errors="ignore")
    except Exception:  # noqa: BLE001
        return {}

    def keep(domain: str) -> bool:
        if not domains or not domain:
            return True
        low = domain.lower()
        return any(key in low for key in domains)

    if raw.lstrip()[:1] in ("[", "{"):
        try:
            data = json.loads(raw)
        except Exception:  # noqa: BLE001
            return {}
        if isinstance(data, dict):
            data = data.get("cookies", data)
        if not isinstance(data, list):
            return {}
        result: dict[str, str] = {}
        for item in data:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name", "")).strip()
            domain = str(item.get("domain", "") or "")
            if name and keep(domain):
                result[name] = str(item.get("value", ""))
        return result

    result = {}
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        elif not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 7 and keep(parts[0]):
            result[parts[5]] = parts[6]
    return result


def _douyin_aweme_id(url: str, session: requests.Session, timeout: float) -> str:
    """从抖音网址中取出作品 ID, 支持 v.douyin.com 短链。"""
    match = re.search(r"/(?:video|note)/(\d{6,})", url)
    if match:
        return match.group(1)
    match = re.search(r"[?&](?:modal_id|aweme_id)=(\d{6,})", url)
    if match:
        return match.group(1)
    try:
        r = session.get(
            url, headers={"User-Agent": _MOBILE_UA}, allow_redirects=True, timeout=timeout, stream=True
        )
        final_url = r.url
        r.close()
    except Exception:  # noqa: BLE001
        return ""
    match = re.search(r"/(?:video|note)/(\d{6,})", final_url)
    return match.group(1) if match else ""


def douyin_extract(
    url: str,
    session: requests.Session,
    *,
    cookie_file: str | None = None,
    cookie: str | None = None,
    timeout: float = 30.0,
) -> dict | None:
    """通过移动端分享页解析抖音视频 (需要 Cookie), 返回标题与播放地址。

    抖音网页版 detail 接口需要 a_bogus / x-secsdk 签名, 但移动端分享页
    `iesdouyin.com/share/video/<id>/` 的 _ROUTER_DATA 里仍带有 play_addr,
    再用 aweme.snssdk.com 的 play 接口换取无水印 CDN 地址。
    """
    aweme_id = _douyin_aweme_id(url, session, timeout)
    if not aweme_id:
        log("[抖音] 无法从网址中识别作品 ID。")
        return None

    cookies = load_cookie_dict(cookie_file, domains=("douyin", "snssdk", "bytedance"))
    cookies.update(_parse_cookie_string(cookie))

    share_url = f"https://www.iesdouyin.com/share/video/{aweme_id}/"
    try:
        r = session.get(
            share_url,
            headers={"User-Agent": _MOBILE_UA, "Referer": "https://www.douyin.com/"},
            cookies=cookies or None,
            timeout=timeout,
        )
        r.raise_for_status()
    except Exception as exc:  # noqa: BLE001
        log(f"[抖音] 分享页访问失败: {exc}")
        return None

    html = r.content.decode("utf-8", errors="ignore")
    marker = html.find("_ROUTER_DATA")
    if marker < 0:
        log("[抖音] 分享页结构已变化, 未找到 _ROUTER_DATA。")
        return None
    start = html.find("{", marker)
    if start < 0:
        log("[抖音] 分享页数据格式异常。")
        return None
    try:
        data, _ = json.JSONDecoder().raw_decode(html[start:])
    except Exception as exc:  # noqa: BLE001
        log(f"[抖音] 解析分享页数据失败: {exc}")
        return None

    page = (data.get("loaderData") or {}).get("video_(id)/page") or {}
    items = (page.get("videoInfoRes") or {}).get("item_list") or []
    if not items:
        log("[抖音] 分享页没有返回视频信息: Cookie 缺失或已失效。")
        return None

    item = items[0]
    video = item.get("video") or {}
    play_addr = video.get("play_addr") or {}
    video_id = str(play_addr.get("uri") or "")
    url_list = play_addr.get("url_list") or []
    playwm_url = str(url_list[0]) if url_list else ""
    if not playwm_url and video_id:
        playwm_url = (
            "https://aweme.snssdk.com/aweme/v1/playwm/"
            f"?line=0&ratio=720p&video_id={video_id}"
        )
    if not playwm_url:
        log("[抖音] 未找到播放地址。")
        return None

    # playwm 带水印; 换成 play 得到无水印版本 (两者都会 302 到 CDN)
    # 先请求 1080p, 失败再退回 720p / 带水印地址
    play_url = playwm_url.replace("/playwm/", "/play/").replace("ratio=720p", "ratio=1080p")
    play_720_url = playwm_url.replace("/playwm/", "/play/")

    # 图文作品: url_list 通常无水印; download_url_list 的模板里带 -water (抖音号水印)
    images: list[str] = []
    for image in item.get("images") or []:
        if not isinstance(image, dict):
            continue
        candidates = [*(image.get("url_list") or []), *(image.get("download_url_list") or [])]
        for candidate in candidates:
            text = str(candidate)
            if "-water" in text or "watermark" in text:
                continue
            images.append(text)
            break

    return {
        "aweme_id": aweme_id,
        "title": str(item.get("desc") or f"douyin_{aweme_id}"),
        "author": str((item.get("author") or {}).get("nickname") or ""),
        "video_id": video_id,
        "play_url": play_url,
        "play_720_url": play_720_url,
        "playwm_url": playwm_url,
        "images": images,
    }


_IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".bmp", ".avif")


def _image_suffix(url: str) -> str:
    """从图片地址推断扩展名, 识别不了就用 .jpg。"""
    suffix = Path(urlparse(url).path).suffix.lower()
    return suffix if suffix in _IMAGE_SUFFIXES else ".jpg"


def douyin_save_images(images: list[str], out_dir: Path, opts: DownloadOptions) -> int:
    """把图文作品的图片按 001.jpg / 002.webp 顺序并发下载, 返回成功张数。"""
    if not images:
        return 0
    names = [f"{index:03d}{_image_suffix(url)}" for index, url in enumerate(images, 1)]
    result = download_image_list(images, replace(opts, out_dir=out_dir), names=names)
    return result.succeeded


def douyin_sec_uid(url: str) -> str:
    """从抖音主页网址提取 sec_uid。"""
    match = re.search(r"/user/([A-Za-z0-9_\-]+)", url)
    return match.group(1) if match else ""


def douyin_user_videos(
    sec_uid: str,
    session,
    *,
    cookie_file: str | None = None,
    cookie: str | None = None,
    timeout: float = 30.0,
    limit: int = 0,
) -> list[dict[str, str]]:
    """尝试列出抖音主页作品, 返回 [{"aweme_id", "title"}]。

    limit > 0 时最多返回 limit 条; 0 表示全部。
    抖音主页列表接口需要 _signature / a_bogus 签名, 未带签名时通常返回
    status_code=11110 (shark_fail_1), 此时返回已拿到的部分并给出提示。
    """
    cookies = load_cookie_dict(cookie_file, domains=("douyin", "snssdk", "bytedance"))
    cookies.update(_parse_cookie_string(cookie))
    headers = {
        "User-Agent": _MOBILE_UA,
        "Referer": f"https://www.iesdouyin.com/share/user/{sec_uid}",
    }
    videos: list[dict[str, str]] = []
    seen: set[str] = set()
    cursor = 0
    while True:
        params = {
            "sec_uid": sec_uid,
            "count": 21,
            "max_cursor": cursor,
            "aid": 1128,
        }
        try:
            response = session.get(
                "https://www.iesdouyin.com/web/api/v2/aweme/post/",
                params=params,
                headers=headers,
                cookies=cookies or None,
                timeout=timeout,
            )
            data = response.json()
        except Exception as exc:  # noqa: BLE001
            log(f"[抖音] 主页列表请求失败: {exc}")
            return videos

        code = data.get("status_code")
        if code not in (0, None):
            log(f"[抖音] 主页列表接口被限制 (status_code={code}, {data.get('status_msg') or ''})。")
            return videos

        items = data.get("aweme_list") or []
        for item in items:
            aweme_id = str(item.get("aweme_id") or "")
            if not aweme_id or aweme_id in seen:
                continue
            seen.add(aweme_id)
            videos.append({
                "aweme_id": aweme_id,
                "title": (item.get("desc") or f"douyin_{aweme_id}").strip(),
            })
            if limit and len(videos) >= limit:
                return videos

        if not items or not data.get("has_more"):
            return videos
        next_cursor = data.get("max_cursor") or 0
        if not next_cursor or next_cursor == cursor:
            return videos
        cursor = next_cursor


def edge_binary() -> str | None:
    """查找本机 Edge/Chrome 可执行文件 (无头渲染抖音主页用)。"""
    candidates = [
        Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
        / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        / "Microsoft/Edge/Application/msedge.exe",
        Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/Edge/Application/msedge.exe",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return shutil.which("msedge") or shutil.which("chrome")


def _douyin_links_from_html(html: str, limit: int = 0) -> list[dict[str, str]]:
    """从抖音主页 DOM 里提取作品链接 (去重, 可按 limit 截断)。"""
    soup = BeautifulSoup(html, "html.parser")
    videos: list[dict[str, str]] = []
    seen: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        match = re.search(r"/(?:video|note)/(\d{6,})", anchor["href"])
        if not match:
            continue
        aweme_id = match.group(1)
        if aweme_id in seen:
            continue
        seen.add(aweme_id)
        title = anchor.get_text(" ", strip=True) or f"douyin_{aweme_id}"
        videos.append({"aweme_id": aweme_id, "title": title})
        if limit and len(videos) >= limit:
            break
    return videos


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _CdpSocket:
    """极简 WebSocket 客户端, 只用于驱动本地 Edge 的 CDP。"""

    def __init__(self, url: str, timeout: float = 20.0):
        parsed = urlparse(url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        self.sock = socket.create_connection((host, port), timeout=timeout)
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
                raise RuntimeError("WebSocket 握手失败")
            response += chunk
        if b" 101 " not in response.split(b"\r\n", 1)[0]:
            raise RuntimeError("WebSocket 握手被拒绝")
        self._buffer = b""

    def _read_exact(self, size: int) -> bytes:
        while len(self._buffer) < size:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise RuntimeError("WebSocket 连接已断开")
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
        self.sock.sendall(bytes(header) + masked)

    def send(self, text: str) -> None:
        self._send_frame(text.encode("utf-8"))

    def recv(self) -> str:
        while True:
            first, second = self._read_exact(2)
            opcode = first & 0x0F
            masked = bool(second & 0x80)
            size = second & 0x7F
            if size == 126:
                size = struct.unpack(">H", self._read_exact(2))[0]
            elif size == 127:
                size = struct.unpack(">Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if masked else b""
            payload = self._read_exact(size)
            if masked:
                payload = bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))
            if opcode == 0x8:
                raise RuntimeError("WebSocket 已关闭")
            if opcode == 0x9:
                self._send_frame(payload, opcode=0xA)
                continue
            if opcode in (0x1, 0x2):
                return payload.decode("utf-8", "replace")

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


class _Cdp:
    def __init__(self, ws_url: str, timeout: float = 20.0):
        self.ws = _CdpSocket(ws_url, timeout=timeout)
        self.next_id = 0

    def call(self, method: str, **params):
        self.next_id += 1
        call_id = self.next_id
        self.ws.send(json.dumps({"id": call_id, "method": method, "params": params}))
        while True:
            message = json.loads(self.ws.recv())
            if message.get("id") != call_id:
                continue
            if message.get("error"):
                raise RuntimeError(str(message["error"]))
            return message.get("result") or {}

    def evaluate(self, expression: str):
        result = self.call("Runtime.evaluate", expression=expression, returnByValue=True)
        return (result.get("result") or {}).get("value")

    def close(self) -> None:
        self.ws.close()


def _wait_debug_target(port: int, timeout: float) -> str:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            response = requests.get(f"http://127.0.0.1:{port}/json/list", timeout=1)
            tabs = response.json()
        except Exception:  # noqa: BLE001
            tabs = []
        for tab in tabs:
            if tab.get("type") == "page" and tab.get("webSocketDebuggerUrl"):
                return str(tab["webSocketDebuggerUrl"])
        time.sleep(0.3)
    return ""


_DOUYIN_SCROLL_JS = """(() => {
  const list = document.querySelector("[data-e2e='scroll-list']");
  let el = list;
  while (el && el !== document.body) {
    const oy = getComputedStyle(el).overflowY;
    if ((oy === 'auto' || oy === 'scroll') && el.scrollHeight > el.clientHeight + 20) break;
    el = el.parentElement;
  }
  const target = el || document.scrollingElement || document.documentElement;
  target.scrollTop = target.scrollHeight;
  window.scrollTo(0, document.documentElement.scrollHeight);
  return Math.round(target.scrollTop);
})()"""


def douyin_user_videos_headless(
    sec_uid: str,
    *,
    limit: int = 0,
    wait: float = 30.0,
    cookie_file: str | None = None,
    cookie: str | None = None,
) -> list[dict[str, str]]:
    """用无头 Edge + CDP 渲染并滚动抖音主页, 取出全部作品链接。

    不弹窗口、不占用鼠标; 通过滚动触发懒加载, 直到数量稳定或达到 limit。
    需要 Cookie 才会加载完整列表 (未登录时抖音只返回首屏约 26 个)。
    """
    browser = edge_binary()
    if not browser:
        log("[抖音] 未找到 Edge/Chrome, 无法用无头浏览器枚举主页。")
        return []

    profile = Path(tempfile.mkdtemp(prefix="crawler_edge_"))
    port = _free_port()
    cmd = [
        browser,
        "--headless=new",
        "--disable-gpu",
        "--no-first-run",
        "--no-default-browser-check",
        "--remote-allow-origins=*",
        "--window-size=1400,1000",
        f"--user-data-dir={profile}",
        f"--remote-debugging-port={port}",
        "about:blank",
    ]
    log("[抖音] 正在用无头 Edge 渲染主页并滚动加载 (不占用鼠标) ...")
    proc = subprocess.Popen(
        cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    cdp: _Cdp | None = None
    try:
        ws_url = _wait_debug_target(port, timeout=min(20.0, wait))
        if not ws_url:
            log("[抖音] 无头浏览器调试端口未就绪。")
            return []
        cdp = _Cdp(ws_url)
        cdp.call("Page.enable")
        cdp.call("Runtime.enable")
        cookies = load_cookie_dict(
            cookie_file, domains=("douyin", "snssdk", "bytedance")
        )
        cookies.update(_parse_cookie_string(cookie))
        if cookies:
            try:
                cdp.call("Network.enable")
                for name, value in cookies.items():
                    cdp.call(
                        "Network.setCookie",
                        name=name,
                        value=str(value),
                        domain=".douyin.com",
                        path="/",
                    )
                log(f"[抖音] 已向无头浏览器注入 {len(cookies)} 个 Cookie。")
            except Exception as exc:  # noqa: BLE001
                log(f"[抖音] Cookie 注入失败: {exc}")
        else:
            log("[提示] 未提供 Cookie, 无头浏览器可能只加载首屏部分作品。")
        # 无头窗口默认可能 0x0, 不设置视口时作品网格不会渲染
        try:
            cdp.call(
                "Emulation.setDeviceMetricsOverride",
                width=1400,
                height=1000,
                deviceScaleFactor=1,
                mobile=False,
            )
        except Exception:  # noqa: BLE001
            pass
        cdp.call("Page.navigate", url=f"https://www.douyin.com/user/{sec_uid}")
        time.sleep(3)

        html = ""
        previous = -1
        stable = 0
        deadline = time.time() + wait
        while time.time() < deadline:
            html = str(cdp.evaluate("document.documentElement.outerHTML") or "")
            count = len(_douyin_links_from_html(html, 0))
            if limit and count >= limit:
                break
            if count and count == previous:
                # 连续多次没有新作品才认为到底; 0 个时继续等首屏渲染
                stable += 1
                if stable >= 4:
                    break
            elif count != previous:
                stable = 0
                previous = count
                if count:
                    log(f"[抖音] 已识别 {count} 个作品, 继续滚动 ...")
            cdp.evaluate(_DOUYIN_SCROLL_JS)
            time.sleep(1.2)
    except Exception as exc:  # noqa: BLE001
        log(f"[抖音] 无头浏览器操作失败: {exc}")
        return []
    finally:
        if cdp is not None:
            cdp.close()
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
        shutil.rmtree(profile, ignore_errors=True)

    if len(html) < 5000:
        log("[抖音] 无头浏览器没有返回页面内容 (可能被风控)。")
        return []

    videos = _douyin_links_from_html(html, limit)
    log(f"[抖音] 滚动加载后共识别 {len(videos)} 个作品。")
    return videos


def _browser_available(browser: str) -> bool:
    """检查本机是否安装了对应浏览器 (有配置目录)。"""
    if os.name != "nt":
        return True
    local = os.environ.get("LOCALAPPDATA", "")
    roaming = os.environ.get("APPDATA", "")
    roots = {
        "edge": os.path.join(local, r"Microsoft\Edge\User Data"),
        "chrome": os.path.join(local, r"Google\Chrome\User Data"),
        "brave": os.path.join(local, r"BraveSoftware\Brave-Browser\User Data"),
        "firefox": os.path.join(roaming, r"Mozilla\Firefox\Profiles"),
    }
    return os.path.isdir(roots.get(browser, ""))


def _browser_running(browser: str) -> bool:
    """粗略判断浏览器是否在运行 (运行中时 Cookie 数据库会被锁住)。"""
    exe = {"edge": "msedge", "chrome": "chrome", "firefox": "firefox", "brave": "brave"}.get(
        browser, browser
    )
    try:
        if os.name == "nt":
            out = subprocess.run(
                ["tasklist", "/FI", f"IMAGENAME eq {exe}.exe", "/NH"],
                capture_output=True, text=True, errors="ignore",
            ).stdout
        else:
            out = subprocess.run(["pgrep", "-f", exe], capture_output=True, text=True).stdout
        return exe.lower() in (out or "").lower()
    except Exception:  # noqa: BLE001
        return False


def analyze_url(url: str, session: requests.Session, timeout: float) -> dict:
    """探测网址类型, 返回 {kind, content_type, filename, size, final_url}。

    kind: image / video / stream / page / file
    判定顺序: Content-Type 优先, 其次看 URL 或 Content-Disposition 的扩展名。
    与 probe_download 的分工: 这里先 HEAD 再退 GET, 只判断类型, 不关心分块能力。
    """
    info = {
        "url": url,
        "final_url": url,
        "content_type": "",
        "filename": name_from_url(url),
        "size": 0,
        "kind": "unknown",
    }

    resp = None
    is_attachment = False
    try:
        resp = session.head(url, allow_redirects=True, timeout=timeout)
        # HEAD 被拒或没给类型时, 退回流式 GET 只读响应头
        if resp.status_code >= 400 or not resp.headers.get("Content-Type"):
            resp.close()
            resp = None
    except Exception:  # noqa: BLE001
        resp = None
    if resp is None:
        resp = session.get(url, stream=True, allow_redirects=True, timeout=timeout)

    try:
        ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        info["content_type"] = ctype
        info["final_url"] = resp.url
        try:
            info["size"] = int(resp.headers.get("Content-Length", 0) or 0)
        except (TypeError, ValueError):
            info["size"] = 0
        cd = resp.headers.get("Content-Disposition", "")
        is_attachment = cd.strip().lower().startswith("attachment")
        match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', cd, re.I)
        if match:
            info["filename"] = safe_name(match.group(1), info["filename"])
    finally:
        resp.close()

    exts = {_url_ext(info["final_url"]), os.path.splitext(info["filename"])[1].lstrip(".").lower()}
    exts.discard("")

    if ctype.startswith("image/") or exts & set(_IMG_EXT):
        kind = "image"
    elif "mpegurl" in ctype or "dash+xml" in ctype or exts & set(_STREAM_EXT):
        kind = "stream"
    elif ctype.startswith(("video/", "audio/")) or exts & set(_VIDEO_EXT):
        kind = "video"
    elif (ctype in ("text/html", "application/xhtml+xml") or exts & set(_HTML_EXT)) and not is_attachment:
        kind = "page"
    else:
        # 有 Content-Type 或扩展名但都不是媒体/网页 -> 普通文件; 都没有则按文件处理
        kind = "file"
    info["kind"] = kind
    return info


def extract_video_urls(html: str, base_url: str) -> list[str]:
    """从网页中提取视频/音频直链 (video/source/audio 标签 + 文本中的媒体链接)。"""
    found: list[str] = []

    def add(u: str) -> None:
        if not u:
            return
        u = u.strip()
        if u.startswith(("data:", "blob:", "javascript:")):
            return
        u = urljoin(base_url, u)
        if urlparse(u).scheme in ("http", "https"):
            found.append(u)

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.find_all(["video", "audio", "source"]):
        for attr in ("src", "data-src", "data-url"):
            add(tag.get(attr, ""))

    # 很多站点的 m3u8 藏在 JS 字符串里, 转义斜杠需要还原
    text = html.replace("\\/", "/")
    for match in _VIDEO_RE.findall(text):
        add(match)

    result, seen = [], set()
    for u in found:
        if u not in seen:
            seen.add(u)
            result.append(u)
    return result


def scrape_page_media(
    url: str,
    session: requests.Session,
    opts: DownloadOptions,
    args: argparse.Namespace,
) -> None:
    """抓取网页, 下载其中的图片和视频/音频。"""
    log("[解析] 正在抓取网页内容 ...")
    r = session.get(url, timeout=opts.timeout)
    r.raise_for_status()
    r.encoding = r.apparent_encoding or r.encoding

    exts = {e.strip().lower().lstrip(".") for e in args.ext.split(",") if e.strip()} or set(_IMG_EXT)
    images = [] if args.videos_only else extract_image_urls(r.text, r.url, exts)
    videos = [] if args.images_only else extract_video_urls(r.text, r.url)
    if args.limit > 0:
        images = images[: args.limit]
        videos = videos[: args.limit]

    log(f"       发现 {len(images)} 张图片, {len(videos)} 个视频/音频链接")
    if images:
        download(
            "images",
            images,
            replace(opts, out_dir=opts.out_dir / "images"),
        )
    if videos:
        download(
            "media",
            videos,
            replace(opts, out_dir=opts.out_dir / "videos"),
            method=args.method,
            audio_only=args.audio_only,
            audio_format=args.audio_format,
            aac_adtstoasc=any(u.lower().split("?")[0].endswith((".m3u8", ".mpd")) for u in videos),
        )
    if not images and not videos:
        log("[提示] 页面中没有找到可下载的图片或视频。")
        log(f"       若是需要登录/JS 渲染的站点, 可试试: python {Path(__file__).name} video download {url} --method yt-dlp")


def first_url(text: str) -> str:
    """从分享口令/整段文字中取出第一个网址, 并去掉末尾中文标点。"""
    match = re.search(r"https?://[^\s\"'<>]+", text or "")
    if not match:
        return ""
    return match.group(0).rstrip("，。！？；：、）】》」』》.,;:!?)")


def cmd_auto(args: argparse.Namespace) -> None:
    opts = DownloadOptions.from_args(args)
    session = opts.session()
    out_dir = opts.out_dir

    for raw in args.urls:
        # 支持直接粘贴抖音分享口令: 自动取出其中的短链
        url = first_url(raw) or raw.strip()
        log(f"\n[分析] {url}")
        try:
            info = analyze_url(url, session, args.timeout)
        except Exception as exc:  # noqa: BLE001
            log(f"[错误] 无法访问网址: {exc}")
            continue

        url_opts = opts

        kind = info["kind"]
        size_text = human_size(info["size"]) if info["size"] else "未知"
        log(f"       类型: {_KIND_LABELS.get(kind, kind)}")
        log(f"       Content-Type: {info['content_type'] or '未知'}")
        log(f"       大小: {size_text}")
        log(f"       文件名: {info['filename']}")

        if _is_drm_music_site(info["final_url"]):
            log("[提示] 该音乐站点有 DRM 保护, yt-dlp 无法直接下载。")
            log("       请改用 YouTube Music / SoundCloud / Bandcamp / Mixcloud 等来源。")
            continue

        music_site = _is_music_site(info["final_url"]) and args.method != "ffmpeg"
        if music_site and not args.images_only:
            log("       [音乐] 检测到音乐站点, 将按音频下载 (含标签/封面)")

        # 抖音主页: 批量下载该用户的作品
        if _is_douyin(info["final_url"]) and not args.images_only:
            sec_uid = douyin_sec_uid(info["final_url"])
            if sec_uid:
                if not url_opts.cookie_file and not url_opts.cookie:
                    log("[提示] 抖音需要 Cookie, 当前没有任何可用 Cookie。")
                    log("       请加 --cookies-file <浏览器导出的 JSON 或 cookies.txt>, 或 --cookie '...'")
                    continue
                limit = max(0, int(getattr(args, "douyin_limit", 0) or 0))
                log(f"       [抖音] 主页批量下载 (数量: {'全部' if not limit else limit})")
                videos = douyin_user_videos(
                    sec_uid,
                    session,
                    cookie_file=url_opts.cookie_file,
                    cookie=url_opts.cookie,
                    timeout=args.timeout,
                    limit=limit,
                )
                if not videos:
                    log("[抖音] 接口被限制, 改用无头 Edge 渲染主页 ...")
                    videos = douyin_user_videos_headless(
                        sec_uid,
                        limit=limit,
                        cookie_file=url_opts.cookie_file,
                        cookie=url_opts.cookie,
                    )
                if not videos:
                    log("[提示] 未取到主页作品列表: 抖音该接口需要签名, 无头浏览器也未拿到。")
                    log("       可把主页里要下载的视频链接一起粘贴给 auto (支持一次多个网址)。")
                    continue
                log(f"[抖音] 共 {len(videos)} 个作品")
                if args.dry_run:
                    for idx, item in enumerate(videos, 1):
                        log(f"       {idx:03d}. {item['title']}  ({item['aweme_id']})")
                    log("       [dry-run] 仅分析, 不下载。")
                    continue
                referer_opts = replace(
                    url_opts,
                    headers={**url_opts.headers, "Referer": "https://www.douyin.com/"},
                )
                done = skipped = 0
                for idx, item in enumerate(videos, 1):
                    detail = douyin_extract(
                        f"https://www.douyin.com/video/{item['aweme_id']}",
                        session,
                        cookie_file=url_opts.cookie_file,
                        cookie=url_opts.cookie,
                        timeout=args.timeout,
                    )
                    if not detail:
                        log(f"[跳过] {idx:03d}/{len(videos)} 解析失败: {item['title']}")
                        continue
                    log(f"[下载 {idx:03d}/{len(videos)}] {detail['title']}")

                    images = detail.get("images") or []
                    if images and not args.videos_only and not args.audio_only:
                        post_dir = url_opts.out_dir / safe_name(
                            f"{idx:03d} - {detail['title']}", f"douyin_{item['aweme_id']}"
                        )
                        saved = douyin_save_images(images, post_dir, referer_opts)
                        if saved:
                            done += 1
                            log(f"[抖音] {idx:03d} 图文: {saved}/{len(images)} 张 -> {post_dir}")
                        else:
                            log(f"[失败] {idx:03d} 图文图片全部下载失败: {detail['title']}")
                        continue
                    if images:
                        log(f"[跳过] {idx:03d} 图文作品 (已指定 --videos-only/--audio-only)")
                        skipped += 1
                        continue

                    name = safe_name(
                        f"{idx:03d} - {detail['title']}", f"douyin_{item['aweme_id']}"
                    )
                    for play_url in (
                        detail["play_url"],
                        detail["play_720_url"],
                        detail["playwm_url"],
                    ):
                        if not play_url:
                            continue
                        if video_download_urls(
                            [play_url],
                            referer_opts,
                            method="ffmpeg",
                            name=name,
                            audio_only=args.audio_only,
                            audio_format=args.audio_format,
                        ):
                            done += 1
                            break
                    else:
                        log(f"[失败] {idx:03d} 所有播放地址都失败: {detail['title']}")
                log(f"[抖音] 主页下载完成: 成功 {done}/{len(videos)}"
                    + (f", 跳过 {skipped} 个图文" if skipped else ""))
                continue

        # 抖音网页接口需要 a_bogus / x-secsdk 签名, 优先用移动端分享页解析
        douyin_info = None
        if _is_douyin(info["final_url"]) and kind in ("page", "video") and not args.images_only:
            if not url_opts.cookie_file and not url_opts.cookie:
                log("[提示] 抖音需要 Cookie, 当前没有任何可用 Cookie。")
                log("       请加 --cookies-file <浏览器导出的 JSON 或 cookies.txt>, 或 --cookie '...'")
            else:
                douyin_info = douyin_extract(
                    info["final_url"],
                    session,
                    cookie_file=url_opts.cookie_file,
                    cookie=url_opts.cookie,
                    timeout=args.timeout,
                )
                if douyin_info:
                    log(f"       [抖音] 已解析: {douyin_info['title']}")
                else:
                    log("[提示] 抖音分享页解析失败, 尝试 yt-dlp ...")

        # auto: 音乐/视频站优先用 yt-dlp, 其余走 ffmpeg 直链
        method = args.method
        if method == "auto":
            if music_site:
                method = "yt-dlp"
            else:
                method = "yt-dlp" if _is_video_site(info["final_url"]) else "ffmpeg"
        if douyin_info:
            pass
        elif music_site and kind in ("video", "stream", "page"):
            log("       策略: 音乐下载 (yt-dlp 提取音频 + 标签/封面)")
        elif method == "yt-dlp" and kind in ("video", "stream", "page"):
            log(f"       策略: yt-dlp ({_KIND_LABELS.get(kind, kind)})")
        elif kind in ("video", "stream"):
            log("       策略: ffmpeg 直链下载")
        elif kind == "page":
            log("       策略: 解析网页中的图片/视频")

        if args.dry_run:
            log("       [dry-run] 仅分析, 不下载。")
            continue

        if music_site and kind in ("video", "stream", "page"):
            download(
                "music",
                [info["final_url"]],
                url_opts,
                audio_format=args.audio_format,
                audio_quality=args.audio_quality,
                playlist=args.playlist,
                name=args.name,
            )
            continue

        if douyin_info:
            images = douyin_info.get("images") or []
            if images and not args.videos_only:
                log(f"       策略: 抖音图文作品 ({len(images)} 张图片)")
                post_dir = url_opts.out_dir / safe_name(
                    args.name or douyin_info["title"], f"douyin_{douyin_info['aweme_id']}"
                )
                image_opts = replace(
                    url_opts, headers={**url_opts.headers, "Referer": "https://www.douyin.com/"}
                )
                saved = douyin_save_images(images, post_dir, image_opts)
                log(f"[抖音] 图文下载完成: {saved}/{len(images)} -> {post_dir}")
                continue
            log("       策略: 抖音分享页解析 (play 接口)")
            name = safe_name(args.name or douyin_info["title"], f"douyin_{douyin_info['aweme_id']}")
            for play_url in (
                douyin_info["play_url"],
                douyin_info["play_720_url"],
                douyin_info["playwm_url"],
            ):
                if not play_url:
                    continue
                if video_download_urls(
                    [play_url],
                    replace(url_opts, headers={**url_opts.headers, "Referer": "https://www.douyin.com/"}),
                    method="ffmpeg",
                    name=name,
                    audio_only=args.audio_only,
                    audio_format=args.audio_format,
                ):
                    break
                log("[提示] 该播放地址失败, 尝试备用地址 ...")
            continue

        try:
            if kind == "image":
                if args.videos_only:
                    log("[跳过] 指定了 --videos-only, 不下载图片。")
                    continue
                download(
                    "images",
                    [info["final_url"]],
                    replace(url_opts, workers=1),
                )
            elif kind in ("video", "stream"):
                if args.images_only:
                    log("[跳过] 指定了 --images-only, 不下载视频。")
                    continue
                if method == "yt-dlp" and not ensure_ytdlp():
                    log("[提示] yt-dlp 不可用, 改用 ffmpeg 直链下载。")
                    method = "ffmpeg"
                is_stream = kind == "stream" or info["filename"].lower().endswith((".m3u8", ".mpd"))
                video_download_urls(
                    [info["final_url"]],
                    url_opts,
                    method=method,
                    name=args.name,
                    audio_only=args.audio_only,
                    audio_format=args.audio_format,
                    aac_adtstoasc=is_stream,
                )
            elif kind == "page":
                if method == "yt-dlp" and not args.images_only and ensure_ytdlp():
                    video_download_urls(
                        [info["final_url"]],
                        url_opts,
                        method="yt-dlp",
                        name=args.name,
                        audio_only=args.audio_only,
                        audio_format=args.audio_format,
                    )
                else:
                    scrape_page_media(info["final_url"], session, url_opts, args)
            else:
                download(
                    "file",
                    [info["final_url"]],
                    url_opts,
                    target=out_dir / info["filename"],
                )
        except Exception as exc:  # noqa: BLE001
            log(f"[错误] 处理失败: {exc}")


# ============================ 命令行解析 ============================
def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-H", "--header", action="append", default=[], help="自定义 HTTP 头, 可多次, 如 -H 'Referer: https://x.com'")
    common.add_argument("--cookie", default=None, help="Cookie 字符串")
    common.add_argument("--proxy", default=None, help="代理, 如 http://127.0.0.1:7890")
    common.add_argument("--timeout", type=float, default=30, help="超时秒数 (默认 30)")
    common.add_argument("--retries", type=int, default=3, help="失败重试次数 (默认 3)")
    common.add_argument("--ua", default=DEFAULT_UA, help="自定义 User-Agent")
    common.add_argument(
        "--speed-limit",
        type=parse_rate,
        default=0,
        metavar="RATE",
        help="下载限速, 如 500K / 2M / 1.5MB (0 不限; 所有下载命令有效)",
    )

    parser = argparse.ArgumentParser(
        prog="CrawlerTool.py",
        description="通用下载/爬虫 CLI 工具 (视频音频 + 音乐 + ffmpeg、多线程文件、图片批量)",
        epilog=(
            "示例:\n"
            "  python CrawlerTool.py auto https://example.com/xxx -o D:\\out\n"
            "  python CrawlerTool.py https://example.com/xxx        # 直接传网址 = auto\n"
            "  python CrawlerTool.py https://x.com/a.mp4 --dry-run  # 只分析类型\n"
            "  python CrawlerTool.py file https://example.com/big.zip -n 16 --speed-limit 2M -o D:\\down\n"
            "  python CrawlerTool.py images https://example.com/album -o D:\\pics -n 12\n"
            "  python CrawlerTool.py video download https://x.com/a.m3u8 -o D:\\v --name movie\n"
            "  python CrawlerTool.py video download URL --audio-only --audio-format mp3\n"
            "  python CrawlerTool.py music https://soundcloud.com/artist/track -o D:\\music\n"
            "  python CrawlerTool.py music \"https://music.youtube.com/playlist?list=xxx\" --playlist -o D:\\music\n"
            "  python CrawlerTool.py https://music.youtube.com/watch?v=xxx  # auto 自动按音乐下载\n"
            "  python CrawlerTool.py \"https://www.douyin.com/video/xxx\" -o D:\\v --cookies-file douyin.json\n"
            "  python CrawlerTool.py \"https://v.douyin.com/xxxx/\" --cookies-file douyin.json  # 抖音视频/图文(按标题建目录)\n"
            "  python CrawlerTool.py \"7.48 复制打开抖音... https://v.douyin.com/xxxx/ ...\" --cookies-file douyin.json\n"
            "  python CrawlerTool.py \"https://www.douyin.com/user/MS4w...\" --cookies-file douyin.json --douyin-limit 20\n"
            "  # 抖音网页需要 Cookie: 用浏览器扩展导出 JSON 或 cookies.txt 传给 --cookies-file\n"
            "  # Spotify/Apple Music/Tidal 等有 DRM, 请用 YouTube Music/SoundCloud/Bandcamp 等来源\n"
            "  python CrawlerTool.py video merge a.mp4 b.mp4 -o D:\\v\\out.mp4 --reencode\n"
            "  python CrawlerTool.py video info D:\\v\\movie.mp4\n"
            "  python CrawlerTool.py config --autodetect\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--wait", action="store_true", help="运行结束后按回车退出 (双击运行时有用)")
    parser.add_argument("--debug", action="store_true", help="显示调试信息")
    sub = parser.add_subparsers(dest="cmd")

    # auto
    p_auto = sub.add_parser("auto", parents=[common], help="自动分析网址: 文件/视频/图片/网页媒体")
    p_auto.add_argument("urls", nargs="+", help="一个或多个网址 (也可直接 python CrawlerTool.py <网址>)")
    p_auto.add_argument("-o", "--output", help="输出目录 (默认当前目录)")
    p_auto.add_argument("-n", "--workers", type=int, default=12, help="图片并发数 (默认 12)")
    p_auto.add_argument("--parts", type=int, default=8, help="最大连接数 (默认 8)")
    p_auto.add_argument("--keep-parts", action="store_true", help="完成后保留 .crawler.json 状态文件 (调试用)")
    p_auto.add_argument("--min-kb", type=int, default=0, help="跳过小于该大小(KB)的图片")
    p_auto.add_argument("--ext", default="jpg,jpeg,png,gif,webp,bmp", help="网页中保留的图片扩展名")
    p_auto.add_argument("--limit", type=int, default=0, help="网页中每类媒体最多下载数量 (0 不限制)")
    p_auto.add_argument("--method", choices=["auto", "ffmpeg", "yt-dlp"], default="auto",
                        help="视频下载方式: auto=视频站用 yt-dlp、直链用 ffmpeg (默认 auto)")
    p_auto.add_argument("--cookies-from-browser", help="yt-dlp 从浏览器读取 Cookie, 如 chrome / edge / firefox")
    p_auto.add_argument("--cookies-file", dest="cookie_file", help="Cookie 文件: Netscape cookies.txt 或浏览器扩展导出的 JSON (自动转换)")
    p_auto.add_argument("--name", help="视频/音乐输出文件名 (不含扩展名)")
    p_auto.add_argument("--audio-only", action="store_true", help="只下载音频")
    p_auto.add_argument("--audio-format", choices=["mp3", "m4a", "wav", "flac"], default="mp3", help="音频格式")
    p_auto.add_argument("--audio-quality", default="0", help="音乐质量: 0 最好, 或 320K/192K (默认 0)")
    p_auto.add_argument("--playlist", action="store_true", help="音乐站点下载整个播放列表/专辑")
    p_auto.add_argument(
        "--douyin-limit", type=int, default=0,
        help="抖音主页批量下载数量 (0 或留空 = 全部; 无头浏览器会自动滚动加载, 需提供 Cookie)",
    )
    p_auto.add_argument("--images-only", action="store_true", help="网页中只处理图片")
    p_auto.add_argument("--videos-only", action="store_true", help="网页中只处理视频/音频")
    p_auto.add_argument("--dry-run", action="store_true", help="只分析类型, 不下载")
    p_auto.set_defaults(func=cmd_auto)

    # file
    p_file = sub.add_parser("file", parents=[common], help="多线程断点续传文件下载器")
    p_file.add_argument("urls", nargs="+", help="一个或多个下载链接")
    p_file.add_argument("-o", "--output", help="输出文件或目录")
    p_file.add_argument("-n", "--parts", type=int, default=8, help="最大连接数 (默认 8)")
    p_file.add_argument("--keep-parts", action="store_true", help="完成后保留 .crawler.json 状态文件 (调试用)")
    p_file.set_defaults(func=cmd_file)

    # images
    p_img = sub.add_parser("images", parents=[common], help="批量下载网页/列表中的图片")
    p_img.add_argument("target", nargs="+", help="网页 URL、本地 html 文件或每行一个链接的 txt 文件")
    p_img.add_argument("-o", "--output", default="images", help="输出目录 (默认 images)")
    p_img.add_argument("-n", "--workers", type=int, default=12, help="并发数 (默认 12)")
    p_img.add_argument("--ext", default="jpg,jpeg,png,gif,webp,bmp", help="保留的扩展名, 逗号分隔")
    p_img.add_argument("--min-kb", type=int, default=0, help="跳过小于该大小(KB)的图片")
    p_img.set_defaults(func=cmd_images)

    # video
    p_video = sub.add_parser("video", help="视频/音频下载与处理 (使用桌面 ffmpeg)")
    p_video.set_defaults(func=cmd_video)
    vsub = p_video.add_subparsers(dest="vcmd")

    p_vd = vsub.add_parser("download", parents=[common], help="下载视频/音频 (ffmpeg 或 yt-dlp)")
    p_vd.add_argument("urls", nargs="+", help="视频链接 (m3u8 / 直链 / 网站页面)")
    p_vd.add_argument("-o", "--output", help="输出目录 (默认当前目录)")
    p_vd.add_argument("--name", help="输出文件名 (不含扩展名)")
    p_vd.add_argument("--method", choices=["ffmpeg", "yt-dlp"], default="ffmpeg", help="下载方式")
    p_vd.add_argument("--cookies-from-browser", help="yt-dlp 从浏览器读取 Cookie, 如 chrome / edge / firefox")
    p_vd.add_argument("--cookies-file", dest="cookie_file", help="Cookie 文件: Netscape cookies.txt 或浏览器扩展导出的 JSON (自动转换)")
    p_vd.add_argument("--format", help="yt-dlp 的格式选择, 如 bestvideo+bestaudio/best")
    p_vd.add_argument("--container", default="mp4", help="ffmpeg 输出容器 (默认 mp4)")
    p_vd.add_argument("--audio-only", action="store_true", help="只下载音频")
    p_vd.add_argument("--audio-format", choices=["mp3", "m4a", "wav", "flac"], default="mp3", help="音频格式")
    p_vd.add_argument("--codec", default="copy", help="视频编码: copy 或 libx264 等 (默认 copy)")
    p_vd.add_argument("--crf", type=int, default=23, help="重编码质量, 越小越好 (默认 23)")
    p_vd.add_argument("--width", type=int, help="缩放宽度")
    p_vd.add_argument("--height", type=int, help="缩放高度")
    p_vd.add_argument("--aac-adtstoasc", action="store_true", help="m3u8 转 mp4 出现音轨问题时启用")

    p_vm = vsub.add_parser("merge", help="合并多个视频")
    p_vm.add_argument("files", nargs="+", help="待合并的视频文件 (按顺序)")
    p_vm.add_argument("-o", "--output", required=True, help="输出文件")
    p_vm.add_argument("--reencode", action="store_true", help="先统一转码为 ts 再合并 (编码不一致时用)")
    p_vm.add_argument("--crf", type=int, default=23, help="--reencode 的质量 (默认 23)")

    p_vc = vsub.add_parser("convert", help="转码 / 缩放")
    p_vc.add_argument("input", help="输入视频")
    p_vc.add_argument("-o", "--output", required=True, help="输出视频")
    p_vc.add_argument("--codec", default="libx264", help="视频编码 (默认 libx264)")
    p_vc.add_argument("--crf", type=int, default=23, help="质量 (默认 23)")
    p_vc.add_argument("--width", type=int, help="缩放宽度")
    p_vc.add_argument("--height", type=int, help="缩放高度")
    p_vc.add_argument("--fps", type=int, help="帧率")
    p_vc.add_argument("--no-audio", action="store_true", help="去除音轨")

    p_va = vsub.add_parser("audio", help="从视频中提取音频")
    p_va.add_argument("input", help="输入视频")
    p_va.add_argument("-o", "--output", required=True, help="输出音频文件")
    p_va.add_argument("--format", choices=["mp3", "m4a", "wav", "flac"], default="mp3", help="音频格式")
    p_va.add_argument("--bitrate", default="192k", help="码率 (默认 192k, wav/flac 无效)")

    p_vi = vsub.add_parser("info", help="ffprobe 查看媒体信息")
    p_vi.add_argument("input", help="媒体文件路径")

    # music
    p_music = sub.add_parser(
        "music", parents=[common], help="下载音乐: 单曲/专辑/播放列表 (yt-dlp + ffmpeg)"
    )
    p_music.add_argument("urls", nargs="+", help="音乐页面、单曲或播放列表链接")
    p_music.add_argument("-o", "--output", default="music", help="输出目录 (默认 music)")
    p_music.add_argument(
        "--audio-format", choices=["mp3", "m4a", "flac", "wav", "opus"],
        default="mp3", help="音频格式 (默认 mp3)",
    )
    p_music.add_argument("--quality", default="0", help="音频质量: 0 最好, 或 320K/192K (默认 0)")
    p_music.add_argument("--name", help="单曲输出文件名; 播放列表时作为子目录名")
    p_music.add_argument("--playlist", action="store_true", help="下载整个播放列表/专辑 (默认只下当前单曲)")
    p_music.add_argument("--source-format", help="yt-dlp 源格式, 默认 bestaudio/best")
    p_music.add_argument("--no-metadata", action="store_true", help="不写入音乐标签")
    p_music.add_argument("--no-cover", action="store_true", help="不嵌入封面")
    p_music.add_argument("--write-cover", action="store_true", help="同时保存封面图片")
    p_music.add_argument("--archive", help="下载归档文件, 避免重复下载")
    p_music.add_argument(
        "--no-preview-check", action="store_true",
        help="下载后不检查是否为 30 秒试听片段",
    )
    p_music.add_argument("--cookies-from-browser", help="yt-dlp 从浏览器读取 Cookie, 如 chrome / edge / firefox")
    p_music.add_argument(
        "--cookies-file", dest="cookie_file",
        help="Cookie 文件: Netscape cookies.txt 或浏览器扩展导出的 JSON (自动转换)",
    )
    p_music.set_defaults(func=cmd_music)

    # config
    p_cfg = sub.add_parser("config", help="查看/设置 ffmpeg 工具路径")
    p_cfg.add_argument("--ffmpeg", help="设置 ffmpeg.exe 完整路径")
    p_cfg.add_argument("--ffprobe", help="设置 ffprobe.exe 完整路径")
    p_cfg.add_argument("--ffplay", help="设置 ffplay.exe 完整路径")
    p_cfg.add_argument("--autodetect", action="store_true", help="自动探测并保存 (优先桌面 ffmpeg 文件夹)")
    p_cfg.set_defaults(func=cmd_config)

    # deps
    p_deps = sub.add_parser("deps", help="检查第三方库是否齐全 (只检查)")
    p_deps.set_defaults(func=cmd_deps)

    return parser


def main() -> None:
    global DEBUG
    argv = sys.argv[1:]
    wait = "--wait" in argv
    argv = [a for a in argv if a != "--wait"]
    # 直接传网址时自动走 auto 子命令
    commands = {"auto", "file", "images", "video", "music", "config", "deps"}
    if argv and argv[0].lower() not in commands and not argv[0].startswith("-"):
        if argv[0].lower().startswith(("http://", "https://")):
            argv = ["auto", *argv]
        elif any(first_url(token) for token in argv):
            # 直接粘贴抖音分享口令 / 整段文字时, 取出其中的网址走 auto
            argv = ["auto", *[first_url(token) or token for token in argv]]
    parser = build_parser()
    if not argv:
        parser.print_help()
        log("\n[提示] 双击运行时可加 --wait 参数避免窗口一闪而过; 或在 cmd 中运行。")
        if wait:
            input("\n按回车退出 ...")
        return
    args = parser.parse_args(argv)
    DEBUG = getattr(args, "debug", False)
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
    else:
        try:
            func(args)
        except Exception as exc:  # noqa: BLE001
            log(f"[错误] {exc}")
            if DEBUG:
                import traceback

                traceback.print_exc()
    if wait:
        input("\n按回车退出 ...")


if __name__ == "__main__":
    main()
