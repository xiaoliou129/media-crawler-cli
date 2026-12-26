import json
import os
import platform
import re
import shutil
import signal
import ssl
import subprocess
import sys
import threading
import webbrowser
from codecs import getincrementaldecoder
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

from PyQt6 import QtWidgets
from PyQt6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QParallelAnimationGroup,
    QPropertyAnimation,
    QThread,
    QTimer,
    Qt,
    pyqtSignal,
)
from PyQt6.QtGui import QPixmap, QTextCursor
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

APP_TITLE = "CrawlerTool"
APP_VERSION = "1.9.0"


def _app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


HERE = _app_dir()
DEFAULT_TOOL = sys.executable if getattr(sys, "frozen", False) else os.path.join(HERE, "CrawlerTool.py")
DATA_DIR_NAME = "CrawlerTool_Data"
DATA_DIR = os.path.join(HERE, DATA_DIR_NAME)
LEGACY_STATE_FILE = os.path.join(HERE, ".crawler_gui_state_v2.json")
STATE_FILE = os.path.join(DATA_DIR, ".crawler_gui_state_v2.json")
VERSION_FILE = os.path.join(DATA_DIR, "version.json")
COOKIE_DIR = os.path.join(DATA_DIR, "cookies")


def _copy_cookie_file(path, target_dir=None):
    raw = str(path or "").strip()
    if not raw:
        return ""
    src = Path(raw)
    dest_dir = Path(target_dir if target_dir is not None else COOKIE_DIR)
    try:
        if not src.is_file():
            return raw
        dest_dir.mkdir(parents=True, exist_ok=True)
        try:
            if src.resolve().parent == dest_dir.resolve():
                return raw
        except Exception:
            pass
        dest = dest_dir / src.name
        if dest.exists():
            try:
                if dest.read_bytes() == src.read_bytes():
                    return str(dest)
            except Exception:
                pass
            index = 1
            while True:
                candidate = dest_dir / f"{src.stem}_{index}{src.suffix}"
                if not candidate.exists():
                    dest = candidate
                    break
                try:
                    if candidate.read_bytes() == src.read_bytes():
                        dest = candidate
                        break
                except Exception:
                    pass
                index += 1
        shutil.copy2(src, dest)
        return str(dest)
    except Exception:
        return raw


