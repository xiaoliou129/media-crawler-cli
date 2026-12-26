"""核心: 路径/常量、通用工具、ffmpeg 定位、下载选项与统一入口。"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import re
import shutil
import ssl
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import unquote, urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from . import headers as _headers
from .headers import DEFAULT_UA

__all__ = [
    "_REQUIRED",
    "_module_available",
    "_missing",
    "DEFAULT_UA",
    "_app_dir",
    "_bundle_dir",
    "APP_DIR",
    "BUNDLE_DIR",
    "DATA_DIR_NAME",
    "DATA_DIR",
    "LEGACY_CONFIG_FILE",
    "CONFIG_FILE",
    "VERSION_FILE",
    "COOKIE_DIR",
    "ensure_data_dir",
    "__version__",
    "DEFAULT_CONFIG",
    "DEBUG",
    "ILLEGAL",
    "log",
    "safe_name",
    "human_size",
    "parse_headers",
    "make_session",
    "name_from_url",
    "local_path_from_url",
    "ffmpeg_header_string",
    "load_config",
    "save_config",
    "resolve_bin",
    "require_bin",
    "run_command",
    "DownloadOptions",
    "DownloadResult",
    "download",
    "_VIDEO_ONLY_EXT",
    "_AUDIO_EXT",
    "_VIDEO_EXT",
    "_STREAM_EXT",
    "_HTML_EXT",
    "_VIDEO_SITES",
    "_VIDEO_RE",
    "_KIND_LABELS",
    "_url_ext",
    "_MUSIC_SITES",
    "_DRM_MUSIC_SITES",
    "_MOBILE_UA",
]


# ============================ 依赖检查 (只检查, 不自动安装) ============================
_REQUIRED = {
    "requests": "requests",
    "bs4": "beautifulsoup4",
    "tqdm": "tqdm",
    "urllib3": "urllib3",
    "PIL": "pillow",
}


def _module_available(mod: str) -> bool:
    """模块是否可用; 已导入 / 能找到 spec 都算 (打包后也能正确判断)。"""
    if mod in sys.modules:
        return True
    try:
        return importlib.util.find_spec(mod) is not None
    except (ImportError, ValueError):
        return False


_missing = [pkg for mod, pkg in _REQUIRED.items() if not _module_available(mod)]
if _missing:
    print(f"[依赖] 缺少: {', '.join(_missing)}")
    print("[依赖] 请先安装依赖: python -m pip install -r requirements.txt")
    print(f"[依赖] 或: python -m pip install {' '.join(_missing)}")
    sys.exit(1)

# ============================ 全局常量 ============================
# 浏览器身份统一在 crawler/headers.py 定义 (UA / Accept / sec-ch-ua), 这里只重导出
def _app_dir() -> Path:
    """程序所在目录: 打包后是 exe 所在目录, 否则是脚本目录 (配置/外部工具放这里)。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent  # crawler/core.py -> 项目根目录


def _bundle_dir() -> Path:
    """随包资源目录: 打包后是 PyInstaller 解包目录, 否则与程序目录相同。"""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", _app_dir()))
    return _app_dir()


APP_DIR = _app_dir()
BUNDLE_DIR = _bundle_dir()
DATA_DIR_NAME = "CrawlerTool_Data"
DATA_DIR = APP_DIR / DATA_DIR_NAME
LEGACY_CONFIG_FILE = APP_DIR / "crawler_tool_config.json"
CONFIG_FILE = DATA_DIR / "crawler_tool_config.json"
VERSION_FILE = DATA_DIR / "version.json"
COOKIE_DIR = DATA_DIR / "cookies"
__version__ = "1.9.0"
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


_SYSTEM_SSL_CONTEXT = None
_SYSTEM_SSL_CONTEXT_READY = False


def _system_ssl_context():
    global _SYSTEM_SSL_CONTEXT, _SYSTEM_SSL_CONTEXT_READY
    if not _SYSTEM_SSL_CONTEXT_READY:
        _SYSTEM_SSL_CONTEXT_READY = True
        try:
            context = ssl.create_default_context()
        except Exception:
            context = None
        if context is not None:
            try:
                import certifi

                context.load_verify_locations(cafile=certifi.where())
            except Exception:
                pass
        _SYSTEM_SSL_CONTEXT = context
    return _SYSTEM_SSL_CONTEXT


class _SystemCAAdapter(HTTPAdapter):
    def __init__(self, *args, ssl_context=None, **kwargs):
        self._ssl_context = ssl_context
        super().__init__(*args, **kwargs)

    def build_connection_pool_key_attributes(self, request, verify, cert=None):
        host_params, pool_kwargs = super().build_connection_pool_key_attributes(
            request, verify, cert
        )
        if self._ssl_context is not None and verify is True:
            pool_kwargs["ssl_context"] = self._ssl_context
            pool_kwargs.pop("ca_certs", None)
            pool_kwargs.pop("ca_cert_dir", None)
        return host_params, pool_kwargs


def make_session(
    headers: dict[str, str] | None = None,
    cookie: str | None = None,
    proxy: str | None = None,
    timeout: float = 30,
    retries: int = 3,
    ua: str = DEFAULT_UA,
    browser_headers: bool = True,
) -> requests.Session:
    session = requests.Session()
    if browser_headers:
        session.headers.update(_headers.session_headers(ua))
    elif ua and ua != DEFAULT_UA:
        # 下载器等非浏览器伪装路径只尊重用户显式指定的 UA,
        # 不自动加 Accept-Language / sec-ch-ua / Sec-Fetch-*。
        session.headers["User-Agent"] = ua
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
    ssl_context = _system_ssl_context()
    if ssl_context is not None and hasattr(
        HTTPAdapter, "build_connection_pool_key_attributes"
    ):
        adapter = _SystemCAAdapter(ssl_context=ssl_context, max_retries=retry)
    else:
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
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")


def ensure_data_dir() -> Path:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    COOKIE_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "bin").mkdir(parents=True, exist_ok=True)
    if not CONFIG_FILE.exists() and LEGACY_CONFIG_FILE.exists():
        try:
            shutil.copy2(LEGACY_CONFIG_FILE, CONFIG_FILE)
        except Exception:
            pass
    if not CONFIG_FILE.exists():
        try:
            save_config(dict(DEFAULT_CONFIG))
        except Exception:
            pass
    info = {
        "name": "CrawlerTool",
        "version": __version__,
        "python": platform.python_version(),
        "platform": platform.platform(),
    }
    text = json.dumps(info, ensure_ascii=False, indent=2)
    try:
        existing = ""
        if VERSION_FILE.exists():
            existing = VERSION_FILE.read_text(encoding="utf-8")
        if existing != text:
            VERSION_FILE.write_text(text, encoding="utf-8")
    except Exception:
        pass
    return DATA_DIR


def resolve_bin(name: str, cfg: dict[str, str] | None = None) -> str | None:
    """按 手动配置 -> 数据目录/bin -> 程序目录及 bin -> 随包目录及 bin -> 桌面 ffmpeg 文件夹 -> PATH 查找。"""
    if cfg is None:
        cfg = load_config()
    explicit = cfg.get(name, "")
    if explicit and Path(explicit).exists():
        return str(Path(explicit))
    exe = name + (".exe" if os.name == "nt" else "")
    for base in (DATA_DIR / "bin", APP_DIR, APP_DIR / "bin", BUNDLE_DIR, BUNDLE_DIR / "bin"):
        candidate = base / exe
        if candidate.is_file():
            return str(candidate)
    desktop = Path.home() / "Desktop"
    guess = desktop / "ffmpeg-8.1.2-essentials_build" / "bin" / exe
    if guess.exists():
        return str(guess)
    return shutil.which(name)