def ensure_data_dir():
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(COOKIE_DIR, exist_ok=True)
    os.makedirs(os.path.join(DATA_DIR, "bin"), exist_ok=True)
    if not os.path.isfile(STATE_FILE):
        try:
            if os.path.isfile(LEGACY_STATE_FILE):
                with open(LEGACY_STATE_FILE, "r", encoding="utf-8") as fh:
                    raw = fh.read()
            else:
                raw = json.dumps(
                    {"settings": {**DEFAULT_SETTINGS, "cookie_profiles": {}}},
                    ensure_ascii=False,
                    indent=2,
                )
            with open(STATE_FILE, "w", encoding="utf-8") as fh:
                fh.write(raw)
        except Exception:
            pass
    try:
        state = json.loads(Path(STATE_FILE).read_text(encoding="utf-8"))
    except Exception:
        state = None
    if isinstance(state, dict):
        settings = state.get("settings")
        changed = False
        if isinstance(settings, dict):
            file_path = str(settings.get("cookie_file", "") or "").strip()
            if file_path:
                copied = _copy_cookie_file(file_path)
                if copied != file_path:
                    settings["cookie_file"] = copied
                    changed = True
            profiles = settings.get("cookie_profiles")
            if isinstance(profiles, dict):
                for profile in profiles.values():
                    if not isinstance(profile, dict):
                        continue
                    raw = str(profile.get("cookie_file", "") or "").strip()
                    if not raw:
                        continue
                    copied = _copy_cookie_file(raw)
                    if copied != raw:
                        profile["cookie_file"] = copied
                        changed = True
        if changed:
            try:
                Path(STATE_FILE).write_text(
                    json.dumps(state, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            except Exception:
                pass
    info = {
        "name": APP_TITLE,
        "version": APP_VERSION,
        "python": platform.python_version(),
        "platform": platform.platform(),
    }
    text = json.dumps(info, ensure_ascii=False, indent=2)
    try:
        existing = ""
        if os.path.isfile(VERSION_FILE):
            with open(VERSION_FILE, "r", encoding="utf-8") as fh:
                existing = fh.read()
        if existing != text:
            with open(VERSION_FILE, "w", encoding="utf-8") as fh:
                fh.write(text)
    except Exception:
        pass
    return DATA_DIR


URL_RE = re.compile(
    r'https?://[^\s<>"\'`()\[\]{}（）【】「」『』《》，。；;、]+',
    re.IGNORECASE,
)
TAIL_PUNCT = ".,;:!?)]}>'\""
DEFAULT_SETTINGS = {
    "output": "",
    "workers": 12,
    "parts": 8,
    "speed_limit": "",
    "timeout": 30.0,
    "retries": 3,
    "video_format": "mp4",
    "image_format": "",
    "audio_format": "mp3",
    "audio_only": False,
    "dry_run": False,
    "cookie": "",
    "cookie_file": "",
    "cookies_from_browser": "",
    "cookie_site": "general",
    "cookie_profiles": {},
    "proxy": "",
    "ua": "",
    "stealth": "auto",
    "fingerprint": "auto",
    "stealth_js": False,
    "browser_visible": False,
    "headers": "",
    "theme": "blue",
    "debug": False,
}
COOKIE_SITE_LABELS = {
    "general": "通用",
    "douyin": "抖音",
    "bilibili": "哔哩哔哩",
    "iqiyi": "爱奇艺",
    "netease": "网易云音乐",
    "qq": "QQ 音乐",
    "kugou": "酷狗音乐",
}
COOKIE_SITE_DOMAINS = {
    "douyin": ("douyin.com", "iesdouyin.com", "snssdk.com", "bytedance.com", "amemv.com"),
    "bilibili": ("bilibili.com", "b23.tv", "bilivideo.com", "hdslb.com", "bili2233.cn"),
    "iqiyi": ("iqiyi.com", "qy.net", "71.am"),
    "netease": ("music.163.com", "163.com", "126.com", "127.net"),
    "qq": ("qq.com", "y.qq.com", "music.qq.com"),
    "kugou": ("kugou.com",),
}
_COOKIE_SITE_ALIASES = {
    "general": "general",
    "common": "general",
    "通用": "general",
    "默认": "general",
    "douyin": "douyin",
    "dy": "douyin",
    "抖音": "douyin",
    "bilibili": "bilibili",
    "bili": "bilibili",
    "b站": "bilibili",
    "哔哩哔哩": "bilibili",
    "iqiyi": "iqiyi",
    "爱奇艺": "iqiyi",
    "netease": "netease",
    "music163": "netease",
    "163": "netease",
    "网易云": "netease",
    "网易云音乐": "netease",
    "qq": "qq",
    "qqmusic": "qq",
    "qq音乐": "qq",
    "kugou": "kugou",
    "酷狗": "kugou",
    "酷狗音乐": "kugou",
}


def cookie_site_options():
    return [(label, key) for key, label in COOKIE_SITE_LABELS.items()]


def normalize_cookie_site(site):
    text = str(site or "").strip().lower()
    if not text:
        return "general"
    if text in _COOKIE_SITE_ALIASES:
        return _COOKIE_SITE_ALIASES[text]
    for key, label in COOKIE_SITE_LABELS.items():
        if text == label.lower():
            return key
    return "general"


def cookie_site_label(site):
    return COOKIE_SITE_LABELS.get(normalize_cookie_site(site), COOKIE_SITE_LABELS["general"])


def cookie_site_for_url(url):
    text = str(url or "").strip()
    if not text:
        return ""
    host = urlparse(text).hostname
    if not host and "://" not in text:
        host = urlparse("https://" + text).hostname
    host = str(host or "").strip().lower().rstrip(".")
    if not host:
        return ""
    for site, domains in COOKIE_SITE_DOMAINS.items():
        for domain in domains:
            if host == domain or host.endswith("." + domain):
                return site
    return ""


def cookie_site_for_source(source):
    text = str(source or "").strip().lower()
    if not text or text in ("all", "github"):
        return ""
    site = normalize_cookie_site(text)
    if site != "general" or text in ("general", "common", "通用"):
        return site
    return ""


def _cookie_file_domains(path):
    if not path:
        return []
    p = Path(path).expanduser()
    if not p.is_file():
        return []
    try:
        raw = p.read_text(encoding="utf-8-sig", errors="ignore")
    except Exception:
        return []
    domains = set()
    if raw.lstrip()[:1] in ("[", "{"):
        try:
            data = json.loads(raw)
        except Exception:
            return []
        if isinstance(data, dict):
            data = data.get("cookies", data)
        if not isinstance(data, list):
            return []
        for item in data:
            if isinstance(item, dict) and str(item.get("name", "")).strip():
                host = str(item.get("domain", "") or "").strip().lower().lstrip(".")
                if host:
                    domains.add(host)
        return sorted(domains)
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        elif not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 7 and parts[5].strip():
            host = parts[0].strip().lower().lstrip(".")
            if host:
                domains.add(host)
    return sorted(domains)


def detect_cookie_site(path=None):
    scores = {key: 0 for key in COOKIE_SITE_DOMAINS}
    p = Path(str(path)) if path else None
    names = []
    domains = []
    if p is not None:
        names.extend([p.name.lower(), p.stem.lower()])
        domains = _cookie_file_domains(str(p))
    for domain in domains:
        host = str(domain).lower().lstrip(".")
        for site, site_domains in COOKIE_SITE_DOMAINS.items():
            for pattern in site_domains:
                if host == pattern or host.endswith("." + pattern):
                    scores[site] += 3
    hints = {
        "douyin": ("douyin", "抖音", "snssdk"),
        "bilibili": ("bilibili", "bili", "b站", "哔哩"),
        "iqiyi": ("iqiyi", "爱奇艺", "qiyi"),
        "netease": ("netease", "网易云", "music.163", "163music"),
        "qq": ("qqmusic", "qq音乐", "cookies_qq", "cookie_qq", "y.qq"),
        "kugou": ("kugou", "酷狗"),
    }
    for name in names:
        if not name:
            continue
        candidates = (name, name.replace("_", "").replace("-", "").replace(" ", ""))
        for site, words in hints.items():
            for candidate in candidates:
                for word in words:
                    if word in candidate:
                        scores[site] += 2
                        break
                else:
                    continue
                break
    best = ""
    best_score = 0
    for site in COOKIE_SITE_DOMAINS:
        score = scores.get(site, 0)
        if score > best_score:
            best = site
            best_score = score
    return best or "general"


def _cookie_text_count(cookie):
    count = 0
    for part in str(cookie or "").split(";"):
        if "=" in part and part.split("=", 1)[0].strip():
            count += 1
    return count


def _cookie_file_count(path):
    if not path:
        return 0
    p = Path(str(path)).expanduser()
    if not p.is_file():
        return 0
    try:
        raw = p.read_text(encoding="utf-8-sig", errors="ignore")
        stripped = raw.lstrip()
        if stripped[:1] in ("[", "{"):
            data = json.loads(raw)
            if isinstance(data, dict):
                data = data.get("cookies", data)
            if isinstance(data, list):
                return sum(
                    1
                    for item in data
                    if isinstance(item, dict) and item.get("name")
                )
            return 0
        return sum(
            1
            for line in raw.splitlines()
            if line.strip()
            and not line.lstrip().startswith("#")
            and len(line.split("\t")) >= 7
        )
    except Exception:
        return 0


def extract_urls(text: str):
    urls, seen = [], set()
    for match in URL_RE.finditer(text or ""):
        url = match.group(0)
        while url and url[-1] in TAIL_PUNCT:
            url = url[:-1]
        if url and url not in seen:
            seen.add(url)
            urls.append(url)
    return urls


def parse_entries(text: str):
    out, seen = [], set()
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        urls = extract_urls(line)
        if urls:
            for url in urls:
                if url not in seen:
                    seen.add(url)
                    out.append(url)
        elif line not in seen:
            seen.add(line)
            out.append(line)
    return out


def douyin_homepage_sec_uid(url: str):
    try:
        parsed = urlparse((url or "").strip())
    except Exception:
        return None
    host = (parsed.hostname or "").lower()
    if not (
        host == "douyin.com"
        or host.endswith(".douyin.com")
        or host == "iesdouyin.com"
        or host.endswith(".iesdouyin.com")
    ):
        return None
    match = re.search(r"^/user/([A-Za-z0-9_\-]+)", parsed.path or "")
    return match.group(1) if match else None


def parse_douyin_list_output(text: str):
    videos, seen = [], set()
    for raw in (text or "").splitlines():
        line = raw.replace("\r", "").strip()
        match = re.match(r"^\d+\.\s+(.+?)\s+\(([^()\s]+)\)$", line)
        if not match:
            continue
        title = match.group(1).strip()
        aweme_id = match.group(2).strip()
        if not aweme_id or aweme_id in seen:
            continue
        seen.add(aweme_id)
        videos.append({"aweme_id": aweme_id, "title": title or aweme_id})
    return videos


def bilibili_picker_url(url: str):
    try:
        parsed = urlparse((url or "").strip())
    except Exception:
        return None
    host = (parsed.hostname or "").lower()
    path = parsed.path or ""
    if host in ("b23.tv", "bili2233.cn"):
        return url
    if host == "space.bilibili.com" or host.endswith(".space.bilibili.com"):
        if "collectiondetail" in path and parse_qs(parsed.query).get("sid"):
            return url
        return None
    if host == "bilibili.com" or host.endswith(".bilibili.com"):
        if "/list/" in path or "collectiondetail" in path or "medialist" in path:
            return url
        if re.search(r"/video/BV[0-9A-Za-z]{10}", path):
            return url
    return None


def parse_bilibili_list_output(text: str):
    videos, seen = [], set()
    for raw in (text or "").splitlines():
        line = raw.replace("\r", "").strip()
        match = re.match(r"^(\d+)\.\s+(.+?)\s+(https?://\S+)$", line)
        if not match:
            continue
        index = int(match.group(1))
        title = match.group(2).strip()
        url = match.group(3).strip()
        bvid_match = re.search(r"/video/(BV[0-9A-Za-z]{10})", url)
        if not bvid_match or url in seen:
            continue
        seen.add(url)
        page_match = re.search(r"[?&]p=(\d+)", url)
        videos.append(
            {
                "index": index,
                "bvid": bvid_match.group(1),
                "page": int(page_match.group(1)) if page_match else 1,
                "title": title or bvid_match.group(1),
                "url": url,
            }
        )
    return videos


def extract_progress(text: str):
    values = [
        int(value)
        for value in re.findall(r"(\d{1,3})(?:\.\d+)?\s*%", text or "")
    ]
    if not values:
        return None
    return max(0, min(100, max(values)))


def _is_ffmpeg_noise_line(line: str) -> bool:
    stripped = line.strip()
    if not stripped:
        return True
    if re.match(r"^(?:frame|size)\s*=", stripped) and re.search(
        r"\b(?:fps|time|bitrate|speed)=", stripped
    ):
        return True
    if re.search(r"\bframe=\s*\d+", stripped) and re.search(
        r"\b(?:fps|time|speed)=", stripped
    ):
        return True
    if re.match(
        r"^(?:ffmpeg version|built with|configuration:|lib(?:av|sw|postproc)|"
        r"Input #\d+|Output #\d+|Duration:|Stream #\d+|Metadata:|"
        r"encoder\s*:|Press \[q\] to stop)",
        stripped,
    ):
        return True
    return False


def filter_worker_log(text: str) -> str:
    raw = str(text or "")
    if not raw:
        return ""
    normalized = raw.replace("\r\n", "\n").replace("\r", "\n")
    kept = []
    for line in normalized.split("\n"):
        if not line.strip():
            continue
        if _is_ffmpeg_noise_line(line):
            continue
        if re.fullmatch(r"\s*\[进度\]\s*\d{1,3}\s*%\s*", line):
            continue
        if re.search(r"\d{1,3}%\|", line):
            continue
        if re.match(r"\s*\[download\]\s+\d+(?:\.\d+)?%", line):
            continue
        kept.append(line.rstrip())
    if not kept:
        return ""
    cleaned = "\n".join(kept)
    if normalized.endswith("\n"):
        cleaned += "\n"
    return cleaned


def filter_video_log(text: str) -> str:
    raw = str(text or "")
    if not raw:
        return ""
    normalized = raw.replace("\r\n", "\n").replace("\r", "\n")
    kept = []
    for line in normalized.split("\n"):
        if not line.strip():
            continue
        if _is_ffmpeg_noise_line(line):
            continue
        kept.append(line.rstrip())
    if not kept:
        return ""
    cleaned = "\n".join(kept)
    if normalized.endswith("\n"):
        cleaned += "\n"
    return cleaned


def output_indicates_failure(text: str) -> bool:
    text = str(text or "")
    if not text:
        return False
    if re.search(r"(?m)^\s*\[错误\]", text):
        return True
    if "处理失败:" in text:
        return True
    if re.search(r"未取到主页作品列表|未匹配到所选视频", text):
        return True
    for match in re.finditer(
        r"\[bilibili\](?:\s*合集)?\s*下载完成:\s*成功\s*\d+,\s*失败\s*(\d+)",
        text,
    ):
        if int(match.group(1)) > 0:
            return True
    for match in re.finditer(
        r"\[抖音\]\s*主页下载完成:\s*成功\s*(\d+)/(\d+)", text
    ):
        if int(match.group(1)) < int(match.group(2)):
            if not re.search(r"跳过\s*\d+\s*个图文", text):
                return True
    for match in re.finditer(
        r"\[抖音\]\s*图文下载完成:\s*(\d+)/(\d+)", text
    ):
        if int(match.group(1)) < int(match.group(2)):
            return True
    return False


SEARCH_SOURCE_LABELS = {
    "bilibili": "B站",
    "douyin": "抖音",
    "iqiyi": "爱奇艺",
    "netease": "网易云音乐",
    "qq": "QQ音乐",
    "kugou": "酷狗音乐",
    "github": "GitHub Releases",
}
SEARCH_KIND_LABELS = {"video": "视频", "image": "图片", "music": "音乐", "software": "软件"}
SEARCH_REFERERS = {
    "bilibili": "https://www.bilibili.com/",
    "douyin": "https://www.douyin.com/",
    "iqiyi": "https://www.iqiyi.com/",
    "netease": "https://music.163.com/",
    "qq": "https://y.qq.com/",
    "kugou": "https://www.kugou.com/",
    "github": "https://github.com/",
}
DEFAULT_PREVIEW_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)


def _decode_preview_with_pil(data):
    raw = bytes(data or b"")
    if not raw:
        return QPixmap()
    try:
        from io import BytesIO
        from PIL import Image

        with Image.open(BytesIO(raw)) as image:
            image.seek(0)
            frame = image.copy()
        if frame.mode not in ("RGB", "RGBA"):
            frame = frame.convert("RGBA")
        output = BytesIO()
        frame.save(output, format="PNG")
        pixmap = QPixmap()
        if pixmap.loadFromData(output.getvalue()):
            return pixmap
    except Exception:
        pass
    return QPixmap()


def _decode_preview_pixmap(data):
    raw = bytes(data or b"")
    if not raw:
        return QPixmap()
    pixmap = QPixmap()
    if pixmap.loadFromData(raw):
        return pixmap
    return _decode_preview_with_pil(raw)


def _search_source_name(value) -> str:
    if value == "all":
        return "全部来源"
    return SEARCH_SOURCE_LABELS.get(value, str(value or ""))


def _search_kind_name(value) -> str:
    if value == "all":
        return "全部类型"
    return SEARCH_KIND_LABELS.get(value, str(value or ""))


def parse_search_output(text: str):
    results = []
    summary = {}
    normalized = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    for line in normalized.split("\n"):
        stripped = line.strip()
        if stripped.startswith("[搜索结果] "):
            try:
                item = json.loads(stripped[len("[搜索结果] "):])
            except Exception:
                continue
            if isinstance(item, dict):
                results.append(item)
        elif stripped.startswith("[搜索摘要] "):
            try:
                parsed = json.loads(stripped[len("[搜索摘要] "):])
            except Exception:
                continue
            if isinstance(parsed, dict):
                summary = parsed
    return results, summary


def _version_key(name: str):
    nums = re.findall(r"\d+", name)
    return tuple(int(n) for n in nums) if nums else (0,)


def _python_exes_in(base: str):
    out = []
    try:
        entries = sorted(os.listdir(base), key=_version_key, reverse=True)
    except OSError:
        return out
    for name in entries:
        low = name.lower()
        path = os.path.join(base, name)
        if low.startswith("python3") and os.path.isdir(path):
            for filename in ("python.exe", "python3.exe"):
                exe = os.path.join(path, filename)
                if os.path.isfile(exe):
                    out.append(exe)
        elif low in ("python.exe", "python3.exe") and os.path.isfile(path):
            out.append(path)
    return out


def _common_python_paths():
    paths = []
    if os.name == "nt":
        local = os.environ.get("LOCALAPPDATA", "")
        if local:
            paths.extend(_python_exes_in(os.path.join(local, "Programs", "Python")))
        for root in (
            os.environ.get("ProgramFiles", ""),
            os.environ.get("ProgramFiles(x86)", ""),
            "C:\\",
        ):
            if root:
                paths.extend(_python_exes_in(root))
    else:
        for path in (
            "/usr/local/bin/python3",
            "/usr/bin/python3",
            "/opt/homebrew/bin/python3",
            "/usr/local/bin/python",
            "/usr/bin/python",
        ):
            paths.append(path)
    return paths


def python_exe() -> str:
    if getattr(sys, "frozen", False):
        env = os.environ.get("CRAWLERTOOL_PYTHON", "").strip()
        if env and os.path.isfile(env):
            return env
        for name in ("python", "python3", "py"):
            found = shutil.which(name)
            if found:
                return found
        for path in _common_python_paths():
            if os.path.isfile(path):
                return path
        return "python"
    exe = sys.executable or "python"
    if os.name == "nt" and exe.lower().endswith("pythonw.exe"):
        exe = exe[: -len("pythonw.exe")] + "python.exe"
    return exe


def format_cmd_for_log(args) -> str:
    def quote(value: str) -> str:
        if value == "":
            return '""'
        if any(ch in value for ch in " \t"):
            return '"' + value.replace('"', '\\"') + '"'
        return value

    return " ".join(quote(str(arg)) for arg in args)


_VIDEO_EXTENSIONS = {
    ".mp4",
    ".mkv",
    ".mov",
    ".avi",
    ".webm",
    ".flv",
    ".ts",
    ".m4v",
    ".wmv",
    ".m4a",
    ".mp3",
    ".wav",
    ".flac",
    ".ogg",
    ".aac",
}


def _video_path_key(path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _video_task_output(cli_args):
    args = [str(item) for item in cli_args or []]
    for flag in ("-o", "--output"):
        if flag in args:
            index = args.index(flag)
            if index + 1 < len(args):
                return args[index + 1]
    return ""


def _video_task_inputs(cli_args):
    args = [str(item) for item in cli_args or []]
    if len(args) >= 2 and args[0] == "video" and args[1] == "merge":
        inputs = []
        for item in args[2:]:
            if item in ("-o", "--output"):
                break
            inputs.append(item)
        return inputs
    if len(args) >= 3 and args[0] == "video" and args[1] in ("convert", "transcode"):
        return [args[2]]
    return []


def _video_ensure_not_source(output_path, files):
    target_key = _video_path_key(output_path)
    for item in files:
        if target_key == _video_path_key(item):
            raise ValueError("输出文件不能与输入视频相同，请修改输出名称或路径")


def _video_output_location(output):
    raw = str(output or "").strip()
    target = Path(raw)
    try:
        is_dir = target.is_dir()
    except OSError:
        is_dir = False
    if not is_dir and target.suffix and not raw.endswith(("/", "\\")):
        return target.parent, target.suffix
    return target, ".mp4"


def _video_name_parts(name, default_suffix):
    raw = str(name or "").strip()
    suffix = default_suffix or ".mp4"
    if not suffix.startswith("."):
        suffix = "." + suffix
    if not raw:
        return "", suffix
    if "/" in raw or "\\" in raw:
        raise ValueError("输出名称不能包含路径分隔符")
    stem = raw
    candidate = Path(raw)
    if candidate.suffix and candidate.suffix.lower() in _VIDEO_EXTENSIONS:
        suffix = candidate.suffix
        stem = raw[: -len(candidate.suffix)]
    if not stem.strip():
        raise ValueError("输出名称无效")
    if any(ch in stem for ch in '<>:"|?*'):
        raise ValueError("输出名称包含非法字符")
    return stem, suffix


def _video_render_name(stem_template, source_stem, index):
    rendered = (
        stem_template.replace("{name}", source_stem)
        .replace("{index}", str(index))
        .strip()
    )
    if not rendered:
        raise ValueError("输出名称无效")
    if any(ch in rendered for ch in '<>:"|?*'):
        raise ValueError("输出名称包含非法字符")
    return rendered


def _video_named_target(output, name, source, index=1):
    if not str(name or "").strip():
        return str(output)
    out_dir, suffix = _video_output_location(output)
    stem_template, suffix = _video_name_parts(name, suffix)
    rendered = _video_render_name(stem_template, Path(source).stem, index)
    return str(out_dir / (rendered + suffix))


def build_video_cli_args(
    mode,
    inputs,
    output,
    *,
    codec="libx264",
    crf=23,
    preset="veryfast",
    width=0,
    height=0,
    fps=0,
    no_audio=False,
    reencode=False,
    audio_bitrate="128k",
    name="",
):
    files = [str(item).strip() for item in inputs or [] if str(item).strip()]
    target = str(output or "").strip()
    if not files:
        raise ValueError("请先选择输入视频")
    if not target:
        raise ValueError("请设置输出文件")
    normalized = str(mode or "convert").strip().lower()
    if normalized == "merge":
        if str(name or "").strip():
            target = _video_named_target(target, name, files[0], 1)
        _video_ensure_not_source(target, files)
        args = ["video", "merge", *files, "-o", target]
        if reencode:
            args.append("--reencode")
        args += ["--crf", str(int(crf)), "--preset", str(preset or "veryfast")]
        return args
    if len(files) != 1:
        raise ValueError("转码一次只能选择一个视频")
    if str(name or "").strip():
        target = _video_named_target(target, name, files[0], 1)
    _video_ensure_not_source(target, files)
    args = [
        "video",
        "convert",
        files[0],
        "-o",
        target,
        "--codec",
        str(codec or "libx264"),
        "--crf",
        str(int(crf)),
        "--preset",
        str(preset or "veryfast"),
        "--audio-bitrate",
        str(audio_bitrate or "128k"),
    ]
    if int(width or 0) > 0:
        args += ["--width", str(int(width))]
    if int(height or 0) > 0:
        args += ["--height", str(int(height))]
    if int(fps or 0) > 0:
        args += ["--fps", str(int(fps))]
    if no_audio:
        args.append("--no-audio")
    return args


def _video_batch_outputs(files, output, name=""):
    out_dir, suffix = _video_output_location(output)
    stem_template, suffix = _video_name_parts(name, suffix)
    has_template = "{name}" in stem_template or "{index}" in stem_template
    plain_multi = bool(stem_template) and not has_template and len(files) > 1
    used = set()
    source_keys = {_video_path_key(Path(item)) for item in files}
    outputs = []
    for index, item in enumerate(files, 1):
        source = Path(item)
        if stem_template:
            if has_template:
                base = _video_render_name(stem_template, source.stem, index)
            elif plain_multi:
                base = f"{stem_template}_{index}"
            else:
                base = stem_template
        else:
            base = source.stem + "_processed"
        candidate = out_dir / (base + suffix)
        counter = 2
        while True:
            key = _video_path_key(candidate)
            if key not in used and key not in source_keys:
                break
            candidate = out_dir / f"{base}_{counter}{suffix}"
            counter += 1
        used.add(key)
        outputs.append(str(candidate))
    return outputs


def build_video_cli_plan(
    mode,
    inputs,
    output,
    *,
    codec="libx264",
    crf=23,
    preset="veryfast",
    width=0,
    height=0,
    fps=0,
    no_audio=False,
    reencode=False,
    audio_bitrate="128k",
    name="",
):
    files = [str(item).strip() for item in inputs or [] if str(item).strip()]
    target = str(output or "").strip()
    if not files:
        raise ValueError("请先选择输入视频")
    if not target:
        raise ValueError("请设置输出文件")
    normalized = str(mode or "convert").strip().lower()
    options = dict(
        codec=codec,
        crf=crf,
        preset=preset,
        width=width,
        height=height,
        fps=fps,
        no_audio=no_audio,
        reencode=reencode,
        audio_bitrate=audio_bitrate,
    )
    if normalized == "merge" or len(files) == 1:
        return [
            build_video_cli_args(normalized, files, target, name=name, **options)
        ]
    outputs = _video_batch_outputs(files, target, name)
    return [
        build_video_cli_args("convert", [source], dest, **options)
        for source, dest in zip(files, outputs)
    ]


def worker_command(token: str, cli_args):
    if getattr(sys, "frozen", False):
        return [sys.executable or token, *cli_args]
    return [python_exe(), "-u", token, *cli_args]


def _make_combo(items, current=None):
    combo = QComboBox()
    for label, value in items:
        combo.addItem(label, value)
    if current is not None:
        index = combo.findData(current)
        if index >= 0:
            combo.setCurrentIndex(index)
    return combo


def _make_label(text, name=""):
    label = QLabel(text)
    if name:
        label.setObjectName(name)
    return label


def build_stylesheet(theme: str) -> str:
    palettes = {
        "blue": {
            "window": "#f2f7ff",
            "sidebar": "qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 #1746a2,stop:1 #2563eb)",
            "sidebarBorder": "#2563eb",
            "brand": "#ffffff",
            "sidebarMuted": "#c7ddff",
            "navText": "#dbeafe",
            "navSelectedBg": "#ffffff",
            "navSelectedText": "#1d4ed8",
            "navHover": "rgba(255,255,255,0.16)",
            "card": "#ffffff",
            "border": "#dbeafe",
            "title": "#12356f",
            "text": "#1e293b",
            "muted": "#64748b",
            "inputBg": "#f8fbff",
            "inputText": "#0f172a",
            "inputBorder": "#cbd5e1",
            "accent": "#2563eb",
            "accentHover": "#1d4ed8",
            "accentDisabled": "#93c5fd",
            "buttonBg": "#ffffff",
            "buttonText": "#1e3a8a",
            "buttonHover": "#eff6ff",
            "buttonDisabled": "#e2e8f0",
            "danger": "#dc2626",
            "dangerHover": "#b91c1c",
            "progressBg": "#dbeafe",
            "logBg": "#0b1220",
            "logText": "#dbeafe",
            "scrollbar": "#bfdbfe",
        },
        "white": {
            "window": "#f8fafc",
            "sidebar": "#ffffff",
            "sidebarBorder": "#e2e8f0",
            "brand": "#1d4ed8",
            "sidebarMuted": "#64748b",
            "navText": "#475569",
            "navSelectedBg": "#eff6ff",
            "navSelectedText": "#1d4ed8",
            "navHover": "#f1f5f9",
            "card": "#ffffff",
            "border": "#e2e8f0",
            "title": "#0f172a",
            "text": "#334155",
            "muted": "#64748b",
            "inputBg": "#ffffff",
            "inputText": "#0f172a",
            "inputBorder": "#cbd5e1",
            "accent": "#2563eb",
            "accentHover": "#1d4ed8",
            "accentDisabled": "#93c5fd",
            "buttonBg": "#ffffff",
            "buttonText": "#1e293b",
            "buttonHover": "#f1f5f9",
            "buttonDisabled": "#f1f5f9",
            "danger": "#dc2626",
            "dangerHover": "#b91c1c",
            "progressBg": "#e2e8f0",
            "logBg": "#ffffff",
            "logText": "#0f172a",
            "scrollbar": "#cbd5e1",
        },
        "dark": {
            "window": "#0f172a",
            "sidebar": "#0b1220",
            "sidebarBorder": "#1e293b",
            "brand": "#e2e8f0",
            "sidebarMuted": "#94a3b8",
            "navText": "#cbd5e1",
            "navSelectedBg": "#1d4ed8",
            "navSelectedText": "#ffffff",
            "navHover": "#1e293b",
            "card": "#1e293b",
            "border": "#334155",
            "title": "#f8fafc",
            "text": "#e2e8f0",
            "muted": "#94a3b8",
            "inputBg": "#0f172a",
            "inputText": "#f8fafc",
            "inputBorder": "#334155",
            "accent": "#3b82f6",
            "accentHover": "#60a5fa",
            "accentDisabled": "#1e40af",
            "buttonBg": "#1e293b",
            "buttonText": "#e2e8f0",
            "buttonHover": "#334155",
            "buttonDisabled": "#172033",
            "danger": "#ef4444",
            "dangerHover": "#dc2626",
            "progressBg": "#334155",
            "logBg": "#020617",
            "logText": "#cbd5e1",
            "scrollbar": "#475569",
        },
    }
    palette = palettes.get(theme, palettes["blue"])
    qss = """
QMainWindow, QWidget#content, QWidget#settingsContent { background: @@window@@; }
QWidget#content QLabel { color: @@text@@; font-size: 13px; }
QFrame#sidebar { background: @@sidebar@@; border: none; border-right: 1px solid @@sidebarBorder@@; }
QLabel#brand { color: @@brand@@; font-size: 22px; font-weight: 700; }
QLabel#brandSub { color: @@sidebarMuted@@; font-size: 12px; }
QListWidget#nav { background: transparent; border: none; color: @@navText@@; font-size: 15px; outline: 0; }
QListWidget#nav::item { padding: 13px 16px; margin: 4px 0; border-radius: 10px; }
QListWidget#nav::item:selected { background: @@navSelectedBg@@; color: @@navSelectedText@@; font-weight: 600; }
QListWidget#nav::item:hover { background: @@navHover@@; }
QScrollArea { background: transparent; border: none; }
QWidget#scrollContent { background: transparent; }
QFrame#card { background: @@card@@; border: 1px solid @@border@@; border-radius: 14px; }
QFrame#titleBar { background: transparent; border: none; }
QPushButton#titleBtn, QPushButton#closeBtn { background: transparent; color: @@muted@@; border: none; border-radius: 6px; padding: 2px 8px; font-weight: 600; font-size: 14px; }
QPushButton#titleBtn:hover { background: @@buttonHover@@; color: @@text@@; }
QPushButton#closeBtn:hover { background: @@danger@@; color: #ffffff; }
QLabel#pageTitle { color: @@title@@; font-size: 24px; font-weight: 700; }
QLabel#sectionTitle { color: @@title@@; font-size: 15px; font-weight: 700; }
QLabel#hint, QLabel#statusLabel, QLabel#settingsStatus { color: @@muted@@; font-size: 12px; }
QLineEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox, QComboBox { background: @@inputBg@@; color: @@inputText@@; border: 1px solid @@inputBorder@@; border-radius: 8px; padding: 7px 10px; selection-background-color: @@accent@@; selection-color: #ffffff; }
QLineEdit:focus, QPlainTextEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QComboBox:focus { border: 1px solid @@accent@@; }
QComboBox::drop-down { border: none; width: 24px; }
QComboBox QAbstractItemView { background: @@card@@; color: @@text@@; border: 1px solid @@border@@; selection-background-color: @@accent@@; selection-color: #ffffff; }
QPushButton { background: @@buttonBg@@; color: @@buttonText@@; border: 1px solid @@border@@; border-radius: 8px; padding: 8px 16px; font-weight: 600; }
QPushButton:hover { background: @@buttonHover@@; }
QPushButton:disabled { color: @@muted@@; background: @@buttonDisabled@@; }
QPushButton#primaryBtn { background: @@accent@@; color: #ffffff; border: 1px solid @@accent@@; }
QPushButton#primaryBtn:hover { background: @@accentHover@@; }
QPushButton#primaryBtn:disabled { background: @@accentDisabled@@; border-color: @@accentDisabled@@; color: #ffffff; }
QPushButton#dangerBtn { background: @@danger@@; color: #ffffff; border: 1px solid @@danger@@; }
QPushButton#dangerBtn:hover { background: @@dangerHover@@; }
QPushButton#dangerBtn:disabled { background: @@buttonDisabled@@; border-color: @@border@@; color: @@muted@@; }
QProgressBar { background: @@progressBg@@; border: none; border-radius: 7px; min-height: 14px; max-height: 14px; text-align: center; color: @@text@@; font-size: 11px; }
QProgressBar::chunk { background: @@accent@@; border-radius: 7px; }
QPlainTextEdit#logView { background: @@logBg@@; color: @@logText@@; border: 1px solid @@border@@; font-family: Consolas, 'Courier New', monospace; font-size: 12px; }
QListWidget#videoList, QListWidget#cookieProfileList { background: @@inputBg@@; color: @@inputText@@; border: 1px solid @@inputBorder@@; border-radius: 8px; padding: 6px; outline: 0; }
QFrame#previewPanel { background: @@inputBg@@; border: 1px solid @@border@@; border-radius: 10px; }
QLabel#previewImage { background: @@card@@; color: @@muted@@; border: 1px solid @@inputBorder@@; border-radius: 8px; padding: 6px; }
QListWidget#videoList::item, QListWidget#cookieProfileList::item { padding: 6px 4px; border-radius: 4px; }
QListWidget#videoList::item:hover, QListWidget#cookieProfileList::item:hover { background: @@buttonHover@@; }
QListWidget#videoList::item:selected, QListWidget#cookieProfileList::item:selected { background: @@progressBg@@; color: @@inputText@@; }
QCheckBox { color: @@text@@; spacing: 8px; }
QScrollBar:vertical { background: transparent; width: 8px; margin: 2px; }
QScrollBar::handle:vertical { background: @@scrollbar@@; border-radius: 4px; min-height: 30px; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
"""
    for key, value in palette.items():
        qss = qss.replace(f"@@{key}@@", value)
    return qss


class CrawlWorker(QThread):
    outputText = pyqtSignal(str)
    taskFinished = pyqtSignal(int, bool)

    def __init__(self, argv, cwd=None):
        super().__init__()
        self.argv = list(argv)
        self.cwd = cwd
        self._lock = threading.Lock()
        self._proc = None
        self._stopping = False

    def stop(self):
        with self._lock:
            self._stopping = True
            proc = self._proc
        if proc is not None and proc.poll() is None:
            self._kill_tree(proc)

    @staticmethod
    def _kill_tree(proc):
        pid = getattr(proc, "pid", None)
        if not pid:
            return
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    timeout=5,
                )
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        else:
            try:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def run(self):
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUNBUFFERED"] = "1"
        kwargs = dict(
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            cwd=self.cwd,
            env=env,
            bufsize=0,
        )
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        else:
            kwargs["start_new_session"] = True
        try:
            proc = subprocess.Popen(self.argv, **kwargs)
        except Exception as exc:
            self.outputText.emit(f"[启动失败] {exc}\n")
            self.taskFinished.emit(1, False)
            return
        with self._lock:
            self._proc = proc
            stopping = self._stopping
        if stopping:
            self._kill_tree(proc)
        decoder = getincrementaldecoder("utf-8")("replace")
        try:
            while True:
                chunk = proc.stdout.read(4096)
                if not chunk:
                    break
                text = decoder.decode(chunk)
                if text:
                    self.outputText.emit(text)
            tail = decoder.decode(b"", final=True)
            if tail:
                self.outputText.emit(tail)
        except Exception as exc:
            self.outputText.emit(f"\n[读取输出失败] {exc}\n")
        code = proc.wait()
        try:
            proc.stdout.close()
        except Exception:
            pass
        with self._lock:
            self._proc = None
            stopped = self._stopping
        self.taskFinished.emit(int(code if code is not None else 0), bool(stopped))


class PreviewLabel(QLabel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._source_pixmap = None

    def set_preview_pixmap(self, pixmap):
        self._source_pixmap = pixmap
        self._rescale()

    def clear_preview(self):
        self._source_pixmap = None
        self.clear()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._rescale()

    def _rescale(self):
        pixmap = self._source_pixmap
        if pixmap is None or pixmap.isNull():
            return
        size = self.size()
        if size.width() <= 0 or size.height() <= 0:
            return
        super().setPixmap(
            pixmap.scaled(
                size,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
        )


_PREVIEW_SSL_CONTEXT = None
_PREVIEW_SSL_CONTEXT_READY = False


def _preview_ssl_context():
    global _PREVIEW_SSL_CONTEXT, _PREVIEW_SSL_CONTEXT_READY
    if not _PREVIEW_SSL_CONTEXT_READY:
        _PREVIEW_SSL_CONTEXT_READY = True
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
        _PREVIEW_SSL_CONTEXT = context
    return _PREVIEW_SSL_CONTEXT


class _PreviewCAAdapter(requests.adapters.HTTPAdapter):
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


class ImageLoader(QThread):
    imageLoaded = pyqtSignal(str, bytes)
    imageFailed = pyqtSignal(str, str)

    def __init__(self, url, headers=None, proxy="", timeout=15):
        super().__init__()
        self.url = url
        self.headers = dict(headers or {})
        self.proxy = proxy
        self.timeout = timeout

    def run(self):
        session = None
        try:
            kwargs = {"headers": self.headers, "timeout": self.timeout}
            if self.proxy:
                kwargs["proxies"] = {"http": self.proxy, "https": self.proxy}
            context = _preview_ssl_context()
            if context is not None and hasattr(
                requests.adapters.HTTPAdapter,
                "build_connection_pool_key_attributes",
            ):
                session = requests.Session()
                adapter = _PreviewCAAdapter(
                    ssl_context=context,
                    max_retries=requests.adapters.Retry(total=0),
                )
                session.mount("http://", adapter)
                session.mount("https://", adapter)
                response = session.get(self.url, **kwargs)
            else:
                response = requests.get(self.url, **kwargs)
            status = int(getattr(response, "status_code", 200) or 200)
            if status >= 400:
                raise RuntimeError(f"HTTP {status}")
            data = response.content
            if not data:
                raise RuntimeError("图片内容为空")
            self.imageLoaded.emit(self.url, bytes(data))
        except Exception as exc:
            self.imageFailed.emit(self.url, str(exc))
        finally:
            if session is not None:
                session.close()


class UrlInput(QPlainTextEdit):
    submitRequested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setTabChangesFocus(True)
        self.setMinimumHeight(130)
        self.setPlaceholderText(
            "输入网址或分享口令；按回车立即开始，Shift+Enter 换行"
        )

    def insertFromMimeData(self, source):
        text = source.text() if source else ""
        urls = extract_urls(text)
        if urls and not self.toPlainText().strip():
            self.setPlainText("\n".join(urls))
            return
        super().insertFromMimeData(source)

    def keyPressEvent(self, event):
        blocked = (
            Qt.KeyboardModifier.ShiftModifier
            | Qt.KeyboardModifier.ControlModifier
            | Qt.KeyboardModifier.AltModifier
        )
        if (
            event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            and not (event.modifiers() & blocked)
        ):
            self.submitRequested.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class TitleBar(QFrame):
    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            handle = self.window().windowHandle()
            if handle is not None and handle.startSystemMove():
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            toggle = getattr(self.window(), "_toggle_maximize", None)
            if toggle is not None:
                toggle()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


class CrawlerWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.resize(1180, 800)
        self.setMinimumSize(940, 620)
        self.settings = {**DEFAULT_SETTINGS, "cookie_profiles": {}}
        self._cookie_profiles = {}
        self._cookie_site = "general"
        self._cookie_loading = False
        self.worker = None
        self._tasks = {}
        self._next_task_id = 1
        self._focused_task_id = None
        self._active_mode = None
        self._worker_output_chunks = []
        self._picker_homepage = ""
        self._picker_kind = ""
        self._list_kind = "douyin"
        self._page_animation = None
        self._current_theme = "blue"
        self._log_visible = True
        self._hidden_log_chunks = []
        self._hidden_log_size = 0
        self.search_worker = None
        self.video_worker = None
        self._video_tasks = []
        self._video_task_index = 0
        self._video_success = 0
        self._video_failed = 0
        self._video_stopping = False
        self._video_output_buffer = ""
        self._search_output_chunks = []
        self._search_results = []
        self._preview_cache = {}
        self._preview_request_url = ""
        self._preview_workers = []
        self._preview_candidates = []
        self._preview_index = 0
        self._preview_source = ""
        self._preview_failed_urls = set()
        self._build_ui()
        self._load_state()
        self.apply_theme(self.settings.get("theme", "blue"))
        self._switch_page(0, animate=False)
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(204)
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(18, 24, 18, 18)
        side_layout.setSpacing(4)
        side_layout.addWidget(_make_label("CrawlerTool", "brand"))
        side_layout.addWidget(_make_label("下载 · 搜索 · 管理", "brandSub"))
        side_layout.addSpacing(22)
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setFrameShape(QFrame.Shape.NoFrame)
        for text in ("爬取", "搜索", "视频", "设置"):
            self.nav.addItem(text)
        self.nav.currentRowChanged.connect(self._on_nav_changed)
        side_layout.addWidget(self.nav)
        side_layout.addStretch()
        side_layout.addWidget(_make_label("v1.7 · 桌面版", "brandSub"))

        content = QWidget()
        content.setObjectName("content")
        right = QVBoxLayout(content)
        right.setContentsMargins(26, 0, 26, 22)
        right.setSpacing(14)
        self.title_bar = TitleBar()
        self.title_bar.setObjectName("titleBar")
        self.title_bar.setFixedHeight(40)
        title_layout = QHBoxLayout(self.title_bar)
        title_layout.setContentsMargins(0, 6, 0, 0)
        title_layout.setSpacing(4)
        title_layout.addStretch()
        self.min_btn = QPushButton("−")
        self.min_btn.setObjectName("titleBtn")
        self.min_btn.setToolTip("最小化")
        self.min_btn.clicked.connect(self.showMinimized)
        self.max_btn = QPushButton("□")
        self.max_btn.setObjectName("titleBtn")
        self.max_btn.setToolTip("最大化 / 还原")
        self.max_btn.clicked.connect(self._toggle_maximize)
        self.close_btn = QPushButton("×")
        self.close_btn.setObjectName("closeBtn")
        self.close_btn.setToolTip("关闭")
        self.close_btn.clicked.connect(self.close)
        for button in (self.min_btn, self.max_btn, self.close_btn):
            button.setFixedSize(38, 28)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            title_layout.addWidget(button)
        right.addWidget(self.title_bar)
        self.detail_stack = QStackedWidget()
        self.detail_stack.addWidget(self._build_crawl_page())
        self.detail_stack.addWidget(self._build_search_page())
        self.detail_stack.addWidget(self._build_video_page())
        self.detail_stack.addWidget(self._build_settings_page())
        right.addWidget(self.detail_stack)

        root.addWidget(sidebar)
        root.addWidget(content, 1)

    def _build_crawl_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(_make_label("爬取", "pageTitle"))
        layout.addWidget(
            _make_label(
                "粘贴网址或分享口令，按回车或点击确定开始分析并下载",
                "hint",
            )
        )

        card = QFrame()
        card.setObjectName("card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(18, 18, 18, 18)
        card_layout.setSpacing(12)
        self.url_input = UrlInput()
        self.url_input.submitRequested.connect(self._start_crawl)
        self.url_input.textChanged.connect(self._on_url_text_changed)
        card_layout.addWidget(self.url_input)
        output_form = self._form()
        self.output_edit = QLineEdit()
        self.output_edit.setPlaceholderText("留空使用当前目录")
        output_form.addRow(
            "输出目录",
            self._row_widget(
                self.output_edit,
                "选择…",
                lambda: self._pick_dir(self.output_edit),
            ),
        )
        card_layout.addLayout(output_form)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.submit_btn = QPushButton("确定")
        self.submit_btn.setObjectName("primaryBtn")
        self.submit_btn.setMinimumWidth(110)
        self.submit_btn.clicked.connect(self._start_crawl)
        self.stop_btn = QPushButton("停止")
        self.stop_btn.setObjectName("dangerBtn")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._stop_crawl)
        self.toggle_log_btn = QPushButton("隐藏日志")
        self.toggle_log_btn.clicked.connect(self.toggle_log)
        self.clear_log_btn = QPushButton("清空日志")
        self.clear_log_btn.clicked.connect(self.clear_log)
        self.open_out_btn = QPushButton("打开输出目录")
        self.open_out_btn.clicked.connect(self.open_output_dir)
        buttons.addWidget(self.submit_btn)
        buttons.addWidget(self.stop_btn)
        buttons.addWidget(self.toggle_log_btn)
        buttons.addWidget(self.clear_log_btn)
        buttons.addWidget(self.open_out_btn)
        buttons.addStretch()
        card_layout.addLayout(buttons)
        layout.addWidget(card)

        self.picker_card = QFrame()
        self.picker_card.setObjectName("card")
        picker_layout = QVBoxLayout(self.picker_card)
        picker_layout.setContentsMargins(18, 14, 18, 16)
        picker_layout.setSpacing(10)
        picker_header = QHBoxLayout()
        picker_header.addWidget(_make_label("可下载的视频", "sectionTitle"))
        self.picker_count_label = _make_label("", "statusLabel")
        picker_header.addSpacing(10)
        picker_header.addWidget(self.picker_count_label)
        picker_header.addStretch()
        self.select_all_btn = QPushButton("全选")
        self.select_all_btn.clicked.connect(self.select_all_videos)
        self.select_none_btn = QPushButton("取消全选")
        self.select_none_btn.clicked.connect(self.select_no_videos)
        self.download_selected_btn = QPushButton("下载所选")
        self.download_selected_btn.setObjectName("primaryBtn")
        self.download_selected_btn.clicked.connect(self._start_selected_download)
        picker_header.addWidget(self.select_all_btn)
        picker_header.addWidget(self.select_none_btn)
        picker_header.addWidget(self.download_selected_btn)
        picker_layout.addLayout(picker_header)
        self.video_list = QListWidget()
        self.video_list.setObjectName("videoList")
        self.video_list.setMinimumHeight(140)
        self.video_list.setMaximumHeight(240)
        self.video_list.itemChanged.connect(self._update_picker_count)
        picker_layout.addWidget(self.video_list)
        self.picker_card.setVisible(False)
        layout.addWidget(self.picker_card)

        progress_card = QFrame()
        progress_card.setObjectName("card")
        progress_layout = QVBoxLayout(progress_card)
        progress_layout.setContentsMargins(18, 12, 18, 12)
        progress_layout.setSpacing(8)
        status_row = QHBoxLayout()
        self.status_label = _make_label("就绪", "statusLabel")
        status_row.addWidget(self.status_label)
        status_row.addStretch()
        progress_layout.addLayout(status_row)
        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("%p%")
        progress_layout.addWidget(self.progress_bar)
        layout.addWidget(progress_card)

        self.log_view = QPlainTextEdit()
        self.log_view.setObjectName("logView")
        self.log_view.setReadOnly(True)
        self.log_view.setPlaceholderText("下载与分析日志会显示在这里")
        layout.addWidget(self.log_view, 1)
        return page

    def _build_search_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(_make_label("搜索", "pageTitle"))
        layout.addWidget(
            _make_label(
                "通过 B 站、QQ 音乐 GitHub Releases等 搜索视频、图片、音乐与软件版本",
                "hint",
            )
        )

        card = QFrame()
        card.setObjectName("card")
        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(18, 18, 18, 18)
        card_layout.setSpacing(12)
        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("输入关键词、owner/repo 或 GitHub Release 链接，按回车或点击搜索")
        self.search_input.returnPressed.connect(self._start_search)
        self.search_source_combo = _make_combo(
            [
                ("全部来源", "all"),
                ("B 站", "bilibili"),
                ("抖音", "douyin"),
                ("爱奇艺", "iqiyi"),
                ("网易云音乐", "netease"),
                ("QQ 音乐", "qq"),
                ("酷狗音乐", "kugou"),
                ("GitHub Releases", "github"),
            ],
            "all",
        )
        self.search_kind_combo = _make_combo(
            [
                ("全部类型", "all"),
                ("视频", "video"),
                ("图片", "image"),
                ("音乐", "music"),
                ("软件", "software"),
            ],
            "all",
        )
        self.search_btn = QPushButton("搜索")
        self.search_btn.setObjectName("primaryBtn")
        self.search_btn.setMinimumWidth(100)
        self.search_btn.clicked.connect(self._start_search)
        self.search_stop_btn = QPushButton("停止搜索")
        self.search_stop_btn.setEnabled(False)
        self.search_stop_btn.clicked.connect(self._stop_search)
        controls.addWidget(self.search_input, 1)
        controls.addWidget(self.search_source_combo)
        controls.addWidget(self.search_kind_combo)
        controls.addWidget(self.search_btn)
        controls.addWidget(self.search_stop_btn)
        card_layout.addLayout(controls)
        layout.addWidget(card)

        results_card = QFrame()
        results_card.setObjectName("card")
        results_layout = QVBoxLayout(results_card)
        results_layout.setContentsMargins(18, 14, 18, 16)
        results_layout.setSpacing(10)
        header = QHBoxLayout()
        header.addWidget(_make_label("搜索结果", "sectionTitle"))
        self.search_count_label = _make_label("", "statusLabel")
        header.addSpacing(10)
        header.addWidget(self.search_count_label)
        header.addStretch()
        self.search_select_all_btn = QPushButton("全选")
        self.search_select_all_btn.clicked.connect(self.select_all_search)
        self.search_select_none_btn = QPushButton("取消全选")
        self.search_select_none_btn.clicked.connect(self.select_no_search)
        self.search_preview_btn = QPushButton("在线预览")
        self.search_preview_btn.clicked.connect(self.preview_selected_search)
        self.search_download_btn = QPushButton("下载所选")
        self.search_download_btn.setObjectName("primaryBtn")
        self.search_download_btn.clicked.connect(self._start_search_download)
        self.search_clear_btn = QPushButton("清空结果")
        self.search_clear_btn.clicked.connect(self._clear_search_results)
        header.addWidget(self.search_select_all_btn)
        header.addWidget(self.search_select_none_btn)
        header.addWidget(self.search_preview_btn)
        header.addWidget(self.search_download_btn)
        header.addWidget(self.search_clear_btn)
        results_layout.addLayout(header)
        self.search_status_label = _make_label(
            "输入关键词开始搜索；抖音搜索需要在设置中填写 Cookie；选择 GitHub Releases 或输入 owner/repo / Release 链接可列出并勾选软件版本。",
            "statusLabel",
        )
        results_layout.addWidget(self.search_status_label)
        body = QHBoxLayout()
        body.setSpacing(12)
        self.search_result_list = QListWidget()
        self.search_result_list.setObjectName("videoList")
        self.search_result_list.itemChanged.connect(self._update_search_count)
        self.search_result_list.itemDoubleClicked.connect(self._preview_search_item)
        self.search_result_list.currentItemChanged.connect(
            self._on_search_current_changed
        )
        self.search_result_list.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu
        )
        self.search_result_list.customContextMenuRequested.connect(
            self._show_search_context_menu
        )
        body.addWidget(self.search_result_list, 1)
        preview_panel = QFrame()
        preview_panel.setObjectName("previewPanel")
        preview_panel.setFixedWidth(340)
        preview_layout = QVBoxLayout(preview_panel)
        preview_layout.setContentsMargins(12, 12, 12, 12)
        preview_layout.setSpacing(8)
        preview_layout.addWidget(_make_label("封面 / 图片预览", "sectionTitle"))
        self.search_preview_label = PreviewLabel()
        self.search_preview_label.setObjectName("previewImage")
        self.search_preview_label.setMinimumSize(300, 230)
        self.search_preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.search_preview_label.setWordWrap(True)
        self.search_preview_label.setText("选择左侧结果预览封面或图片")
        preview_layout.addWidget(self.search_preview_label)
        pager = QHBoxLayout()
        pager.setSpacing(8)
        self.search_preview_prev_btn = QPushButton("上一张")
        self.search_preview_prev_btn.setEnabled(False)
        self.search_preview_prev_btn.clicked.connect(self._show_prev_preview_image)
        self.search_preview_pager_label = _make_label("", "statusLabel")
        self.search_preview_pager_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.search_preview_next_btn = QPushButton("下一张")
        self.search_preview_next_btn.setEnabled(False)
        self.search_preview_next_btn.clicked.connect(self._show_next_preview_image)
        pager.addWidget(self.search_preview_prev_btn)
        pager.addWidget(self.search_preview_pager_label, 1)
        pager.addWidget(self.search_preview_next_btn)
        preview_layout.addLayout(pager)
        self.search_preview_title = _make_label("", "sectionTitle")
        self.search_preview_title.setWordWrap(True)
        preview_layout.addWidget(self.search_preview_title)
        self.search_preview_meta = _make_label("", "statusLabel")
        self.search_preview_meta.setWordWrap(True)
        preview_layout.addWidget(self.search_preview_meta)
        self.search_preview_open_btn = QPushButton("在浏览器打开")
        self.search_preview_open_btn.clicked.connect(self.preview_selected_search)
        preview_layout.addWidget(self.search_preview_open_btn)
        preview_layout.addStretch()
        body.addWidget(preview_panel)
        results_layout.addLayout(body, 1)
        layout.addWidget(results_card, 1)
        self._update_search_count()
        return page

    def _card(self, title: str):
        frame = QFrame()
        frame.setObjectName("card")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(20, 16, 20, 18)
        layout.setSpacing(12)
        layout.addWidget(_make_label(title, "sectionTitle"))
        return frame, layout

    def _form(self):
        form = QFormLayout()
        form.setSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        return form

    def _row_widget(self, edit, button_text, callback):
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addWidget(edit, 1)
        button = QPushButton(button_text)
        button.clicked.connect(callback)
        row.addWidget(button)
        return holder

    def _build_video_page(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        content.setObjectName("scrollContent")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 8, 8)
        layout.setSpacing(12)
        layout.addWidget(_make_label("视频处理", "pageTitle"))
        layout.addWidget(
            _make_label(
                "转码、转换格式或合并视频",
                "hint",
            )
        )
        input_card, input_layout = self._card("输入与输出")
        form = self._form()
        self.video_mode_combo = _make_combo(
            [
                ("转码 / 转格式", "convert"),
                ("合并视频", "merge"),
            ],
            "convert",
        )
        form.addRow("处理方式", self.video_mode_combo)
        self.video_source_list = QListWidget()
        self.video_source_list.setObjectName("videoList")
        self.video_source_list.setMinimumHeight(112)
        self.video_source_list.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        form.addRow("输入视频", self.video_source_list)
        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.video_add_btn = QPushButton("添加视频")
        self.video_add_btn.clicked.connect(self._video_add_files)
        self.video_remove_btn = QPushButton("移除选中")
        self.video_remove_btn.clicked.connect(self._video_remove_selected)
        self.video_clear_btn = QPushButton("清空")
        self.video_clear_btn.clicked.connect(self._video_clear_sources)
        buttons.addWidget(self.video_add_btn)
        buttons.addWidget(self.video_remove_btn)
        buttons.addWidget(self.video_clear_btn)
        buttons.addStretch()
        form.addRow("", self._layout_widget(buttons))
        self.video_output_edit = QLineEdit()
        self.video_output_edit.setPlaceholderText(
            "输出文件路径（扩展名决定格式；批量转码时按该目录与扩展名生成 原名_processed 文件）"
        )
        form.addRow(
            "输出文件",
            self._row_widget(self.video_output_edit, "保存到…", self._video_pick_output),
        )
        self.video_name_edit = QLineEdit()
        self.video_name_edit.setPlaceholderText(
            "可选：自定义输出名称（不含扩展名）；支持 {name} 原名与 {index} 序号，批量时自动追加序号"
        )
        form.addRow("输出名称", self.video_name_edit)
        input_layout.addLayout(form)
        layout.addWidget(input_card)

        option_card, option_layout = self._card("处理参数")
        option_form = self._form()
        self.video_codec_combo = _make_combo(
            [
                ("H.264 (libx264)", "libx264"),
                ("H.265 (libx265)", "libx265"),
                ("VP9 (libvpx-vp9)", "libvpx-vp9"),
                ("MPEG-4", "mpeg4"),
                ("不重编码 (copy)", "copy"),
            ],
            "libx264",
        )
        option_form.addRow("视频编码", self.video_codec_combo)
        self.video_preset_combo = _make_combo(
            [
                ("veryfast", "veryfast"),
                ("fast", "fast"),
                ("medium", "medium"),
                ("slow", "slow"),
            ],
            "veryfast",
        )
        option_form.addRow("编码预设", self.video_preset_combo)
        self.video_crf_spin = QSpinBox()
        self.video_crf_spin.setRange(0, 51)
        self.video_crf_spin.setValue(23)
        option_form.addRow("质量 (CRF)", self.video_crf_spin)
        self.video_width_spin = QSpinBox()
        self.video_width_spin.setRange(0, 7680)
        self.video_width_spin.setSpecialValueText("原始")
        self.video_width_spin.setValue(0)
        option_form.addRow("缩放宽度", self.video_width_spin)
        self.video_height_spin = QSpinBox()
        self.video_height_spin.setRange(0, 4320)
        self.video_height_spin.setSpecialValueText("原始")
        self.video_height_spin.setValue(0)
        option_form.addRow("缩放高度", self.video_height_spin)
        self.video_fps_spin = QSpinBox()
        self.video_fps_spin.setRange(0, 240)
        self.video_fps_spin.setSpecialValueText("原始")
        self.video_fps_spin.setValue(0)
        option_form.addRow("帧率", self.video_fps_spin)
        self.video_audio_bitrate_combo = _make_combo(
            [
                ("128k", "128k"),
                ("192k", "192k"),
                ("256k", "256k"),
                ("320k", "320k"),
            ],
            "128k",
        )
        option_form.addRow("音频码率", self.video_audio_bitrate_combo)
        self.video_no_audio_check = QCheckBox("去除音轨")
        option_form.addRow("音频", self.video_no_audio_check)
        self.video_reencode_check = QCheckBox("合并前统一重新编码（编码不一致时勾选）")
        option_form.addRow("合并选项", self.video_reencode_check)
        option_layout.addLayout(option_form)
        layout.addWidget(option_card)

        action_row = QHBoxLayout()
        action_row.setSpacing(8)
        self.video_start_btn = QPushButton("开始处理")
        self.video_start_btn.setObjectName("primaryBtn")
        self.video_start_btn.clicked.connect(self._start_video_process)
        self.video_stop_btn = QPushButton("停止")
        self.video_stop_btn.setEnabled(False)
        self.video_stop_btn.clicked.connect(self._stop_video_process)
        self.video_status_label = _make_label("选择视频后开始处理", "statusLabel")
        action_row.addWidget(self.video_start_btn)
        action_row.addWidget(self.video_stop_btn)
        action_row.addSpacing(8)
        action_row.addWidget(self.video_status_label)
        action_row.addStretch()
        layout.addLayout(action_row)

        log_card, log_layout = self._card("处理日志")
        self.video_log_view = QPlainTextEdit()
        self.video_log_view.setReadOnly(True)
        self.video_log_view.setMinimumHeight(150)
        self.video_log_view.setPlaceholderText("视频处理日志会显示在这里")
        log_layout.addWidget(self.video_log_view)
        layout.addWidget(log_card, 1)
        scroll.setWidget(content)
        return scroll

    def _layout_widget(self, layout):
        holder = QWidget()
        holder.setLayout(layout)
        return holder

    def _video_add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "选择视频文件",
            "",
            "视频文件(*.mp4 *.mkv *.mov *.avi *.webm *.flv *.ts *.m4v *.wmv);;全部文件(*)",
        )
        for path in paths:
            self._video_add_path(path)

    def _video_add_path(self, path):
        text = str(path or "").strip()
        if not text:
            return
        existing = {
            self.video_source_list.item(index).text()
            for index in range(self.video_source_list.count())
        }
        if text in existing:
            return
        self.video_source_list.addItem(text)
        if not self.video_output_edit.text().strip():
            source = Path(text)
            mode = self.video_mode_combo.currentData()
            if mode == "merge":
                target = source.with_name(source.stem + "_merged.mp4")
            else:
                target = source.with_name(source.stem + "_processed" + (source.suffix or ".mp4"))
            self.video_output_edit.setText(str(target))

    def _video_remove_selected(self):
        rows = sorted(
            self.video_source_list.row(item)
            for item in self.video_source_list.selectedItems()
        )
        for row in reversed(rows):
            self.video_source_list.takeItem(row)

    def _video_clear_sources(self):
        self.video_source_list.clear()

    def _video_pick_output(self):
        current = self.video_output_edit.text().strip()
        start = current or (
            self.video_source_list.item(0).text()
            if self.video_source_list.count()
            else ""
        )
        path, _ = QFileDialog.getSaveFileName(
            self,
            "选择输出文件",
            start,
            "MP4 视频(*.mp4);;WebM 视频(*.webm);;MKV 视频(*.mkv);;所有文件(*)",
        )
        if path:
            self.video_output_edit.setText(path)

    def _video_collect_inputs(self):
        return [
            self.video_source_list.item(index).text()
            for index in range(self.video_source_list.count())
        ]

    def video_cli_tasks(self):
        return build_video_cli_plan(
            self.video_mode_combo.currentData(),
            self._video_collect_inputs(),
            self.video_output_edit.text(),
            codec=self.video_codec_combo.currentData(),
            crf=self.video_crf_spin.value(),
            preset=self.video_preset_combo.currentData(),
            width=self.video_width_spin.value(),
            height=self.video_height_spin.value(),
            fps=self.video_fps_spin.value(),
            no_audio=self.video_no_audio_check.isChecked(),
            reencode=self.video_reencode_check.isChecked(),
            audio_bitrate=self.video_audio_bitrate_combo.currentData(),
            name=self.video_name_edit.text(),
        )

    def video_cli_args(self):
        return self.video_cli_tasks()[0]

    def _set_video_busy(self, busy: bool):
        self.video_start_btn.setEnabled(not busy)
        self.video_stop_btn.setEnabled(busy)
        for widget in (
            self.video_mode_combo,
            self.video_source_list,
            self.video_add_btn,
            self.video_remove_btn,
            self.video_clear_btn,
            self.video_output_edit,
            self.video_name_edit,
            self.video_codec_combo,
            self.video_preset_combo,
            self.video_crf_spin,
            self.video_width_spin,
            self.video_height_spin,
            self.video_fps_spin,
            self.video_audio_bitrate_combo,
            self.video_no_audio_check,
            self.video_reencode_check,
        ):
            widget.setEnabled(not busy)

    def _start_video_process(self):
        if self.video_worker is not None and self.video_worker.isRunning():
            self.video_status_label.setText("视频处理正在进行中…")
            return
        try:
            tasks = self.video_cli_tasks()
        except ValueError as exc:
            self.video_status_label.setText(f"无法开始: {exc}")
            return
        self.video_log_view.clear()
        self._video_tasks = list(tasks)
        self._video_task_index = 0
        self._video_success = 0
        self._video_failed = 0
        self._video_stopping = False
        self._video_output_buffer = ""
        self.video_status_label.setText("视频处理中…")
        self._set_video_busy(True)
        if len(self._video_tasks) > 1:
            self.video_log_view.appendPlainText(f"共 {len(self._video_tasks)} 个视频任务")
        self._start_next_video_task()

    def _start_next_video_task(self):
        if self._video_task_index >= len(self._video_tasks):
            self._finish_video_batch()
            return
        self._video_output_buffer = ""
        cli_args = self._video_tasks[self._video_task_index]
        argv = worker_command(DEFAULT_TOOL, cli_args)
        if len(self._video_tasks) > 1:
            self.video_log_view.appendPlainText(
                f"[{self._video_task_index + 1}/{len(self._video_tasks)}]"
            )
        self.video_log_view.appendPlainText("$ " + format_cmd_for_log(argv))
        worker = CrawlWorker(argv, cwd=HERE)
        worker.outputText.connect(self._on_video_output)
        worker.taskFinished.connect(self._on_video_finished)
        self.video_worker = worker
        worker.start()

    def _append_video_log(self, message: str):
        text = self.video_log_view.toPlainText()
        if text and not text.endswith("\n"):
            self.video_log_view.appendPlainText("")
        self.video_log_view.appendPlainText(message)

    def _video_remove_output(self, cli_args):
        output = _video_task_output(cli_args)
        if not output:
            return ""
        output_key = _video_path_key(output)
        for item in _video_task_inputs(cli_args):
            if output_key == _video_path_key(item):
                return ""
        path = Path(output)
        try:
            if path.exists():
                path.unlink()
                return output
        except OSError:
            return ""
        return ""

    def _emit_video_output(self, text: str, final: bool = False):
        buffer = getattr(self, "_video_output_buffer", "") + str(text or "")
        buffer = buffer.replace("\r\n", "\n").replace("\r", "\n")
        if final:
            chunk = buffer
            self._video_output_buffer = ""
        else:
            index = buffer.rfind("\n")
            if index < 0:
                self._video_output_buffer = buffer
                return
            chunk = buffer[: index + 1]
            self._video_output_buffer = buffer[index + 1 :]
        cleaned = filter_video_log(chunk)
        if not cleaned:
            return
        cursor = self.video_log_view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(cleaned)
        self.video_log_view.setTextCursor(cursor)
        self.video_log_view.ensureCursorVisible()

    def _on_video_output(self, text: str):
        worker = self.video_worker
        if worker is None:
            return
        sender = self.sender()
        if sender is not None and sender is not worker:
            return
        self._emit_video_output(text)

    def _finish_video_batch(self):
        total = len(self._video_tasks)
        last_code = getattr(self, "_video_last_code", 0)
        self._video_output_buffer = ""
        if total <= 1:
            if self._video_failed:
                message = f"视频处理失败 (退出码 {last_code})"
            else:
                message = "视频处理完成"
        elif self._video_failed == 0:
            message = f"视频处理完成 (成功 {self._video_success} 个)"
        elif self._video_success == 0:
            message = f"视频处理失败 (失败 {self._video_failed} 个)"
        else:
            message = (
                f"视频处理完成 (成功 {self._video_success} 个，"
                f"失败 {self._video_failed} 个)"
            )
        self._append_video_log(message)
        self.video_status_label.setText(message)
        self._set_video_busy(False)

    def _on_video_finished(self, code: int, stopped: bool):
        worker = self.video_worker
        if worker is None:
            return
        sender = self.sender()
        if sender is not None and sender is not worker:
            return
        self.video_worker = None
        self._video_last_code = code
        self._emit_video_output("", final=True)
        current_args = (
            self._video_tasks[self._video_task_index]
            if self._video_task_index < len(self._video_tasks)
            else []
        )
        if stopped or (self._video_stopping and code != 0):
            removed = self._video_remove_output(current_args)
            self._video_tasks = []
            self._video_stopping = False
            message = "视频处理已停止"
            self._append_video_log(message)
            if removed:
                self._append_video_log(f"已删除未完成的输出: {removed}")
            self.video_status_label.setText(message)
            self._set_video_busy(False)
            return
        if code == 0:
            self._video_success += 1
        else:
            removed = self._video_remove_output(current_args)
            self._video_failed += 1
            self._append_video_log(f"任务失败 (退出码 {code})")
            if removed:
                self._append_video_log(f"已删除未完成的输出: {removed}")
        self._video_task_index += 1
        if self._video_task_index < len(self._video_tasks):
            self._start_next_video_task()
            return
        self._finish_video_batch()

    def _stop_video_process(self):
        worker = self.video_worker
        if worker is None:
            return
        self._video_stopping = True
        self._video_tasks = self._video_tasks[: self._video_task_index + 1]
        self.video_stop_btn.setEnabled(False)
        self.video_status_label.setText("正在停止…")
        worker.stop()

    def _build_settings_page(self):
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        content.setObjectName("scrollContent")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(0, 0, 8, 8)
        layout.setSpacing(14)

        header = QHBoxLayout()
        header.addWidget(_make_label("设置", "pageTitle"))
        self.settings_status_label = _make_label("设置保存在本机", "settingsStatus")
        header.addSpacing(12)
        header.addWidget(self.settings_status_label)
        header.addStretch()
        self.save_settings_btn = QPushButton("保存设置")
        self.save_settings_btn.setObjectName("primaryBtn")
        self.save_settings_btn.clicked.connect(self._save_settings)
        self.reset_settings_btn = QPushButton("恢复默认")
        self.reset_settings_btn.clicked.connect(self._reset_settings)
        header.addWidget(self.save_settings_btn)
        header.addWidget(self.reset_settings_btn)
        layout.addLayout(header)

        download_card, card_layout = self._card("下载设置")
        form = self._form()
        self.workers_spin = QSpinBox()
        self.workers_spin.setRange(1, 64)
        self.workers_spin.setValue(12)
        self.workers_spin.setSuffix(" 线程")
        form.addRow("下载线程数", self.workers_spin)
        self.parts_spin = QSpinBox()
        self.parts_spin.setRange(1, 64)
        self.parts_spin.setValue(8)
        self.parts_spin.setSuffix(" 连接")
        form.addRow("分块连接数", self.parts_spin)
        self.speed_edit = QLineEdit()
        self.speed_edit.setPlaceholderText("不限速，如 2M / 500K")
        form.addRow("下载限速", self.speed_edit)
        self.timeout_spin = QDoubleSpinBox()
        self.timeout_spin.setRange(1, 600)
        self.timeout_spin.setDecimals(1)
        self.timeout_spin.setValue(30)
        self.timeout_spin.setSuffix(" 秒")
        form.addRow("超时时间", self.timeout_spin)
        self.retries_spin = QSpinBox()
        self.retries_spin.setRange(0, 20)
        self.retries_spin.setValue(3)
        form.addRow("失败重试", self.retries_spin)
        self.video_format_combo = _make_combo(
            [(x, x) for x in ("mp4", "mkv", "mov", "webm", "avi", "flv", "ts")],
            "mp4",
        )
        form.addRow("视频格式", self.video_format_combo)
        self.image_format_combo = _make_combo(
            [("保留原格式", "")]
            + [(x, x) for x in ("jpg", "jpeg", "png", "webp", "bmp")],
            "",
        )
        form.addRow("图片格式", self.image_format_combo)
        self.audio_format_combo = _make_combo(
            [(x, x) for x in ("mp3", "m4a", "wav", "flac")],
            "mp3",
        )
        form.addRow("音频格式", self.audio_format_combo)
        options = QHBoxLayout()
        self.audio_only_check = QCheckBox("仅下载音频")
        self.dry_run_check = QCheckBox("只分析不下载")
        options.addWidget(self.audio_only_check)
        options.addWidget(self.dry_run_check)
        options.addStretch()
        form.addRow("下载选项", options)
        card_layout.addLayout(form)
        layout.addWidget(download_card)

        cookie_card, cookie_layout = self._card("Cookie 管理")
        cookie_form = self._form()
        self.cookie_site_combo = _make_combo(cookie_site_options(), "general")
        self.cookie_site_combo.currentIndexChanged.connect(self._on_cookie_site_changed)
        cookie_form.addRow("Cookie 网站", self.cookie_site_combo)
        self.cookie_profile_list = QListWidget()
        self.cookie_profile_list.setObjectName("cookieProfileList")
        self.cookie_profile_list.setMinimumHeight(92)
        self.cookie_profile_list.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.cookie_profile_list.itemClicked.connect(self._on_cookie_profile_clicked)
        cookie_form.addRow("已配置网站", self.cookie_profile_list)
        self.cookie_edit = QPlainTextEdit()
        self.cookie_edit.setFixedHeight(78)
        self.cookie_edit.setPlaceholderText("name=value; name2=value2")
        cookie_form.addRow("Cookie 字符串", self.cookie_edit)
        self.cookie_file_edit = QLineEdit()
        self.cookie_file_edit.setPlaceholderText("cookies.txt 或浏览器导出的 JSON")
        cookie_form.addRow(
            "Cookie 文件",
            self._row_widget(
                self.cookie_file_edit,
                "选择文件…",
                self._pick_cookie_file,
            ),
        )
        self.cookie_browser_combo = _make_combo(
            [
                ("不使用", ""),
                ("Edge", "edge"),
                ("Chrome", "chrome"),
                ("Firefox", "firefox"),
                ("Safari", "safari"),
            ],
            "",
        )
        cookie_form.addRow("从浏览器读取", self.cookie_browser_combo)
        cookie_layout.addLayout(cookie_form)
        cookie_footer = QHBoxLayout()
        self.cookie_status_label = _make_label("未设置 Cookie", "statusLabel")
        cookie_footer.addWidget(self.cookie_status_label)
        cookie_footer.addStretch()
        self.cookie_import_btn = QPushButton("导入多个 Cookie…")
        self.cookie_import_btn.clicked.connect(self._import_cookie_files)
        self.cookie_validate_btn = QPushButton("校验 Cookie")
        self.cookie_validate_btn.clicked.connect(self._validate_cookie)
        self.cookie_clear_btn = QPushButton("清除 Cookie")
        self.cookie_clear_btn.clicked.connect(self._clear_cookie)
        cookie_footer.addWidget(self.cookie_import_btn)
        cookie_footer.addWidget(self.cookie_validate_btn)
        cookie_footer.addWidget(self.cookie_clear_btn)
        cookie_layout.addLayout(cookie_footer)
        layout.addWidget(cookie_card)

        net_card, net_layout = self._card("网络与指纹")
        net_form = self._form()
        self.proxy_edit = QLineEdit()
        self.proxy_edit.setPlaceholderText("http://127.0.0.1:7890")
        net_form.addRow("代理地址", self.proxy_edit)
        self.ua_edit = QLineEdit()
        self.ua_edit.setPlaceholderText("留空使用内置 Chrome UA")
        net_form.addRow("User-Agent", self.ua_edit)
        self.stealth_combo = _make_combo(
            [("自动", "auto"), ("curl_cffi", "curl_cffi"), ("tls_client.exe", "exe"), ("关闭", "off")],
            "auto",
        )
        net_form.addRow("TLS 指纹后端", self.stealth_combo)
        self.fingerprint_combo = _make_combo(
            [
                ("跟随系统", "auto"),
                ("Windows", "windows"),
                ("macOS", "macos"),
                ("Linux", "linux"),
                ("关闭", "off"),
            ],
            "auto",
        )
        net_form.addRow("设备指纹", self.fingerprint_combo)
        self.headers_edit = QPlainTextEdit()
        self.headers_edit.setFixedHeight(62)
        self.headers_edit.setPlaceholderText("每行一个请求头，如 Referer: https://x.com")
        net_form.addRow("自定义请求头", self.headers_edit)
        net_options = QHBoxLayout()
        self.stealth_js_check = QCheckBox("注入反检测 JS")
        self.browser_visible_check = QCheckBox("显示无头浏览器窗口")
        net_options.addWidget(self.stealth_js_check)
        net_options.addWidget(self.browser_visible_check)
        net_options.addStretch()
        net_form.addRow("浏览器选项", net_options)
        net_layout.addLayout(net_form)
        layout.addWidget(net_card)

        appearance_card, appearance_layout = self._card("外观与通用")
        appearance_form = self._form()
        self.theme_combo = _make_combo(
            [("蓝白", "blue"), ("纯白", "white"), ("深色", "dark")],
            "blue",
        )
        self.theme_combo.currentIndexChanged.connect(self._on_theme_changed)
        appearance_form.addRow("主题", self.theme_combo)
        self.debug_check = QCheckBox("输出调试信息（--debug）")
        appearance_form.addRow("调试", self.debug_check)
        appearance_layout.addLayout(appearance_form)
        layout.addWidget(appearance_card)
        layout.addStretch()

        scroll.setWidget(content)
        return scroll

    def _pick_dir(self, edit):
        path = QFileDialog.getExistingDirectory(self, "选择输出目录")
        if path:
            edit.setText(path)

    def _pick_cookie_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择 Cookie 文件", "", "Cookie 文件(*.txt *.json);;全部文件(*)"
        )
        if not path:
            return
        self._save_current_cookie_profile()
        current = normalize_cookie_site(self._cookie_site)
        detected = detect_cookie_site(path)
        target = detected if current == "general" and detected != "general" else current
        if target != current:
            self._select_cookie_site(target, save_current=False)
        self.cookie_file_edit.setText(_copy_cookie_file(path))
        self._save_current_cookie_profile()
        self._refresh_cookie_profile_list()
        self._update_cookie_status()

    def _save_current_cookie_profile(self, site=None):
        if getattr(self, "_cookie_loading", False):
            return
        if not hasattr(self, "cookie_edit"):
            return
        key = normalize_cookie_site(site or self._cookie_site)
        raw_file = self.cookie_file_edit.text().strip()
        stored_file = _copy_cookie_file(raw_file) if raw_file else ""
        if stored_file != raw_file:
            self.cookie_file_edit.setText(stored_file)
        profile = {
            "cookie": self.cookie_edit.toPlainText().strip(),
            "cookie_file": stored_file,
            "cookies_from_browser": self.cookie_browser_combo.currentData() or "",
        }
        if any(profile.values()):
            self._cookie_profiles[key] = profile
        else:
            self._cookie_profiles.pop(key, None)

    def _load_cookie_profile_into_widgets(self, site):
        key = normalize_cookie_site(site)
        profile = self._cookie_profiles.get(key) or {}
        previous = self._cookie_loading
        self._cookie_loading = True
        try:
            self.cookie_edit.setPlainText(str(profile.get("cookie", "")))
            self.cookie_file_edit.setText(str(profile.get("cookie_file", "")))
            browser = str(profile.get("cookies_from_browser", ""))
            index = self.cookie_browser_combo.findData(browser)
            self.cookie_browser_combo.blockSignals(True)
            self.cookie_browser_combo.setCurrentIndex(index if index >= 0 else 0)
            self.cookie_browser_combo.blockSignals(False)
        finally:
            self._cookie_loading = previous

    def _select_cookie_site(self, site, save_current=True):
        key = normalize_cookie_site(site)
        if save_current:
            self._save_current_cookie_profile()
        self._cookie_site = key
        index = self.cookie_site_combo.findData(key)
        if index < 0:
            index = 0
            self._cookie_site = "general"
        self._cookie_loading = True
        self.cookie_site_combo.blockSignals(True)
        self.cookie_site_combo.setCurrentIndex(index)
        self.cookie_site_combo.blockSignals(False)
        self._cookie_loading = False
        self._load_cookie_profile_into_widgets(self._cookie_site)
        self._refresh_cookie_profile_list()
        self._update_cookie_status()

    def _on_cookie_site_changed(self, _index=0):
        if self._cookie_loading:
            return
        site = normalize_cookie_site(self.cookie_site_combo.currentData())
        if site == self._cookie_site:
            return
        self._save_current_cookie_profile()
        self._cookie_site = site
        self._load_cookie_profile_into_widgets(site)
        self._refresh_cookie_profile_list()
        self._update_cookie_status()

    def _on_cookie_profile_clicked(self, item):
        if item is None:
            return
        site = item.data(Qt.ItemDataRole.UserRole)
        if site:
            self._select_cookie_site(str(site))

    def _refresh_cookie_profile_list(self):
        if not hasattr(self, "cookie_profile_list"):
            return
        self.cookie_profile_list.clear()
        active_item = None
        for label, key in cookie_site_options():
            profile = self._cookie_profiles.get(key)
            if not isinstance(profile, dict):
                continue
            if not any(
                str(profile.get(field, "") or "").strip()
                for field in ("cookie", "cookie_file", "cookies_from_browser")
            ):
                continue
            cookie_count = _cookie_text_count(profile.get("cookie"))
            file_count = _cookie_file_count(profile.get("cookie_file"))
            details = []
            if profile.get("cookie_file"):
                details.append(Path(str(profile["cookie_file"])).name)
            if profile.get("cookies_from_browser"):
                browser = str(profile.get("cookies_from_browser"))
                details.append("浏览器:" + browser)
            if cookie_count:
                details.append(f"字符串 {cookie_count} 条")
            if file_count:
                details.append(f"文件 {file_count} 条")
            text = f"{label} · " + (" / ".join(details) if details else "已配置")
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, key)
            self.cookie_profile_list.addItem(item)
            if key == self._cookie_site:
                active_item = item
        if active_item is not None:
            self.cookie_profile_list.setCurrentItem(active_item)

    def _import_cookie_files(self):
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "导入多个 Cookie 文件",
            "",
            "Cookie 文件(*.txt *.json);;全部文件(*)",
        )
        if not paths:
            return
        self._save_current_cookie_profile()
        current = normalize_cookie_site(self._cookie_site)
        imported_sites = []
        for raw in paths:
            path = str(raw or "").strip()
            if not path:
                continue
            site = detect_cookie_site(path)
            if site == "general" and current != "general":
                site = current
            profile = self._cookie_profiles.setdefault(
                site,
                {"cookie": "", "cookie_file": "", "cookies_from_browser": ""},
            )
            profile["cookie_file"] = _copy_cookie_file(path)
            imported_sites.append(site)
        if not imported_sites:
            return
        if (
            current == "general"
            and imported_sites[0] != "general"
            and not self._cookie_profiles.get("general")
        ):
            target = imported_sites[0]
        elif self._cookie_profiles.get(current):
            target = current
        else:
            target = imported_sites[0]
        self._select_cookie_site(target, save_current=False)
        self.settings_status_label.setText(
            f"已导入 {len(imported_sites)} 个 Cookie 文件"
        )

    def _on_nav_changed(self, row: int):
        if row >= 0:
            self._switch_page(row, animate=True)

    def _switch_page(self, index: int, animate: bool = True):
        if index < 0 or index >= self.detail_stack.count():
            return
        if self.nav.currentRow() != index:
            self.nav.blockSignals(True)
            self.nav.setCurrentRow(index)
            self.nav.blockSignals(False)
        self.detail_stack.setCurrentIndex(index)
        if animate:
            self._animate_page_in()

    def _animate_page_in(self):
        if self._page_animation is not None:
            try:
                self._page_animation.stop()
            except Exception:
                pass
        target = max(1, self.detail_stack.height() or self.height() - 60)
        self.detail_stack.setMaximumHeight(0)
        effect = QGraphicsOpacityEffect(self.detail_stack)
        self.detail_stack.setGraphicsEffect(effect)
        group = QParallelAnimationGroup(self)
        height_anim = QPropertyAnimation(self.detail_stack, b"maximumHeight", group)
        height_anim.setDuration(260)
        height_anim.setStartValue(0)
        height_anim.setEndValue(target)
        height_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        opacity_anim = QPropertyAnimation(effect, b"opacity", group)
        opacity_anim.setDuration(220)
        opacity_anim.setStartValue(0.0)
        opacity_anim.setEndValue(1.0)
        group.addAnimation(height_anim)
        group.addAnimation(opacity_anim)

        def finish():
            self.detail_stack.setMaximumHeight(16777215)
            self._page_animation = None

        group.finished.connect(finish)
        self._page_animation = group
        group.start()

    def _on_theme_changed(self, _index=0):
        theme = self.theme_combo.currentData() or "blue"
        self.apply_theme(theme)

    def apply_theme(self, theme: str | None = None):
        theme = theme or self.theme_combo.currentData() or "blue"
        if theme not in ("blue", "white", "dark"):
            theme = "blue"
        self._current_theme = theme
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(build_stylesheet(theme))


    def collect_settings(self):
        self._save_current_cookie_profile()
        profiles = {}
        for site, values in self._cookie_profiles.items():
            if not isinstance(values, dict):
                continue
            key = normalize_cookie_site(site)
            item = {
                "cookie": str(values.get("cookie", "") or "").strip(),
                "cookie_file": str(values.get("cookie_file", "") or "").strip(),
                "cookies_from_browser": str(
                    values.get("cookies_from_browser", "") or ""
                ).strip(),
            }
            if any(item.values()):
                profiles[key] = item
        active = profiles.get(self._cookie_site, {})
        data = {
            "output": self.output_edit.text().strip(),
            "workers": int(self.workers_spin.value()),
            "parts": int(self.parts_spin.value()),
            "speed_limit": self.speed_edit.text().strip(),
            "timeout": float(self.timeout_spin.value()),
            "retries": int(self.retries_spin.value()),
            "video_format": self.video_format_combo.currentData(),
            "image_format": self.image_format_combo.currentData(),
            "audio_format": self.audio_format_combo.currentData(),
            "audio_only": bool(self.audio_only_check.isChecked()),
            "dry_run": bool(self.dry_run_check.isChecked()),
            "cookie": active.get("cookie", ""),
            "cookie_file": active.get("cookie_file", ""),
            "cookies_from_browser": active.get("cookies_from_browser", ""),
            "cookie_site": self._cookie_site,
            "cookie_profiles": profiles,
            "proxy": self.proxy_edit.text().strip(),
            "ua": self.ua_edit.text().strip(),
            "stealth": self.stealth_combo.currentData() or "auto",
            "fingerprint": self.fingerprint_combo.currentData() or "auto",
            "stealth_js": bool(self.stealth_js_check.isChecked()),
            "browser_visible": bool(self.browser_visible_check.isChecked()),
            "headers": self.headers_edit.toPlainText().strip(),
            "theme": self.theme_combo.currentData() or "blue",
            "debug": bool(self.debug_check.isChecked()),
        }
        return data

    def _apply_settings_to_widgets(self):
        settings = {**DEFAULT_SETTINGS, "cookie_profiles": {}}
        settings.update(self.settings)
        self.output_edit.setText(str(settings["output"]))
        self.workers_spin.setValue(int(settings["workers"]))
        self.parts_spin.setValue(int(settings["parts"]))
        self.speed_edit.setText(str(settings["speed_limit"]))
        self.timeout_spin.setValue(float(settings["timeout"]))
        self.retries_spin.setValue(int(settings["retries"]))
        for combo, key in (
            (self.video_format_combo, "video_format"),
            (self.image_format_combo, "image_format"),
            (self.audio_format_combo, "audio_format"),
            (self.stealth_combo, "stealth"),
            (self.fingerprint_combo, "fingerprint"),
            (self.theme_combo, "theme"),
        ):
            index = combo.findData(str(settings[key]))
            combo.blockSignals(True)
            combo.setCurrentIndex(index if index >= 0 else 0)
            combo.blockSignals(False)
        self.audio_only_check.setChecked(bool(settings["audio_only"]))
        self.dry_run_check.setChecked(bool(settings["dry_run"]))
        profiles = {}
        raw_profiles = settings.get("cookie_profiles")
        if isinstance(raw_profiles, dict):
            for site, values in raw_profiles.items():
                if not isinstance(values, dict):
                    continue
                key = normalize_cookie_site(site)
                item = {
                    "cookie": str(values.get("cookie", "") or "").strip(),
                    "cookie_file": str(values.get("cookie_file", "") or "").strip(),
                    "cookies_from_browser": str(
                        values.get("cookies_from_browser", "") or ""
                    ).strip(),
                }
                if any(item.values()):
                    profiles[key] = item
        legacy = {
            "cookie": str(settings.get("cookie", "") or "").strip(),
            "cookie_file": str(settings.get("cookie_file", "") or "").strip(),
            "cookies_from_browser": str(
                settings.get("cookies_from_browser", "") or ""
            ).strip(),
        }
        if not profiles and any(legacy.values()):
            profiles["general"] = legacy
        active_site = normalize_cookie_site(settings.get("cookie_site"))
        if active_site not in profiles and active_site != "general":
            active_site = "general"
        self._cookie_profiles = profiles
        self._cookie_site = active_site
        previous = self._cookie_loading
        self._cookie_loading = True
        try:
            self.cookie_site_combo.blockSignals(True)
            index = self.cookie_site_combo.findData(active_site)
            self.cookie_site_combo.setCurrentIndex(index if index >= 0 else 0)
            self.cookie_site_combo.blockSignals(False)
            self._load_cookie_profile_into_widgets(active_site)
        finally:
            self._cookie_loading = previous
        self._refresh_cookie_profile_list()
        self.proxy_edit.setText(str(settings["proxy"]))
        self.ua_edit.setText(str(settings["ua"]))
        self.stealth_js_check.setChecked(bool(settings["stealth_js"]))
        self.browser_visible_check.setChecked(bool(settings["browser_visible"]))
        self.headers_edit.setPlainText(str(settings["headers"]))
        self.debug_check.setChecked(bool(settings["debug"]))
        self._update_cookie_status()

    def _load_state(self):
        payload = {}
        try:
            data = json.loads(Path(STATE_FILE).read_text(encoding="utf-8"))
        except Exception:
            data = None
        if isinstance(data, dict):
            if isinstance(data.get("settings"), dict):
                payload = data["settings"]
            elif "theme" in data or "workers" in data:
                payload = data
            else:
                net = data.get("net") if isinstance(data.get("net"), dict) else {}
                fields = data.get("fields") if isinstance(data.get("fields"), dict) else {}
                auto = fields.get("auto") if isinstance(fields.get("auto"), dict) else {}
                for key in (
                    "proxy",
                    "timeout",
                    "retries",
                    "cookie",
                    "speed_limit",
                    "ua",
                    "stealth",
                    "fingerprint",
                ):
                    if net.get(key) not in (None, ""):
                        payload[key] = net[key]
                for key in (
                    "output",
                    "workers",
                    "parts",
                    "video_format",
                    "image_format",
                ):
                    if auto.get(key) not in (None, ""):
                        payload[key] = auto[key]
        merged = {**DEFAULT_SETTINGS, "cookie_profiles": {}}
        for key, value in payload.items():
            if key in merged and value is not None:
                if key == "cookie_profiles" and isinstance(value, dict):
                    merged[key] = {
                        site: dict(profile)
                        for site, profile in value.items()
                        if isinstance(profile, dict)
                    }
                else:
                    merged[key] = value
        self.settings = merged
        self._apply_settings_to_widgets()

    def _persist_state(self):
        try:
            path = Path(STATE_FILE)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps({"settings": self.settings}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def _save_settings(self):
        self.settings = self.collect_settings()
        self.apply_theme(self.settings["theme"])
        self._persist_state()
        self.settings_status_label.setText("设置已保存")
        self._update_cookie_status()

    def _reset_settings(self):
        self.settings = {**DEFAULT_SETTINGS, "cookie_profiles": {}}
        self._apply_settings_to_widgets()
        self.apply_theme(self.settings["theme"])
        self.settings_status_label.setText("已恢复默认设置")

    def _cookie_counts(self):
        count = _cookie_text_count(self.cookie_edit.toPlainText())
        file_count = _cookie_file_count(self.cookie_file_edit.text().strip())
        return count, file_count

    def _update_cookie_status(self):
        count, file_count = self._cookie_counts()
        browser = self.cookie_browser_combo.currentData() or ""
        parts = []
        if count:
            parts.append(f"Cookie 字符串 {count} 条")
        if file_count:
            parts.append(f"Cookie 文件 {file_count} 条")
        if browser:
            parts.append(f"浏览器来源 {self.cookie_browser_combo.currentText()}")
        label = cookie_site_label(self._cookie_site)
        configured = []
        for site, profile in self._cookie_profiles.items():
            if isinstance(profile, dict) and any(
                str(profile.get(field, "") or "").strip()
                for field in ("cookie", "cookie_file", "cookies_from_browser")
            ):
                configured.append(cookie_site_label(site))
        text = "；".join(parts) if parts else "未设置 Cookie"
        if parts and (self._cookie_site != "general" or len(configured) > 1):
            text = f"{label}：{text}"
        if len(configured) > 1:
            text += f"（已配置 {len(configured)} 个网站）"
        self.cookie_status_label.setText(text)

    def _validate_cookie(self):
        count, file_count = self._cookie_counts()
        browser = self.cookie_browser_combo.currentData() or ""
        if count or file_count or browser:
            self._update_cookie_status()
            self.settings_status_label.setText("Cookie 校验完成")
        else:
            self.cookie_status_label.setText("未设置 Cookie 或 Cookie 内容为空")
            self.settings_status_label.setText("Cookie 校验：未发现有效条目")

    def _clear_cookie(self):
        self._cookie_profiles.pop(self._cookie_site, None)
        self._cookie_loading = True
        try:
            self.cookie_edit.clear()
            self.cookie_file_edit.clear()
            self.cookie_browser_combo.setCurrentIndex(0)
        finally:
            self._cookie_loading = False
        self._refresh_cookie_profile_list()
        self._update_cookie_status()
        self.settings_status_label.setText("Cookie 已清除")

    def _append_cookie_cli_args(self, args, settings):
        profiles = settings.get("cookie_profiles") or {}
        if not isinstance(profiles, dict):
            profiles = {}
        for _label, site in cookie_site_options():
            profile = profiles.get(site)
            if not isinstance(profile, dict):
                continue
            cookie = str(profile.get("cookie", "") or "").strip()
            cookie_file = str(profile.get("cookie_file", "") or "").strip()
            browser = str(profile.get("cookies_from_browser", "") or "").strip()
            if site == "general":
                if cookie:
                    args.extend(["--cookie", cookie])
                if cookie_file:
                    args.extend(["--cookies-file", cookie_file])
                if browser:
                    args.extend(["--cookies-from-browser", browser])
                continue
            if cookie:
                args.extend(["--cookie-profile", f"{site}={cookie}"])
            if cookie_file:
                args.extend(["--cookie-profile-file", f"{site}={cookie_file}"])
            if browser:
                args.extend(["--cookie-profile-browser", f"{site}={browser}"])

    def build_cli_args(
        self,
        entries=None,
        douyin_ids=None,
        bilibili_picks=None,
        collection=False,
        force_dry_run=False,
    ):
        settings = self.collect_settings()
        entries = list(entries if entries is not None else parse_entries(self.url_input.toPlainText()))
        args = []
        if settings["debug"]:
            args.append("--debug")
        args.append("auto")
        args.extend(entries)
        if not force_dry_run:
            args.append("--progress")
        ids, seen_ids = [], set()
        for raw in douyin_ids or []:
            token = str(raw).strip()
            if token and token not in seen_ids:
                seen_ids.add(token)
                ids.append(token)
        if ids:
            args.extend(["--douyin-ids", ",".join(ids)])
        if collection:
            args.append("--collection")
        picks, seen_picks = [], set()
        for raw in bilibili_picks or []:
            token = str(raw).strip()
            if token and token not in seen_picks:
                seen_picks.add(token)
                picks.append(token)
        if picks:
            args.extend(["--bilibili-picks", ",".join(picks)])
        if settings["output"]:
            args.extend(["-o", settings["output"]])
        args.extend(["-n", str(settings["workers"]), "--parts", str(settings["parts"])])
        if settings["speed_limit"]:
            args.extend(["--speed-limit", settings["speed_limit"]])
        if settings["timeout"] != DEFAULT_SETTINGS["timeout"]:
            args.extend(["--timeout", str(settings["timeout"])])
        if settings["retries"] != DEFAULT_SETTINGS["retries"]:
            args.extend(["--retries", str(settings["retries"])])
        self._append_cookie_cli_args(args, settings)
        if settings["proxy"]:
            args.extend(["--proxy", settings["proxy"]])
        if settings["ua"]:
            args.extend(["--ua", settings["ua"]])
        if settings["stealth"] != "auto":
            args.extend(["--stealth", settings["stealth"]])
        if settings["fingerprint"] != "auto":
            args.extend(["--fingerprint", settings["fingerprint"]])
        if settings["stealth_js"]:
            args.append("--stealth-js")
        if settings["browser_visible"]:
            args.append("--browser-visible")
        if settings["dry_run"] or force_dry_run:
            args.append("--dry-run")
        if settings["audio_only"]:
            args.extend(
                ["--audio-only", "--audio-format", settings["audio_format"]]
            )
        if settings["image_format"]:
            args.extend(["--image-format", settings["image_format"]])
        if settings["video_format"]:
            args.extend(["--video-format", settings["video_format"]])
        for line in settings["headers"].splitlines():
            header = line.strip()
            if header:
                args.extend(["-H", header])
        return args

    def build_command(
        self,
        entries=None,
        douyin_ids=None,
        bilibili_picks=None,
        collection=False,
        force_dry_run=False,
    ):
        return worker_command(
            DEFAULT_TOOL,
            self.build_cli_args(
                entries,
                douyin_ids=douyin_ids,
                bilibili_picks=bilibili_picks,
                collection=collection,
                force_dry_run=force_dry_run,
            ),
        )

    def build_search_cli_args(
        self,
        keyword,
        source="all",
        kind="all",
        page=1,
        limit=20,
    ):
        settings = self.collect_settings()
        args = []
        if settings["debug"]:
            args.append("--debug")
        args.extend(
            [
                "search",
                str(keyword),
                "--source",
                str(source or "all"),
                "--kind",
                str(kind or "all"),
                "--page",
                str(max(1, int(page or 1))),
                "--limit",
                str(max(1, int(limit or 20))),
                "--json",
            ]
        )
        if settings["timeout"] != DEFAULT_SETTINGS["timeout"]:
            args.extend(["--timeout", str(settings["timeout"])])
        if settings["retries"] != DEFAULT_SETTINGS["retries"]:
            args.extend(["--retries", str(settings["retries"])])
        self._append_cookie_cli_args(args, settings)
        if settings["proxy"]:
            args.extend(["--proxy", settings["proxy"]])
        if settings["ua"]:
            args.extend(["--ua", settings["ua"]])
        if settings["stealth"] != "auto":
            args.extend(["--stealth", settings["stealth"]])
        if settings["fingerprint"] != "auto":
            args.extend(["--fingerprint", settings["fingerprint"]])
        if settings["stealth_js"]:
            args.append("--stealth-js")
        if settings["browser_visible"]:
            args.append("--browser-visible")
        for line in settings["headers"].splitlines():
            header = line.strip()
            if header:
                args.extend(["-H", header])
        return args

    def _search_running(self):
        return self.search_worker is not None

    def _stop_search(self):
        worker = self.search_worker
        if worker is None:
            return
        self.search_stop_btn.setEnabled(False)
        self.search_status_label.setText("正在停止搜索…")
        try:
            worker.stop()
        except Exception:
            pass

    def _start_search(self):
        keyword = self.search_input.text().strip()
        if not keyword:
            self.search_status_label.setText("请输入搜索关键词")
            self.search_input.setFocus()
            return
        if self._search_running():
            return
        self.settings = self.collect_settings()
        source = self.search_source_combo.currentData() or "all"
        kind = self.search_kind_combo.currentData() or "all"
        cli_args = self.build_search_cli_args(keyword, source, kind)
        self._search_output_chunks = []
        self.search_btn.setEnabled(False)
        self.search_btn.setText("搜索中…")
        self.search_stop_btn.setEnabled(True)
        self.search_status_label.setText(
            f"正在搜索「{keyword}」（{_search_source_name(source)} / {_search_kind_name(kind)}）…"
        )
        worker = CrawlWorker(worker_command(DEFAULT_TOOL, cli_args), cwd=HERE)
        worker.outputText.connect(self._on_search_output)
        worker.taskFinished.connect(self._on_search_finished)
        self.search_worker = worker
        self._update_search_count()
        worker.start()

    def _on_search_output(self, text: str):
        worker = self.search_worker
        if worker is None:
            return
        sender = self.sender()
        if sender is not None and sender is not worker:
            return
        if text:
            self._search_output_chunks.append(str(text))

    def _on_search_finished(self, code: int, stopped: bool):
        worker = self.search_worker
        if worker is None:
            return
        sender = self.sender()
        if sender is not None and sender is not worker:
            return
        self.search_worker = None
        chunks = "".join(self._search_output_chunks)
        self._search_output_chunks = []
        self.search_btn.setEnabled(True)
        self.search_btn.setText("搜索")
        self.search_stop_btn.setEnabled(False)
        worker.deleteLater()
        self._update_search_count()
        if stopped:
            self.search_status_label.setText("搜索已停止")
            return
        results, summary = parse_search_output(chunks)
        errors = summary.get("errors") or []
        error_text = "；".join(
            f"{error.get('label') or SEARCH_SOURCE_LABELS.get(error.get('source'), error.get('source') or '')}: {error.get('message') or ''}"
            for error in errors
            if isinstance(error, dict)
        )
        if code != 0 and not results:
            self._populate_search_results([])
            if error_text:
                self.search_status_label.setText(f"搜索失败：{error_text}")
            else:
                self.search_status_label.setText(f"搜索失败（退出码 {code}）")
            return
        self._populate_search_results(results)
        if not results:
            if error_text:
                self.search_status_label.setText(f"搜索失败：{error_text}")
            else:
                self.search_status_label.setText("未找到相关结果")
        elif errors:
            self.search_status_label.setText(
                f"找到 {len(results)} 条结果；部分来源失败：{error_text}"
            )
        else:
            self.search_status_label.setText(f"找到 {len(results)} 条结果")

    def _populate_search_results(self, results):
        self._search_results = [dict(item) for item in (results or []) if isinstance(item, dict)]
        self.search_result_list.blockSignals(True)
        self.search_result_list.clear()
        for position, item in enumerate(self._search_results, 1):
            source = item.get("source") or ""
            kind = item.get("kind") or ""
            source_label = SEARCH_SOURCE_LABELS.get(source, source)
            kind_label = SEARCH_KIND_LABELS.get(kind, kind)
            title = str(item.get("title") or item.get("url") or "未命名")
            author = str(item.get("author") or "").strip()
            duration = str(item.get("duration") or "").strip()
            line = f"{position:03d}. [{source_label}/{kind_label}] {title}"
            if author:
                line += f" — {author}"
            if duration:
                line += f" ({duration})"
            row = QListWidgetItem(line)
            row.setFlags(row.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            row.setCheckState(Qt.CheckState.Checked)
            row.setData(Qt.ItemDataRole.UserRole, dict(item))
            row.setToolTip(str(item.get("url") or item.get("cover") or ""))
            self.search_result_list.addItem(row)
        self.search_result_list.blockSignals(False)
        self._update_search_count()
        if self.search_result_list.count():
            self.search_result_list.blockSignals(True)
            self.search_result_list.setCurrentRow(0)
            self.search_result_list.blockSignals(False)
            current = self.search_result_list.currentItem()
            data = current.data(Qt.ItemDataRole.UserRole) if current is not None else None
            self._show_search_preview(data)
        else:
            self._clear_search_preview()

    def _search_preview_candidates(self, data):
        if not isinstance(data, dict):
            return []
        urls = []
        for candidate in data.get("image_urls") or []:
            text = str(candidate or "").strip()
            if text and text not in urls:
                urls.append(text)
        cover = str(data.get("cover") or "").strip()
        if cover and cover not in urls:
            if str(data.get("kind") or "").lower() == "image":
                urls.append(cover)
            else:
                urls.insert(0, cover)
        return urls

    def _search_preview_url(self, data):
        candidates = self._search_preview_candidates(data)
        return candidates[0] if candidates else ""

    def _on_search_current_changed(self, current, previous=None):
        data = current.data(Qt.ItemDataRole.UserRole) if current is not None else None
        self._show_search_preview(data)

    def _update_preview_pager(self):
        total = len(self._preview_candidates)
        multiple = total > 1
        index = self._preview_index
        self.search_preview_prev_btn.setEnabled(multiple and index > 0)
        self.search_preview_next_btn.setEnabled(multiple and index < total - 1)
        self.search_preview_pager_label.setText(
            f"{index + 1} / {total}" if multiple else ""
        )

    def _clear_search_preview(self):
        self._preview_request_url = ""
        self._preview_candidates = []
        self._preview_index = 0
        self._preview_source = ""
        self._preview_failed_urls = set()
        self.search_preview_label.clear_preview()
        self.search_preview_label.setText("选择左侧结果预览封面或图片")
        self.search_preview_title.setText("")
        self.search_preview_meta.setText("")
        self._update_preview_pager()

    def _show_search_preview(self, data):
        if not isinstance(data, dict):
            self._clear_search_preview()
            return
        source = data.get("source") or ""
        kind = data.get("kind") or ""
        title = str(data.get("title") or "未命名")
        author = str(data.get("author") or "").strip()
        duration = str(data.get("duration") or "").strip()
        description = str(data.get("description") or "").strip()
        self.search_preview_title.setText(title)
        meta_parts = [
            f"{SEARCH_SOURCE_LABELS.get(source, source)} · {SEARCH_KIND_LABELS.get(kind, kind)}"
        ]
        if author:
            meta_parts.append(f"作者：{author}")
        if duration:
            meta_parts.append(f"时长：{duration}")
        if description:
            meta_parts.append(description)
        self.search_preview_meta.setText("\n".join(meta_parts))
        self._preview_candidates = self._search_preview_candidates(data)
        self._preview_index = 0
        self._preview_source = source
        self._preview_failed_urls = set()
        if not self._preview_candidates:
            self._preview_request_url = ""
            self.search_preview_label.clear_preview()
            self.search_preview_label.setText("该结果没有可预览的封面或图片")
            self._update_preview_pager()
            return
        self._show_preview_candidate(0)

    def _show_preview_candidate(self, index):
        total = len(self._preview_candidates)
        if index < 0 or index >= total:
            return
        self._preview_index = index
        url = self._preview_candidates[index]
        self._preview_request_url = url
        self._update_preview_pager()
        cached = self._preview_cache.get(url)
        if cached is not None:
            self._render_preview_image(url, cached)
            return
        self.search_preview_label.clear_preview()
        self.search_preview_label.setText("正在加载预览…")
        self._load_preview_image(url, self._preview_source)

    def _show_prev_preview_image(self):
        self._show_preview_candidate(self._preview_index - 1)

    def _show_next_preview_image(self):
        self._show_preview_candidate(self._preview_index + 1)

    def _fallback_preview_candidate(self):
        for index in range(self._preview_index + 1, len(self._preview_candidates)):
            if self._preview_candidates[index] not in self._preview_failed_urls:
                self._show_preview_candidate(index)
                return True
        return False

    def _load_preview_image(self, url, source=""):
        for pending in self._preview_workers:
            try:
                if pending.url == url and pending.isRunning():
                    return
            except Exception:
                continue
        settings = self.collect_settings()
        headers = {
            "User-Agent": settings.get("ua") or DEFAULT_PREVIEW_UA,
            "Referer": SEARCH_REFERERS.get(source, "https://www.bilibili.com/"),
            "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        }
        try:
            timeout = min(max(float(settings.get("timeout") or 15), 3.0), 15.0)
        except (TypeError, ValueError):
            timeout = 15.0
        loader = ImageLoader(
            url,
            headers=headers,
            proxy=settings.get("proxy") or "",
            timeout=timeout,
        )
        loader.imageLoaded.connect(self._on_preview_image_ready)
        loader.imageFailed.connect(self._on_preview_image_failed)
        loader.finished.connect(lambda worker=loader: self._preview_worker_done(worker))
        self._preview_workers.append(loader)
        loader.start()

    def _preview_worker_done(self, worker):
        if worker in self._preview_workers:
            self._preview_workers.remove(worker)
        try:
            worker.deleteLater()
        except Exception:
            pass

    def _on_preview_image_ready(self, url, data):
        if url and data:
            if len(self._preview_cache) >= 80:
                self._preview_cache.pop(next(iter(self._preview_cache)), None)
            self._preview_cache[url] = bytes(data)
        if url != self._preview_request_url:
            return
        self._render_preview_image(url, data)

    def _on_preview_image_failed(self, url, message):
        if url != self._preview_request_url:
            return
        self._preview_failed_urls.add(url)
        if self._fallback_preview_candidate():
            return
        self.search_preview_label.clear_preview()
        self.search_preview_label.setText(f"预览加载失败：{message}")

    def _render_preview_image(self, url, data):
        pixmap = _decode_preview_pixmap(data)
        if pixmap.isNull():
            self._preview_failed_urls.add(url)
            if url == self._preview_request_url and self._fallback_preview_candidate():
                return
            self.search_preview_label.clear_preview()
            self.search_preview_label.setText("无法解码该图片")
            return
        self.search_preview_label.setText("")
        self.search_preview_label.set_preview_pixmap(pixmap)

    def _selected_search_results(self):
        selected = []
        for index in range(self.search_result_list.count()):
            item = self.search_result_list.item(index)
            if item.checkState() != Qt.CheckState.Checked:
                continue
            data = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(data, dict):
                selected.append(data)
        return selected

    def _update_search_count(self, *_args):
        total = self.search_result_list.count()
        selected = len(self._selected_search_results())
        self.search_count_label.setText(
            f"已选 {selected} / {total}" if total else ""
        )
        self.search_select_all_btn.setEnabled(total > 0)
        self.search_select_none_btn.setEnabled(total > 0)
        self.search_preview_btn.setEnabled(selected > 0)
        self.search_preview_open_btn.setEnabled(selected > 0)
        self.search_download_btn.setEnabled(selected > 0)
        busy = self.search_worker is not None
        self.search_clear_btn.setEnabled(total > 0 and not busy)

    def select_all_search(self):
        self.search_result_list.blockSignals(True)
        for index in range(self.search_result_list.count()):
            self.search_result_list.item(index).setCheckState(Qt.CheckState.Checked)
        self.search_result_list.blockSignals(False)
        self._update_search_count()

    def select_no_search(self):
        self.search_result_list.blockSignals(True)
        for index in range(self.search_result_list.count()):
            self.search_result_list.item(index).setCheckState(Qt.CheckState.Unchecked)
        self.search_result_list.blockSignals(False)
        self._update_search_count()

    def _search_item_data(self, item):
        data = item.data(Qt.ItemDataRole.UserRole) if isinstance(item, QListWidgetItem) else item
        return data if isinstance(data, dict) else None

    def _search_result_link(self, data):
        if not isinstance(data, dict):
            return ""
        url = str(data.get("url") or data.get("cover") or "").strip()
        if not url:
            images = data.get("image_urls") or []
            if images:
                url = str(images[0] or "").strip()
        return url

    def _preview_search_item(self, item):
        data = self._search_item_data(item)
        if data is None:
            return ""
        url = self._search_result_link(data)
        if not url:
            self.search_status_label.setText("该结果没有可预览的链接")
            return ""
        try:
            webbrowser.open(url)
        except Exception as exc:
            self.search_status_label.setText(f"无法打开预览: {exc}")
            return ""
        title = str(data.get("title") or url)
        self.search_status_label.setText(f"正在浏览器中预览：{title}")
        return url

    def _copy_search_item_link(self, item):
        data = self._search_item_data(item)
        url = self._search_result_link(data)
        if not url:
            self.search_status_label.setText("该结果没有可复制的链接")
            return ""
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(url)
        self.search_status_label.setText(f"已复制链接：{url}")
        return url

    def _search_download_entries(self, item):
        data = self._search_item_data(item)
        if data is None:
            return []
        if (
            data.get("source") == "bilibili"
            and data.get("kind") == "image"
            and data.get("image_urls")
        ):
            return [
                str(url).strip()
                for url in data.get("image_urls") or []
                if str(url or "").strip()
            ]
        url = str(data.get("audio_url") or "").strip() or str(
            data.get("url") or ""
        ).strip()
        return [url] if url else []

    def _collect_search_download_entries(self, items):
        entries = []
        seen = set()
        for item in items:
            for url in self._search_download_entries(item):
                if url and url not in seen:
                    seen.add(url)
                    entries.append(url)
        return entries

    def _begin_search_download(self, entries, status, count):
        self.settings = self.collect_settings()
        cli_args = self.build_cli_args(entries, force_dry_run=False)
        self._launch_worker(cli_args, mode="download", status=status)
        self.search_status_label.setText(
            f"已开始下载 {count} 项结果，可在「爬取」页查看进度与日志"
        )

    def _download_search_item(self, item):
        entries = self._search_download_entries(item)
        if not entries:
            self.search_status_label.setText("该结果没有可下载的链接")
            return
        self._begin_search_download(entries, "正在下载该搜索结果…", 1)

    def _create_search_context_menu(self, item):
        menu = QMenu(self)
        open_action = menu.addAction("打开")
        open_action.triggered.connect(
            lambda checked=False, target=item: self._preview_search_item(target)
        )
        copy_action = menu.addAction("复制链接")
        copy_action.triggered.connect(
            lambda checked=False, target=item: self._copy_search_item_link(target)
        )
        download_action = menu.addAction("单条下载")
        download_action.triggered.connect(
            lambda checked=False, target=item: self._download_search_item(target)
        )
        return menu

    def _show_search_context_menu(self, pos):
        item = self.search_result_list.itemAt(pos)
        if item is None:
            return
        self.search_result_list.setCurrentItem(item)
        menu = self._create_search_context_menu(item)
        menu.exec(self.search_result_list.viewport().mapToGlobal(pos))

    def preview_selected_search(self):
        selected = self._selected_search_results()
        if not selected:
            self.search_status_label.setText("请先勾选要预览的结果")
            return ""
        current = self.search_result_list.currentItem()
        target = selected[0]
        if current is not None and current.checkState() == Qt.CheckState.Checked:
            data = current.data(Qt.ItemDataRole.UserRole)
            if isinstance(data, dict):
                target = data
        return self._preview_search_item(target)

    def _clear_search_results(self):
        if self.search_worker is not None:
            return
        self._search_results = []
        self.search_result_list.blockSignals(True)
        self.search_result_list.clear()
        self.search_result_list.blockSignals(False)
        self._update_search_count()
        self._clear_search_preview()
        self.search_status_label.setText("已清空搜索结果")

    def _start_search_download(self):
        selected = self._selected_search_results()
        if not selected:
            self.search_status_label.setText("请先勾选要下载的结果")
            return
        entries = self._collect_search_download_entries(selected)
        if not entries:
            self.search_status_label.setText("所选结果没有可下载的链接")
            return
        self._begin_search_download(
            entries,
            f"正在下载所选搜索结果（{len(selected)} 项）…",
            len(selected),
        )

    def _list_running(self):
        return any(task["mode"] == "list" for task in self._tasks.values())

    def _worker_running(self):
        if self._tasks:
            return True
        return self.worker is not None and self.worker.isRunning()

    def _active_download_tasks(self):
        return [
            task
            for task in self._tasks.values()
            if task["mode"] == "download"
        ]

    def _sync_worker_refs(self):
        if not self._tasks:
            self.worker = None
            self._active_mode = None
            self._worker_output_chunks = []
            return
        latest = self._tasks[max(self._tasks)]
        self.worker = latest["worker"]
        self._active_mode = latest["mode"]
        self._worker_output_chunks = latest["chunks"]

    def _task_from_signal(self):
        sender = self.sender()
        if sender is not None:
            for task in self._tasks.values():
                if task["worker"] is sender:
                    return task
            return None
        if self._tasks:
            return self._tasks[max(self._tasks)]
        return None

    def _clear_picker(self):
        self._picker_homepage = ""
        self._picker_kind = ""
        self.video_list.blockSignals(True)
        self.video_list.clear()
        self.video_list.blockSignals(False)
        self.picker_count_label.setText("")
        self.picker_card.setVisible(False)

    def _on_url_text_changed(self):
        if self.picker_card.isVisible() or self.video_list.count():
            self._clear_picker()

    def _populate_picker(self, homepage, videos, kind="douyin"):
        self._picker_homepage = homepage
        self._picker_kind = kind
        self.video_list.blockSignals(True)
        self.video_list.clear()
        for position, video in enumerate(videos, 1):
            title = str(video.get("title") or video.get("aweme_id") or video.get("bvid") or "")
            index = int(video.get("index") or position)
            item = QListWidgetItem(f"{index:03d}. {title}")
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            item.setData(Qt.ItemDataRole.UserRole, dict(video))
            item.setToolTip(str(video.get("aweme_id") or video.get("url") or video.get("bvid") or ""))
            self.video_list.addItem(item)
        self.video_list.blockSignals(False)
        self.picker_card.setVisible(True)
        self._update_picker_count()

    def _selected_picker_videos(self):
        selected = []
        for index in range(self.video_list.count()):
            item = self.video_list.item(index)
            if item.checkState() != Qt.CheckState.Checked:
                continue
            data = item.data(Qt.ItemDataRole.UserRole)
            if isinstance(data, dict):
                selected.append(data)
        return selected

    def _selected_douyin_videos(self):
        return [
            video
            for video in self._selected_picker_videos()
            if video.get("aweme_id")
        ]

    def _update_picker_count(self, *_args):
        total = self.video_list.count()
        selected = len(self._selected_picker_videos())
        if total:
            self.picker_count_label.setText(f"已选 {selected} / {total}")
        else:
            self.picker_count_label.setText("")
        busy = self._list_running()
        self.select_all_btn.setEnabled(total > 0 and not busy)
        self.select_none_btn.setEnabled(total > 0 and not busy)
        self.download_selected_btn.setEnabled(total > 0 and selected > 0 and not busy)

    def select_all_videos(self):
        if self._list_running():
            return
        self.video_list.blockSignals(True)
        for index in range(self.video_list.count()):
            self.video_list.item(index).setCheckState(Qt.CheckState.Checked)
        self.video_list.blockSignals(False)
        self._update_picker_count()

    def select_no_videos(self):
        if self._list_running():
            return
        self.video_list.blockSignals(True)
        for index in range(self.video_list.count()):
            self.video_list.item(index).setCheckState(Qt.CheckState.Unchecked)
        self.video_list.blockSignals(False)
        self._update_picker_count()

    def _launch_worker(self, cli_args, mode, status):
        argv = worker_command(DEFAULT_TOOL, cli_args)
        entries = parse_entries(self.url_input.toPlainText())
        homepage = entries[0] if entries else ""
        task_id = self._next_task_id
        self._next_task_id += 1
        worker = CrawlWorker(argv, cwd=HERE)
        task = {
            "id": task_id,
            "worker": worker,
            "mode": mode,
            "chunks": [],
            "progress": 0,
            "status": status,
            "list_kind": self._list_kind,
            "homepage": homepage,
        }
        self._tasks[task_id] = task
        self._focused_task_id = task_id
        self._sync_worker_refs()
        self.progress_bar.setValue(0)
        self.submit_btn.setEnabled(True)
        self.stop_btn.setEnabled(True)
        self._update_picker_count()
        self.status_label.setText(status)
        self.append_log("=" * 60)
        self.append_log("$ " + format_cmd_for_log(cli_args))
        worker.outputText.connect(self._on_worker_output)
        worker.taskFinished.connect(self._on_worker_finished)
        worker.start()

    def _start_crawl(self):
        entries = parse_entries(self.url_input.toPlainText())
        if not entries:
            self.status_label.setText("请输入网址或分享口令")
            return
        self.settings = self.collect_settings()
        entry = entries[0] if len(entries) == 1 else ""
        bilibili_home = bilibili_picker_url(entry) if entry else None
        if bilibili_home:
            self._clear_picker()
            self._list_kind = "bilibili"
            cli_args = self.build_cli_args(
                entries,
                collection=True,
                force_dry_run=True,
            )
            self._launch_worker(
                cli_args,
                mode="list",
                status="正在获取 B 站合集视频列表…",
            )
            return
        homepage = (
            entry
            if entry and douyin_homepage_sec_uid(entry)
            else ""
        )
        if homepage:
            self._clear_picker()
            self._list_kind = "douyin"
            cli_args = self.build_cli_args(entries, force_dry_run=True)
            self._launch_worker(
                cli_args,
                mode="list",
                status="正在获取抖音主页视频列表…",
            )
            return
        cli_args = self.build_cli_args(entries)
        self._launch_worker(cli_args, mode="download", status="正在分析与下载…")

    def _start_selected_download(self):
        selected = self._selected_picker_videos()
        if not selected:
            self.status_label.setText("请先选择要下载的视频")
            return
        entries = parse_entries(self.url_input.toPlainText())
        homepage = self._picker_homepage
        if homepage and homepage not in entries:
            entries = [homepage]
        if not entries:
            self.status_label.setText("请先输入合集或主页链接")
            return
        entries = [entries[0]]
        self.settings = self.collect_settings()
        if self._picker_kind == "bilibili":
            picks = [video.get("url") or video.get("bvid") for video in selected]
            cli_args = self.build_cli_args(
                entries,
                bilibili_picks=[pick for pick in picks if pick],
                collection=True,
                force_dry_run=False,
            )
        else:
            cli_args = self.build_cli_args(
                entries,
                douyin_ids=[video["aweme_id"] for video in selected],
                force_dry_run=False,
            )
        self._launch_worker(
            cli_args,
            mode="download",
            status=f"正在下载所选视频（{len(selected)} 个）…",
        )

    def _stop_crawl(self):
        targets = []
        seen = set()
        download_targets = []
        for task in list(self._tasks.values()):
            worker = task.get("worker")
            if worker is not None and worker not in seen:
                seen.add(worker)
                targets.append(worker)
                download_targets.append(worker)
        legacy_worker = self.worker
        if (
            legacy_worker is not None
            and legacy_worker not in seen
            and legacy_worker.isRunning()
        ):
            seen.add(legacy_worker)
            targets.append(legacy_worker)
            download_targets.append(legacy_worker)
        search_worker = self.search_worker
        search_target = None
        if search_worker is not None and search_worker not in seen:
            seen.add(search_worker)
            targets.append(search_worker)
            search_target = search_worker
        if not targets:
            return
        if download_targets:
            self.stop_btn.setEnabled(False)
            self.status_label.setText("正在停止…")
            if len(download_targets) > 1:
                self.append_log(
                    f"[停止] 正在结束 {len(download_targets)} 个下载与分析任务"
                )
            else:
                self.append_log("[停止] 正在结束下载与分析任务")
        if search_target is not None:
            self.search_stop_btn.setEnabled(False)
            self.search_status_label.setText("正在停止搜索…")
            self.append_log("[停止] 正在结束搜索任务")
        for worker in targets:
            try:
                worker.stop()
            except Exception:
                pass

    def _on_worker_output(self, text: str):
        if not text:
            return
        task = self._task_from_signal()
        display = filter_worker_log(text)
        if task is not None:
            task["chunks"].append(text)
            if task["mode"] == "list":
                if display:
                    self.append_log(display, newline=False)
                return
            values = []
            fallback = extract_progress(text)
            if fallback is not None:
                values.append(fallback)
            for match in re.finditer(r"\[进度\]\s*(\d{1,3})\s*%", text):
                values.append(int(match.group(1)))
            if values:
                value = max(0, min(100, max(values)))
                if value > task["progress"]:
                    task["progress"] = value
                if (
                    self._focused_task_id == task["id"]
                    and task["progress"] > self.progress_bar.value()
                ):
                    self.progress_bar.setValue(task["progress"])
            for match in re.finditer(r"\[下载\s+(\d{3})/(\d{3})\]\s*(.+)", text):
                total = int(match.group(2))
                index = int(match.group(1))
                title = match.group(3).strip()
                if title:
                    status = f"正在下载 {index}/{total}：{title}"
                    task["status"] = status
                    if self._focused_task_id == task["id"]:
                        self.status_label.setText(status)
            count_match = re.search(r"\[抖音\]\s*共\s*(\d+)\s*个作品", text)
            if count_match:
                status = f"共 {count_match.group(1)} 个作品，正在下载…"
                task["status"] = status
                if self._focused_task_id == task["id"]:
                    self.status_label.setText(status)
            if display:
                self.append_log(display, newline=False)
            return
        self._worker_output_chunks.append(text)
        if self._active_mode == "list":
            if display:
                self.append_log(display, newline=False)
            return
        values = []
        fallback = extract_progress(text)
        if fallback is not None:
            values.append(fallback)
        for match in re.finditer(r"\[进度\]\s*(\d{1,3})\s*%", text):
            values.append(int(match.group(1)))
        if values:
            value = max(0, min(100, max(values)))
            if value > self.progress_bar.value():
                self.progress_bar.setValue(value)
        for match in re.finditer(r"\[下载\s+(\d{3})/(\d{3})\]\s*(.+)", text):
            total = int(match.group(2))
            index = int(match.group(1))
            title = match.group(3).strip()
            if title:
                self.status_label.setText(
                    f"正在下载 {index}/{total}：{title}"
                )
        count_match = re.search(r"\[抖音\]\s*共\s*(\d+)\s*个作品", text)
        if count_match:
            self.status_label.setText(
                f"共 {count_match.group(1)} 个作品，正在下载…"
            )
        if display:
            self.append_log(display, newline=False)

    def _finish_task(self, task, code: int, stopped: bool):
        task_id = task["id"]
        self._tasks.pop(task_id, None)
        mode = task["mode"]
        chunks = "".join(task["chunks"])
        worker = task["worker"]
        failed = (code != 0) or (
            not stopped and output_indicates_failure(chunks)
        )
        was_focused = self._focused_task_id == task_id
        remaining_downloads = self._active_download_tasks()
        status_override = None
        if mode == "list":
            if stopped:
                status_override = "已停止"
                self.append_log("[任务结束] 已停止")
            elif not failed:
                list_kind = task.get("list_kind") or self._list_kind
                if list_kind == "bilibili":
                    videos = parse_bilibili_list_output(chunks)
                else:
                    videos = parse_douyin_list_output(chunks)
                homepage = task.get("homepage") or self._picker_homepage
                if not homepage:
                    entries = parse_entries(self.url_input.toPlainText())
                    homepage = entries[0] if entries else ""
                if videos:
                    self._populate_picker(homepage, videos, kind=list_kind)
                    status_override = (
                        f"找到 {len(videos)} 个可下载视频，请勾选后下载"
                    )
                    self.append_log(
                        f"[任务结束] 共找到 {len(videos)} 个可下载视频"
                    )
                else:
                    self._clear_picker()
                    status_override = "未获取到可下载的视频"
                    self.append_log("[任务结束] 未解析到可下载的视频")
            else:
                label = f"退出码 {code}" if code != 0 else "详见日志"
                status_override = f"获取列表失败（{label}）"
                self.append_log(f"[任务结束] 失败（{label}）")
        else:
            if stopped:
                status_override = "已停止"
                self.append_log("[任务结束] 已停止")
            elif not failed:
                self.append_log("[任务结束] 成功")
                if was_focused and not remaining_downloads:
                    self.progress_bar.setValue(100)
                    status_override = "完成"
            else:
                label = f"退出码 {code}" if code != 0 else "详见日志"
                status_override = f"失败（{label}）"
                self.append_log(f"[任务结束] 失败（{label}）")
        if was_focused:
            if self._tasks:
                next_id = max(self._tasks)
                self._focused_task_id = next_id
                next_task = self._tasks[next_id]
                if next_task["mode"] == "download":
                    self.progress_bar.setValue(next_task["progress"])
                    self.status_label.setText(next_task["status"])
                else:
                    self.progress_bar.setValue(0)
                    self.status_label.setText(next_task["status"])
            else:
                self._focused_task_id = None
                if status_override is not None:
                    self.status_label.setText(status_override)
                if mode != "list" and not stopped and not failed:
                    self.progress_bar.setValue(100)
        elif (
            mode == "list"
            and status_override is not None
            and not remaining_downloads
        ):
            self.status_label.setText(status_override)
        if worker is not None:
            worker.deleteLater()
        self._sync_worker_refs()
        self.submit_btn.setEnabled(True)
        self.stop_btn.setEnabled(bool(self._tasks))
        self._update_picker_count()

    def _on_worker_finished(self, code: int, stopped: bool):
        task = self._task_from_signal()
        if task is not None:
            self._finish_task(task, code, stopped)
            return
        mode = self._active_mode
        chunks = "".join(self._worker_output_chunks)
        self._active_mode = None
        self._worker_output_chunks = []
        worker = self.worker
        self.worker = None
        failed = (code != 0) or (
            not stopped and output_indicates_failure(chunks)
        )
        if mode == "list":
            if stopped:
                self.status_label.setText("已停止")
                self.append_log("[任务结束] 已停止")
            elif not failed:
                if self._list_kind == "bilibili":
                    videos = parse_bilibili_list_output(chunks)
                else:
                    videos = parse_douyin_list_output(chunks)
                entries = parse_entries(self.url_input.toPlainText())
                homepage = self._picker_homepage or (entries[0] if entries else "")
                if videos:
                    self._populate_picker(homepage, videos, kind=self._list_kind)
                    self.status_label.setText(
                        f"找到 {len(videos)} 个可下载视频，请勾选后下载"
                    )
                    self.append_log(f"[任务结束] 共找到 {len(videos)} 个可下载视频")
                else:
                    self._clear_picker()
                    self.status_label.setText("未获取到可下载的视频")
                    self.append_log("[任务结束] 未解析到可下载的视频")
            else:
                label = f"退出码 {code}" if code != 0 else "详见日志"
                self.status_label.setText(f"获取列表失败（{label}）")
                self.append_log(f"[任务结束] 失败（{label}）")
        elif stopped:
            self.status_label.setText("已停止")
            self.append_log("[任务结束] 已停止")
        elif not failed:
            self.progress_bar.setValue(100)
            self.status_label.setText("完成")
            self.append_log("[任务结束] 成功")
        else:
            label = f"退出码 {code}" if code != 0 else "详见日志"
            self.status_label.setText(f"失败（{label}）")
            self.append_log(f"[任务结束] 失败（{label}）")
        self.submit_btn.setEnabled(True)
        self.stop_btn.setEnabled(bool(self._tasks))
        if worker is not None:
            worker.deleteLater()
        self._update_picker_count()

    def _normalize_log_text(self, text: str) -> str:
        text = str(text).replace("\r\n", "\n").replace("\r", "\n")
        lines = [line.rstrip() for line in text.split("\n")]
        text = "\n".join(lines).lstrip("\n")
        text = re.sub(r"\n{2,}", "\n", text)
        return text

    def _buffer_hidden_log(self, text: str):
        self._hidden_log_chunks.append(text)
        self._hidden_log_size += len(text)
        if self._hidden_log_size > 160000:
            merged = "".join(self._hidden_log_chunks)[-100000:]
            self._hidden_log_chunks = [merged]
            self._hidden_log_size = len(merged)

    def _append_log_text(self, text: str, newline: bool = True):
        text = self._normalize_log_text(text)
        if not text:
            return
        cursor = self.log_view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        suffix = "\n" if newline and not text.endswith("\n") else ""
        cursor.insertText(text + suffix)
        self.log_view.setTextCursor(cursor)
        self.log_view.ensureCursorVisible()
        document = self.log_view.document()
        if document.blockCount() > 6000:
            cursor.setPosition(0)
            cursor.movePosition(
                QTextCursor.MoveOperation.Down,
                QTextCursor.MoveMode.KeepAnchor,
                1500,
            )
            cursor.removeSelectedText()

    def append_log(self, text: str, newline: bool = True):
        text = self._normalize_log_text(str(text))
        if not text:
            return
        if not self._log_visible:
            if newline and not text.endswith("\n"):
                text += "\n"
            self._buffer_hidden_log(text)
            return
        self._append_log_text(text, newline)

    def toggle_log(self):
        self._log_visible = not self._log_visible
        self.log_view.setVisible(self._log_visible)
        self.toggle_log_btn.setText("隐藏日志" if self._log_visible else "显示日志")
        if not self._log_visible:
            return
        buffered = "".join(self._hidden_log_chunks)
        self._hidden_log_chunks = []
        self._hidden_log_size = 0
        if buffered:
            self._append_log_text(buffered, newline=False)

    def clear_log(self):
        self._hidden_log_chunks = []
        self._hidden_log_size = 0
        self.log_view.clear()

    def open_output_dir(self):
        target = self.output_edit.text().strip() or HERE
        if os.path.isfile(target):
            target = os.path.dirname(os.path.abspath(target))
        try:
            os.makedirs(target, exist_ok=True)
            if os.name == "nt":
                os.startfile(target)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", target])
            else:
                subprocess.Popen(["xdg-open", target])
        except Exception as exc:
            self.status_label.setText(f"无法打开输出目录: {exc}")

    def _toggle_maximize(self):
        if self.isMaximized():
            self.showNormal()
        else:
            self.showMaximized()

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.MouseButtonPress and isinstance(watched, QWidget):
            if watched is self or self.isAncestorOf(watched):
                if event.button() == Qt.MouseButton.LeftButton and not (
                    self.isMaximized() or self.isFullScreen()
                ):
                    pos = self.mapFromGlobal(event.globalPosition().toPoint())
                    rect = self.rect()
                    margin = 6
                    edges = Qt.Edge(0)
                    if pos.x() <= margin:
                        edges |= Qt.Edge.LeftEdge
                    elif pos.x() >= rect.width() - margin:
                        edges |= Qt.Edge.RightEdge
                    if pos.y() <= margin:
                        edges |= Qt.Edge.TopEdge
                    elif pos.y() >= rect.height() - margin:
                        edges |= Qt.Edge.BottomEdge
                    if edges.value:
                        handle = self.windowHandle()
                        if handle is not None and handle.startSystemResize(edges):
                            event.accept()
                            return True
        return super().eventFilter(watched, event)

    def closeEvent(self, event):
        workers = []
        seen = set()
        for task in self._tasks.values():
            worker = task.get("worker")
            if worker is not None and worker not in seen:
                seen.add(worker)
                workers.append(worker)
        if self.worker is not None and self.worker not in seen:
            workers.append(self.worker)
        if self.search_worker is not None and self.search_worker not in seen:
            workers.append(self.search_worker)
        if self.video_worker is not None and self.video_worker not in seen:
            workers.append(self.video_worker)
        running = [worker for worker in workers if worker.isRunning()]
        video_was_running = (
            self.video_worker is not None and self.video_worker in running
        )
        if running:
            answer = QMessageBox.question(
                self,
                "确认退出",
                "下载或分析任务正在运行，确定要停止并退出吗？",
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            for worker in running:
                worker.stop()
            for worker in running:
                try:
                    worker.wait(2500)
                except Exception:
                    pass
        if video_was_running:
            current_args = (
                self._video_tasks[self._video_task_index]
                if self._video_task_index < len(self._video_tasks)
                else []
            )
            self._video_remove_output(current_args)
            self.video_worker = None
        for loader in list(self._preview_workers):
            try:
                if loader.isRunning():
                    loader.requestInterruption()
                    if not loader.wait(1200):
                        loader.terminate()
                        loader.wait(500)
            except Exception:
                pass
        self.settings = self.collect_settings()
        self._persist_state()
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(self)
        event.accept()


def _load_updater():
    from crawler import updater

    return updater


class _UpdateManager(QObject):
    checkFinished = pyqtSignal(object)
    downloadFinished = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._parent_window = parent
        self._started = False
        self.checkFinished.connect(self._on_check_finished)
        self.downloadFinished.connect(self._on_download_finished)

    def start(self):
        if self._started:
            return
        self._started = True
        threading.Thread(target=self._check_worker, daemon=True).start()

    def _check_worker(self):
        updates = []
        try:
            updates = _load_updater().check_updates()
        except Exception:
            updates = []
        try:
            self.checkFinished.emit(updates)
        except Exception:
            pass

    def _on_check_finished(self, updates):
        if not updates:
            return
        try:
            text = _load_updater().format_update_prompt(updates)
        except Exception:
            return
        answer = QMessageBox.question(
            self._parent_window,
            "发现新版本",
            f"{text}\n\n是否下载更新到 CrawlerTool_Data/bin 目录？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        status = getattr(self._parent_window, "status_label", None)
        if status is not None:
            try:
                status.setText("正在下载更新…")
            except Exception:
                pass
        threading.Thread(
            target=self._download_worker, args=(list(updates),), daemon=True
        ).start()

    def _download_worker(self, updates):
        results = []
        try:
            updater = _load_updater()
            for update in updates:
                results.append(updater.download_update(update))
        except Exception as exc:
            results.append(
                {"ok": False, "name": "更新", "path": "", "message": str(exc)}
            )
        try:
            self.downloadFinished.emit(results)
        except Exception:
            pass

    def _on_download_finished(self, results):
        try:
            updater = _load_updater()
            lines = [updater.format_download_result(item) for item in results]
        except Exception:
            lines = []
        text = "\n".join(lines) or "更新未完成"
        ok = any(bool(item.get("ok")) for item in results if isinstance(item, dict))
        status = getattr(self._parent_window, "status_label", None)
        if status is not None:
            try:
                status.setText("更新完成" if ok else "更新失败")
            except Exception:
                pass
        QMessageBox.information(self._parent_window, "更新提示", text)


def _start_gui_update_check(window):
    if os.environ.get("CRAWLER_NO_UPDATE_CHECK"):
        return None
    manager = _UpdateManager(window)
    setattr(window, "_update_manager", manager)
    manager.start()
    return manager


def main():
    try:
        ensure_data_dir()
    except Exception:
        pass
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    window = CrawlerWindow()
    window.show()
    if isinstance(app, QtWidgets.QApplication):
        QTimer.singleShot(0, lambda: _start_gui_update_check(window))
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