def require_bin(name: str) -> str:
    path = resolve_bin(name)
    if not path:
        prog = Path(sys.executable).name if getattr(sys, "frozen", False) else "python CrawlerTool.py"
        raise RuntimeError(
            f"未找到 {name}。请把 {name}.exe 放到程序同目录, 或运行:\n"
            f"  {prog} config --{name} <完整路径>\n"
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


def _progress_logger(prefix: str = "[进度]") -> Callable[[float], None]:
    state = {"last": -1, "time": 0.0}

    def report(percent: float) -> None:
        try:
            value = max(0.0, min(100.0, float(percent)))
        except (TypeError, ValueError):
            return
        rounded = int(round(value))
        now = time.monotonic()
        if rounded <= state["last"]:
            return
        if rounded < 100 and state["last"] >= 0:
            if rounded - state["last"] < 5 and now - state["time"] < 0.4:
                return
        state["last"] = rounded
        state["time"] = now
        log(f"{prefix} {rounded}%")

    return report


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
    cookie_profiles: dict[str, dict[str, str]] = field(default_factory=dict)
    # 并行下载多个视频时关闭 ffmpeg 的滚动进度, 避免多路输出互相覆盖
    ffmpeg_quiet: bool = False
    # stealth 后端: auto / curl_cffi / exe / off
    stealth: str = "auto"
    progress: Callable[[float], None] | None = field(default=None, compare=False, repr=False)

    @classmethod
    def from_args(
        cls, args: argparse.Namespace, *, out_dir: str | Path | None = None
    ) -> "DownloadOptions":
        """从命令行参数生成统一选项; 缺失的字段用默认值。"""
        from .cookies import merge_cookie_profiles

        if out_dir is None:
            out_dir = getattr(args, "output", None)
        target = Path(out_dir).expanduser() if out_dir else Path.cwd()
        profiles = merge_cookie_profiles(
            getattr(args, "cookie_profile", None),
            getattr(args, "cookie_profile_file", None),
            getattr(args, "cookie_profile_browser", None),
        )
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
            cookie_profiles=profiles,
            stealth=getattr(args, "stealth", "auto") or "auto",
            progress=_progress_logger() if getattr(args, "progress", False) else None,
        )

    def for_site(self, site: str) -> "DownloadOptions":
        from .cookies import normalize_cookie_site

        key = normalize_cookie_site(site)
        profiles = self.cookie_profiles or {}

        def resolve(name: str):
            profile = profiles.get(name)
            if not isinstance(profile, dict):
                return None
            values = (
                str(profile.get("cookie", "") or "").strip(),
                str(profile.get("cookie_file", "") or "").strip(),
                str(profile.get("cookies_from_browser", "") or "").strip(),
            )
            if not any(values):
                return None
            return values

        values = resolve(key) if key != "general" else resolve("general")
        if values is None and key != "general":
            values = resolve("general")
        if values is None:
            return self
        cookie, cookie_file, browser = values
        return replace(
            self,
            cookie=cookie or None,
            cookie_file=cookie_file or None,
            cookies_from_browser=browser or None,
            cookie_profiles={},
        )

    def for_url(self, url: str) -> "DownloadOptions":
        from .cookies import cookie_site_for_url

        site = cookie_site_for_url(url)
        return self.for_site(site or "general")

    def session(self, *, browser_headers: bool = True) -> requests.Session:
        return make_session(
            self.headers,
            self.cookie,
            self.proxy,
            self.timeout,
            self.retries,
            self.ua,
            browser_headers=browser_headers,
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
        from .downloader import download_one

        dest = Path(target).expanduser() if target else opts.out_dir
        if len(urls) > 1:
            if dest.is_file():
                log("[错误] 多个 URL 时 -o 必须是目录。")
                return DownloadResult(False)
            dest.mkdir(parents=True, exist_ok=True)
            from .native import names_from_urls

            names = names_from_urls(urls)
            if names is None:
                names = [name_from_url(u) for u in urls]
            targets = [dest / name for name in names]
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
        from .images import download_image_list

        return download_image_list(urls, opts, **kwargs)

    if kind == "media":
        from .media import video_download_urls

        return video_download_urls(urls, opts, **kwargs)

    if kind == "music":
        from .media import music_download

        return music_download(urls, opts, **kwargs)

    raise ValueError(f"未知下载类型: {kind} (可选 file/images/media/music)")



_VIDEO_ONLY_EXT = (
    "mp4", "webm", "mkv", "flv", "mov", "avi", "m4v", "ts", "mpeg", "mpg",
    "3gp", "wmv", "m2ts",
)
_AUDIO_EXT = ("mp3", "m4a", "aac", "wav", "flac", "ogg", "opus", "wma", "mka")
_STREAM_EXT = ("m3u8", "m3u", "mpd")
_VIDEO_EXT = _VIDEO_ONLY_EXT + _AUDIO_EXT + _STREAM_EXT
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
    "y.qq.com",
)

_DRM_MUSIC_SITES = (
    "spotify.com",
    "music.apple.com",
    "tidal.com",
    "music.amazon.com",
)


# 兼容旧名字: 移动端 UA 统一定义在 headers.py
_MOBILE_UA = _headers.MOBILE_UA
