#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CrawlerTool PyQt6 图形外壳【增强完整版·修复优化】
- 全部常用参数做成UI控件，不再大量依赖手动输入附加参数
- 包装同目录 CrawlerTool.py
- 多行网址输入、队列执行、实时日志、配置持久化
依赖：pip install PyQt6
"""
import argparse
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
from collections import namedtuple
from PyQt6.QtCore import Qt, pyqtSignal, QProcess, QProcessEnvironment
from PyQt6.QtGui import QTextCursor, QIntValidator
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QLabel, QLineEdit, QPushButton, QComboBox, QCheckBox, QSpinBox, QDoubleSpinBox,
    QGroupBox, QPlainTextEdit, QFileDialog, QMessageBox, QScrollArea, QFrame
)

APP_TITLE = "CrawlerTool 图形外壳(完整参数UI版)"
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_TOOL = os.path.join(HERE, "CrawlerTool.py")
STATE_FILE = os.path.join(HERE, ".crawler_gui_state_v2.json")

# 顶层 argparse 全局参数（必须出现在子命令之前）
GLOBAL_FLAGS = {"--debug", "--version"}
# 在 GUI 中无意义甚至会挂住子进程的参数（QProcess 的 stdin 未关闭，--wait 会阻塞）
IGNORED_IN_GUI = {"--wait"}

URL_RE = re.compile(
    r'https?://[^\s<>"\'`()\[\]{}（）【】「」『』《》，。；;、]+',
    re.IGNORECASE,
)
TAIL_PUNCT = ".,;:!?)]}>\'\""


def extract_urls(text: str):
    urls, seen = [], set()
    for m in URL_RE.finditer(text or ""):
        u = m.group(0)
        while u and u[-1] in TAIL_PUNCT:
            u = u[:-1]
        if u and u not in seen:
            seen.add(u)
            urls.append(u)
    return urls


def parse_entries(text: str):
    out, seen = [], set()
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        urls = extract_urls(line)
        if urls:
            for u in urls:
                if u not in seen:
                    seen.add(u)
                    out.append(u)
        else:
            if line not in seen:
                seen.add(line)
                out.append(line)
    return out


Field = namedtuple("Field", "key label kind flag default hint")

# 参数定义唯一来源是 crawler.cli.build_parser()：GUI 只补充中文标签/控件类型/提示，
# 选项名、choices、默认值、必选性全部从 argparse 动作派生，避免与 CLI 漂移。
COMMON_DESTS = (
    "header", "cookie", "proxy", "timeout", "retries", "ua", "speed_limit",
    "stealth", "stealth_js", "browser_visible", "browser_profile", "fingerprint",
)
POSITIONAL_DESTS = ("urls", "target", "files", "input")

COMMAND_DESCS = {
    "auto": "自动分析网址：文件 / 视频 / 图片 / 网页媒体",
    "scan": "扫描网址接口并保存可复用站点配方",
    "file": "多线程断点续传文件下载器",
    "images": "批量下载网页 / 列表中的图片",
    "video": "视频 / 音频下载与处理",
    "music": "下载音乐：单曲 / 专辑 / 播放列表",
    "wasm": "通用 WASM：发现模块 / 解析导出 / 调用签名函数",
    "config": "查看 / 设置 ffmpeg 工具路径",
    "deps": "检查第三方库是否齐全（只检查）",
}

# dest -> (中文标签, 提示)
OPTION_UI = {
    "header": ("自定义请求头", "如 Referer: https://x.com"),
    "cookie": ("Cookie字符串", "name=value; ..."),
    "proxy": ("代理地址", "http://127.0.0.1:7890"),
    "timeout": ("超时秒数", ""),
    "retries": ("重试次数", ""),
    "ua": ("User-Agent", "留空使用内置UA"),
    "speed_limit": ("下载限速", "2M / 500K"),
    "stealth": ("TLS指纹后端", ""),
    "stealth_js": ("无头浏览器反检测JS", "实验性, 可能影响渲染"),
    "browser_visible": ("显示浏览器窗口", "手动过安全验证用"),
    "browser_profile": ("浏览器配置目录", "留空用默认目录"),
    "fingerprint": ("设备指纹", ""),
    "output": ("输出目录", "留空使用当前目录"),
    "workers": ("并发数", ""),
    "parts": ("分块连接数", ""),
    "keep_parts": ("保留续传状态文件", ""),
    "min_kb": ("图片最小KB", ""),
    "ext": ("图片扩展名", ""),
    "limit": ("媒体最大下载数", "0=不限制"),
    "method": ("下载方式", ""),
    "cookies_from_browser": ("从浏览器读取Cookie", ""),
    "cookie_file": ("Cookie文件", "json/txt"),
    "name": ("输出文件名", "不含扩展名"),
    "audio_only": ("仅下载音频", ""),
    "audio_format": ("音频格式", ""),
    "image_format": ("图片输出格式", "留空保留原格式"),
    "video_format": ("视频输出格式", ""),
    "audio_quality": ("音乐质量", "0 最好, 或 320K/192K"),
    "playlist": ("下载播放列表", ""),
    "collection": ("B站合集数量", "留空=只下当前; 0=全部; N=前N个"),
    "douyin_limit": ("抖音主页下载上限", "0=全部"),
    "douyin_workers": ("抖音并行数", "作品数>8 时生效"),
    "images_only": ("仅处理图片", ""),
    "videos_only": ("仅处理视频", ""),
    "dry_run": ("只分析不下载", ""),
    "recipe_dir": ("配方保存目录", "留空用 sites/"),
    "no_save": ("只扫描不保存配方", ""),
    "no_scripts": ("不下载页面JS脚本", ""),
    "max_scripts": ("最多抓取脚本数", ""),
    "max_candidates": ("最多探测候选数", ""),
    "format": ("格式筛选", ""),
    "container": ("输出容器", ""),
    "codec": ("视频编码", "copy 或 libx264"),
    "crf": ("CRF质量", "越小越好"),
    "width": ("缩放宽度", "0=不缩放"),
    "height": ("缩放高度", "0=不缩放"),
    "aac_adtstoasc": ("AAC修复(m3u8)", ""),
    "reencode": ("重新编码(merge)", ""),
    "fps": ("帧率(convert)", "0=不修改"),
    "no_audio": ("去除音频", ""),
    "bitrate": ("音频码率", "192k; wav/flac 无效"),
    "quality": ("音频质量", "0 最好, 或 320K/192K"),
    "source_format": ("yt-dlp源格式", "留空 bestaudio/best"),
    "no_metadata": ("不写入标签", ""),
    "no_cover": ("不嵌入封面", ""),
    "write_cover": ("保存封面图片", ""),
    "archive": ("归档文件", "避免重复下载"),
    "no_preview_check": ("关闭试听片段检测", ""),
    "ffmpeg": ("ffmpeg路径", ""),
    "ffprobe": ("ffprobe路径", ""),
    "ffplay": ("ffplay路径", ""),
    "autodetect": ("自动检测ffmpeg", ""),
    "export_name": ("导出函数名", "run 必填"),
    "data": ("文本输入", "按 UTF-8 传入"),
    "data_hex": ("十六进制输入", "如 616263"),
    "data_file": ("二进制输入文件", ""),
    "args": ("参数模式", "bytes / none / i32:ptr,len,..."),
    "ret": ("返回模式", "cstr / i32 / i64 / void ..."),
    "malloc_export": ("malloc 导出名", ""),
    "input_ptr": ("输入地址", "留空自动, 如 0x1000"),
    "init": ("初始化导出", "逗号分隔, 如 __wasm_call_ctors"),
    "exec_timeout": ("执行超时秒", ""),
    "describe": ("解析每个模块", "discover 用"),
}

# (子命令, 动作, dest) -> 标签覆盖（同一 dest 在不同子命令语义不同时用）
LABEL_OVERRIDE = {
    ("auto", "", "workers"): "图片并发数",
    ("auto", "", "parts"): "下载分块数",
    ("video", "download", "format"): "yt-dlp格式筛选",
    ("video", "audio", "format"): "音频格式",
    ("video", "merge", "output"): "输出文件",
    ("video", "convert", "output"): "输出视频",
    ("video", "audio", "output"): "输出音频文件",
    ("images", "", "output"): "输出目录",
    ("file", "", "output"): "输出目录/文件",
}

# (子命令, 动作) -> (位置参数标签, 提示)
POSITIONAL_UI = {
    ("auto", ""): ("网址", "每行一个链接"),
    ("scan", ""): ("待扫描网址", "每行一个链接"),
    ("file", ""): ("文件网址", "每行一个链接"),
    ("images", ""): ("网页/本地txt/html", "每行一个目标"),
    ("video", "download"): ("视频网址", "每行一个链接"),
    ("video", "merge"): ("视频文件(按顺序)", "每行一个文件"),
    ("video", "convert"): ("输入视频", "每行一个文件"),
    ("video", "audio"): ("输入视频", "每行一个文件"),
    ("video", "info"): ("媒体文件", "每行一个文件"),
    ("music", ""): ("音乐网址", "每行一个链接"),
    ("wasm", "inspect"): ("模块路径/网址", "本地 .wasm 或 http(s)"),
    ("wasm", "run"): ("模块路径/网址", "本地 .wasm 或 http(s)"),
    ("wasm", "discover"): ("网页/本地HTML", "URL 或文件路径"),
}

# 无 choices 但希望用下拉框的字段（首项空串 = 不使用）
CHOICE_OVERRIDE = {
    "cookies_from_browser": ["", "edge", "chrome", "firefox", "safari"],
}


def _primary_flag(action) -> str:
    longs = [s for s in action.option_strings if s.startswith("--")]
    return longs[0] if longs else action.option_strings[0]


def _field_kind(sub: str, act: str, dest: str, action):
    if dest == "output" and sub == "video" and act in ("merge", "convert", "audio"):
        return "save"
    if dest in ("ffmpeg", "ffprobe", "ffplay", "data_file", "archive"):
        return "file"
    if dest in ("browser_profile", "recipe_dir"):
        return "dir"
    if action.nargs == 0:
        return "check"
    if action.choices is not None or dest in CHOICE_OVERRIDE:
        return "choice"
    if action.type is int:
        return "opt_number" if action.nargs == "?" else "number"
    if action.type is float:
        return "float"
    return "text"


def _normalize_default(kind: str, default, required: bool):
    if kind == "check":
        return bool(default)
    if isinstance(default, (list, tuple, dict, set)):
        # append/多值参数的默认容器不能显示成 "[]" 之类文本
        return ""
    if kind == "number":
        return int(default) if default is not None else 0
    if kind == "float":
        return float(default) if default is not None else 0.0
    if kind == "opt_number":
        return "" if default is None else str(int(default))
    if kind == "choice":
        if default is None:
            return ""
        return str(default)
    return "" if default is None else str(default)


def _derive_field(sub: str, act: str, action, positional: bool = False) -> Field:
    dest = action.dest
    if positional:
        label, hint = POSITIONAL_UI.get((sub, act), ("输入", "每行一个"))
        return Field("url", label, "url", None, "", hint)
    label, hint = OPTION_UI.get(dest, (dest.replace("_", " "), ""))
    label = LABEL_OVERRIDE.get((sub, act, dest), label)
    kind = _field_kind(sub, act, dest, action)
    if kind == "choice":
        options = CHOICE_OVERRIDE.get(dest)
        if options is None:
            options = [str(x) for x in (action.choices or [])]
            if action.default is None and not action.required:
                options = [""] + options
        hint = "/".join(options)
        default = _normalize_default(kind, action.default, action.required)
        if default not in options:
            default = options[0] if options else ""
    else:
        default = _normalize_default(kind, action.default, action.required)
    return Field(dest, label, kind, _primary_flag(action), default, hint)


def _derive_fields(sub: str, act: str, parser) -> list[Field]:
    fields: list[Field] = []
    optionals: list[Field] = []
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction) or action.dest == "help":
            continue
        if not action.option_strings:
            if action.dest in POSITIONAL_DESTS:
                fields.append(_derive_field(sub, act, action, positional=True))
            continue
        if action.dest in COMMON_DESTS:
            continue
        optionals.append(_derive_field(sub, act, action))
    return fields + optionals


def _derive_net_fields(sample_parser) -> list[Field]:
    by_dest = {}
    for action in sample_parser._actions:
        if action.option_strings and action.dest in COMMON_DESTS:
            # 公共参数统一用 (cmd="", act="") 的规则，避免按子命令切 kind
            field = _derive_field("", "", action)
            if field.key == "output":
                continue
            by_dest[action.dest] = field
    return [by_dest[d] for d in COMMON_DESTS if d in by_dest]


def load_cli_metadata():
    """从 crawler.cli.build_parser() 派生 COMMANDS 与 NET_FIELDS。"""
    if HERE not in sys.path:
        sys.path.insert(0, HERE)
    from crawler.cli import build_parser

    parser = build_parser()
    subs = None
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            subs = action.choices
            break
    if not subs:
        raise RuntimeError("crawler.cli.build_parser() 没有子命令")

    commands: dict[str, dict] = {}
    net_fields: list[Field] | None = None
    for sub, sp in subs.items():
        nested = None
        for action in sp._actions:
            if isinstance(action, argparse._SubParsersAction):
                nested = action.choices
                break
        supports_net = any(
            a.option_strings and a.dest in COMMON_DESTS for a in sp._actions
        )
        if supports_net and net_fields is None:
            net_fields = _derive_net_fields(sp)
        entry: dict = {"desc": COMMAND_DESCS.get(sub, sub), "net": supports_net}
        if nested:
            entry["actions"] = list(nested.keys())
            entry["fields_by_action"] = {
                act: _derive_fields(sub, act, asp) for act, asp in nested.items()
            }
            entry["net_by_action"] = {
                act: any(
                    a.option_strings and a.dest in COMMON_DESTS for a in asp._actions
                )
                for act, asp in nested.items()
            }
        else:
            entry["fields"] = _derive_fields(sub, "", sp)
        commands[sub] = entry
    if not net_fields:
        raise RuntimeError("crawler.cli 公共网络参数缺失")
    return commands, net_fields


COMMANDS, NET_FIELDS = load_cli_metadata()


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
        p = os.path.join(base, name)
        if low.startswith("python3") and os.path.isdir(p):
            for fn in ("python.exe", "python3.exe"):
                exe = os.path.join(p, fn)
                if os.path.isfile(exe):
                    out.append(exe)
        elif low in ("python.exe", "python3.exe") and os.path.isfile(p):
            out.append(p)
    return out


def _common_python_paths():
    """冻结版自身不是解释器，PATH 缺失时再探测常见安装位置。"""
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
        for p in (
            "/usr/local/bin/python3",
            "/usr/bin/python3",
            "/opt/homebrew/bin/python3",
            "/usr/local/bin/python",
            "/usr/bin/python",
        ):
            paths.append(p)
    return paths


def python_exe() -> str:
    if getattr(sys, "frozen", False):
        env = os.environ.get("CRAWLERTOOL_PYTHON", "").strip()
        if env and os.path.isfile(env):
            return env
        for name in ("python", "python3", "py"):
            p = shutil.which(name)
            if p:
                return p
        for p in _common_python_paths():
            if os.path.isfile(p):
                return p
        return "python"
    exe = sys.executable or "python"
    if os.name == "nt" and exe.lower().endswith("pythonw.exe"):
        exe = exe[:-len("pythonw.exe")] + "python.exe"
    return exe


def split_args(s: str):
    s = (s or "").strip()
    if not s:
        return []
    try:
        parts = shlex.split(s, posix=False)
    except ValueError:
        parts = s.split()
    out = []
    for p in parts:
        if len(p) >= 2 and p[0] == p[-1] and p[0] in "\"'":
            p = p[1:-1]
        out.append(p)
    return out


def format_cmd_for_log(args) -> str:
    """生成可读的命令行字符串（含空格参数自动加引号），仅用于日志展示。"""
    def q(s: str) -> str:
        if s == "":
            return '""'
        if any(ch in s for ch in " \t"):
            return '"' + s.replace('"', '\\"') + '"'
        return s
    return " ".join(q(a) for a in args)


LEGACY_FIELD_ALIASES = {"out": "output", "cookies_file": "cookie_file"}


def migrate_cached_fields(cache):
    """迁移旧版状态文件中的字段 key，避免升级后参数丢失。"""
    if not isinstance(cache, dict):
        return {}
    out = {}
    for sub, vals in cache.items():
        if not isinstance(vals, dict):
            continue
        fixed = dict(vals)
        for old, new in LEGACY_FIELD_ALIASES.items():
            if old in fixed:
                if new not in fixed:
                    fixed[new] = fixed[old]
                fixed.pop(old, None)
        out[sub] = fixed
    return out


def _stop_process_tree(proc, new_group: bool = False) -> None:
    """结束子进程以及它派生的 ffmpeg / yt-dlp 等整棵进程树。"""
    if proc is None:
        return
    try:
        pid = int(proc.processId())
    except Exception:
        pid = 0
    if os.name == "nt":
        if pid > 0:
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    timeout=5,
                )
            except Exception:
                pass
    elif pid > 0:
        try:
            if new_group:
                os.killpg(pid, signal.SIGKILL)
            else:
                os.kill(pid, signal.SIGKILL)
        except Exception:
            pass
    try:
        if proc.state() != QProcess.ProcessState.NotRunning:
            proc.kill()
    except Exception:
        pass


class UrlTextEdit(QPlainTextEdit):
    clipboardRequested = pyqtSignal()
    cleanRequested = pyqtSignal()
    focusLost = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setTabChangesFocus(True)
        self.setPlaceholderText(
            "每行一个网址/本地路径；粘贴整段文本会自动提取链接\nCtrl+Enter清洗；右键菜单提供提取功能"
        )

    def insertFromMimeData(self, source):
        text = source.text() if source else ""
        if text:
            urls = extract_urls(text)
            if urls:
                self._merge_entries(urls)
                return
        super().insertFromMimeData(source)

    def _merge_entries(self, new_entries):
        existing = parse_entries(self.toPlainText())
        merged = existing + [x for x in new_entries if x not in existing]
        self.setPlainText("\n".join(merged))
        self.moveCursor(QTextCursor.MoveOperation.End)

    def dropEvent(self, event):
        mime = event.mimeData()
        if mime and mime.hasText():
            urls = extract_urls(mime.text())
            if urls:
                self._merge_entries(urls)
                event.acceptProposedAction()
                return
        super().dropEvent(event)

    def keyPressEvent(self, event):
        ctrl = bool(event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        if ctrl and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.cleanRequested.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.focusLost.emit()

    def contextMenuEvent(self, event):
        menu = self.createStandardContextMenu()
        menu.addSeparator()
        act_clip = menu.addAction("🔗 从剪贴板提取网址")
        act_clip.triggered.connect(lambda: self.clipboardRequested.emit())
        act_clean = menu.addAction("✨ 清洗为每行一个条目")
        act_clean.triggered.connect(lambda: self.cleanRequested.emit())
        text = self.toPlainText().strip()
        if text:
            act_copy = menu.addAction("📋 复制全部条目")
            act_copy.triggered.connect(lambda: QApplication.clipboard().setText("\n".join(parse_entries(text))))
        menu.exec(event.globalPos())


class MultiUrlEdit(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.auto_clean_on_focus_out = True
        v = QVBoxLayout(self)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(4)
        self.edit = UrlTextEdit(self)
        self.edit.setFixedHeight(108)
        v.addWidget(self.edit)
        bar = QHBoxLayout()
        bar.setContentsMargins(0, 0, 0, 0)
        bar.setSpacing(6)
        self.count_label = QLabel("0 个网址")
        self.count_label.setStyleSheet("color:#888;")
        bar.addWidget(self.count_label)
        bar.addStretch()
        self.btn_paste = QPushButton("📋 粘贴提取")
        self.btn_clean = QPushButton("✨ 清洗")
        self.btn_clear = QPushButton("🗑 清空")
        for b in (self.btn_paste, self.btn_clean, self.btn_clear):
            b.setFixedHeight(24)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            bar.addWidget(b)
        v.addLayout(bar)
        self.btn_paste.clicked.connect(self.extract_from_clipboard)
        self.btn_clean.clicked.connect(self.clean_now)
        self.btn_clear.clicked.connect(self.clear_all)
        self.edit.textChanged.connect(self._update_count)
        self.edit.clipboardRequested.connect(self.extract_from_clipboard)
        self.edit.cleanRequested.connect(self.clean_now)
        self.edit.focusLost.connect(self._on_focus_lost)
        self._update_count()

    def entries(self):
        return parse_entries(self.edit.toPlainText())

    def urls(self):
        return extract_urls(self.edit.toPlainText())

    def text(self):
        return self.edit.toPlainText()

    def setText(self, text):
        self.edit.setPlainText(text or "")

    def clean_now(self):
        text = self.edit.toPlainText()
        if not text.strip():
            return
        new = "\n".join(self.entries())
        if new and new != text:
            self.edit.setPlainText(new)

    def extract_from_clipboard(self):
        text = QApplication.clipboard().text() or ""
        urls = extract_urls(text)
        if urls:
            existing = self.entries()
            merged = existing + [u for u in urls if u not in existing]
            self.edit.setPlainText("\n".join(merged))
            self.edit.setFocus()

    def clear_all(self):
        self.edit.clear()

    def _on_focus_lost(self):
        if self.auto_clean_on_focus_out:
            self.clean_now()

    def _update_count(self):
        entries = self.entries()
        n = len(entries)
        m = len(extract_urls(self.edit.toPlainText()))
        if n == 0:
            self.count_label.setText("0 个网址")
            self.count_label.setStyleSheet("color:#888;")
        elif m == n:
            self.count_label.setText(f"{n} 个网址")
            self.count_label.setStyleSheet("color:#2e7d32;")
        else:
            self.count_label.setText(f"{n} 项条目（其中 {m} 个网址）")
            self.count_label.setStyleSheet("color:#1565c0;")


class CrawlerWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.resize(1050, 920)
        self.cache = {}
        self.net_cache = {}
        self.field_widgets = {}
        self.net_widgets = {}
        self.current_sub = None
        self.current_action = ""
        self._loading = True
        self._proc_group = False
        self.proc = None
        self._queue = []
        self._total = 0
        self._index = 0
        self._build_ui()
        self._load_state()
        self._loading = False
        if self.current_sub is None:
            self._on_cmd_changed(self.cmd_combo.currentText())

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)

        # 内核路径
        top = QHBoxLayout()
        top.addWidget(QLabel("内核 CrawlerTool.py："))
        self.tool_edit = QLineEdit(DEFAULT_TOOL)
        top.addWidget(self.tool_edit, 1)
        btn = QPushButton("浏览…")
        btn.clicked.connect(self._pick_tool)
        top.addWidget(btn)
        root.addLayout(top)

        # 命令+子命令行
        row = QHBoxLayout()
        row.addWidget(QLabel("功能："))
        self.cmd_combo = QComboBox()
        self.cmd_combo.addItems(list(COMMANDS.keys()))
        self.cmd_combo.currentTextChanged.connect(self._on_cmd_changed)
        row.addWidget(self.cmd_combo)

        self.action_label = QLabel("子命令：")
        self.action_combo = QComboBox()
        self.action_combo.currentTextChanged.connect(self._on_action_changed)
        row.addWidget(self.action_label)
        row.addWidget(self.action_combo)
        self.action_label.hide()
        self.action_combo.hide()

        self.desc_label = QLabel()
        self.desc_label.setStyleSheet("color:#666;")
        row.addWidget(self.desc_label)
        row.addStretch()
        root.addLayout(row)

        # 滚动区域：参数面板
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll_content = QWidget()
        scroll_layout = QVBoxLayout(scroll_content)
        scroll.setWidget(scroll_content)

        self.param_group = QGroupBox("命令参数")
        self.param_layout = QGridLayout(self.param_group)
        scroll_layout.addWidget(self.param_group)

        # 网络高级公共参数组
        self.net_group = QGroupBox("网络高级设置(所有下载共用)")
        self.net_layout = QGridLayout(self.net_group)
        scroll_layout.addWidget(self.net_group)
        self._build_net_fields()

        root.addWidget(scroll, stretch=3)

        # 兜底附加参数
        extra = QHBoxLayout()
        extra.addWidget(QLabel("兜底附加参数："))
        self.extra_edit = QLineEdit()
        self.extra_edit.setPlaceholderText(
            "全局参数 --debug/--version 会自动前移；其余如 --foo 会追加到子命令末尾"
        )
        extra.addWidget(self.extra_edit, 1)
        root.addLayout(extra)

        # 按钮栏
        btns = QHBoxLayout()
        self.run_btn = QPushButton("▶ 运行")
        self.run_btn.clicked.connect(self.run)
        self.stop_btn = QPushButton("■ 停止")
        self.stop_btn.clicked.connect(self.stop)
        self.stop_btn.setEnabled(False)
        self.paste_btn = QPushButton("📋 剪贴板提取网址")
        self.paste_btn.clicked.connect(self.paste_clipboard_url)
        clear_log_btn = QPushButton("清空日志")
        clear_log_btn.clicked.connect(self.clear_log)
        open_out_btn = QPushButton("打开输出目录")
        open_out_btn.clicked.connect(self.open_out)
        btns.addWidget(self.run_btn)
        btns.addWidget(self.stop_btn)
        btns.addWidget(self.paste_btn)
        btns.addWidget(clear_log_btn)
        btns.addWidget(open_out_btn)
        btns.addStretch()
        self.status_label = QLabel("空闲")
        btns.addWidget(self.status_label)
        root.addLayout(btns)

        # 日志
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setStyleSheet("font-family:Consolas,'Courier New';font-size:9pt;")
        root.addWidget(self.log_view, stretch=4)

    def _build_net_fields(self):
        while self.net_layout.count():
            it = self.net_layout.takeAt(0)
            w = it.widget()
            if w:
                w.deleteLater()
        self.net_widgets.clear()
        col = 0
        row = 0
        for f in NET_FIELDS:
            cell, w = self._make_field_widget(f, self.net_cache.get(f.key, {}))
            self.net_layout.addWidget(cell, row, col)
            self.net_widgets[f.key] = w
            col += 1
            if col >= 2:
                col = 0
                row += 1

    def _make_field_widget(self, f, saved: dict):
        cell = QWidget()
        h = QHBoxLayout(cell)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(QLabel(f.label + "："))
        w = None
        # saved 既可能是 {key: value}，也可能是直接的值
        if isinstance(saved, dict):
            val = saved.get(f.key, f.default)
        else:
            val = saved if saved not in (None, "") else f.default
        if f.kind == "check":
            w = QCheckBox()
            w.setChecked(bool(val))
            h.addWidget(w)
            h.addStretch()
        elif f.kind == "choice":
            w = QComboBox()
            raw = f.hint or ""
            options = [x for x in raw.split("/")] if raw else []
            if not options:
                options = [str(f.default)] if f.default not in (None, "") else [""]
            for opt in options:
                w.addItem(opt if opt else "(不使用)", opt)
            target = "" if val is None else str(val)
            idx = w.findData(target)
            if idx < 0:
                idx = w.findData(str(f.default))
            if idx < 0:
                idx = 0
            w.setCurrentIndex(idx)
            h.addWidget(w)
            h.addStretch()
        elif f.kind == "number":
            w = QSpinBox()
            w.setRange(0, 9999)
            try:
                w.setValue(int(val))
            except (ValueError, TypeError):
                w.setValue(int(f.default or 0))
            h.addWidget(w)
            h.addStretch()
        elif f.kind == "float":
            w = QDoubleSpinBox()
            w.setRange(0, 9999)
            w.setDecimals(2)
            w.setSingleStep(0.5)
            try:
                w.setValue(float(val))
            except (ValueError, TypeError):
                w.setValue(float(f.default or 0))
            h.addWidget(w)
            h.addStretch()
        elif f.kind == "opt_number":
            w = QLineEdit()
            w.setValidator(QIntValidator(0, 99999, w))
            w.setText(str(val or ""))
            w.setPlaceholderText(f.hint or "")
            h.addWidget(w, 1)
        elif f.kind in ("file", "dir", "save"):
            w = QLineEdit()
            w.setText(str(val or ""))
            w.setPlaceholderText(f.hint or "")
            h.addWidget(w, 1)
            pbtn = QPushButton("…")
            pbtn.setFixedWidth(30)
            pbtn.clicked.connect(lambda checked, edit=w, k=f.kind: self._pick_path(edit, k))
            h.addWidget(pbtn)
        else:
            w = QLineEdit()
            w.setText(str(val or ""))
            w.setPlaceholderText(f.hint or "")
            h.addWidget(w, 1)
        return cell, w

    def _fields_for(self, sub: str, action: str = ""):
        info = COMMANDS[sub]
        if info.get("actions"):
            return info.get("fields_by_action", {}).get(action, [])
        return info.get("fields", [])

    def _net_enabled(self, sub: str, action: str | None = None) -> bool:
        info = COMMANDS.get(sub)
        if not info:
            return False
        if info.get("actions"):
            if action is None:
                action = self.current_action
            return bool(info.get("net_by_action", {}).get(action, False))
        return bool(info.get("net"))

    def _sync_net_group(self):
        self.net_group.setVisible(self._net_enabled(self.current_sub))

    def _cache_key(self, sub=None, action=None) -> str:
        sub = self.current_sub if sub is None else sub
        info = COMMANDS.get(sub or "", {})
        if info.get("actions"):
            action = self.current_action if action is None else action
            return f"{sub}:{action}"
        return sub or ""

    def _stash_current(self):
        if self._loading or not self.current_sub:
            return
        if COMMANDS[self.current_sub].get("actions") and not self.current_action:
            return
        self.cache[self._cache_key(self.current_sub, self.current_action)] = (
            self._collect_values()
        )

    def _apply_command(self, sub: str, preferred_action: str = ""):
        info = COMMANDS[sub]
        self.current_sub = sub
        self.desc_label.setText(info["desc"])
        actions = list(info.get("actions") or [])
        self.action_combo.blockSignals(True)
        self.action_combo.clear()
        if actions:
            self.action_combo.addItems(actions)
            if preferred_action in actions:
                self.action_combo.setCurrentText(preferred_action)
        self.action_combo.blockSignals(False)
        self.current_action = self.action_combo.currentText() if actions else ""
        show_action = bool(actions)
        self.action_label.setVisible(show_action)
        self.action_combo.setVisible(show_action)
        self._rebuild_params()
        self._sync_net_group()

    def _on_cmd_changed(self, sub: str):
        if sub not in COMMANDS:
            return
        self._stash_current()
        self._apply_command(sub)

    def _on_action_changed(self, action: str):
        if not self.current_sub or action == self.current_action:
            return
        self._stash_current()
        self.current_action = action
        self._rebuild_params()
        self._sync_net_group()

    def _rebuild_params(self):
        sub = self.current_sub
        if not sub:
            return
        while self.param_layout.count():
            item = self.param_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self.field_widgets.clear()
        action = self.current_action
        fields = self._fields_for(sub, action)
        key = self._cache_key(sub, action)
        saved = self.cache.get(key)
        if not isinstance(saved, dict):
            legacy = self.cache.get(sub)
            saved = legacy if isinstance(legacy, dict) else {}
        grid_row = 0
        col = 0
        for f in fields:
            if f.kind == "url":
                if col != 0:
                    grid_row += 1
                    col = 0
                cell = QWidget()
                v = QVBoxLayout(cell)
                v.setContentsMargins(0, 0, 0, 0)
                v.addWidget(QLabel(f.label + "："))
                w = MultiUrlEdit()
                if f.key in saved:
                    w.setText(str(saved[f.key]))
                v.addWidget(w)
                self.param_layout.addWidget(cell, grid_row, 0, 1, 2)
                self.field_widgets[f.key] = w
                grid_row += 1
                continue
            cell, w = self._make_field_widget(f, saved)
            self.param_layout.addWidget(cell, grid_row, col)
            self.field_widgets[f.key] = w
            col += 1
            if col >= 2:
                col = 0
                grid_row += 1
        self.param_layout.setColumnStretch(0, 1)
        self.param_layout.setColumnStretch(1, 1)

    def _collect_values(self):
        vals = {}
        if not self.current_sub:
            return vals
        for f in self._fields_for(self.current_sub, self.current_action):
            w = self.field_widgets.get(f.key)
            if w is None:
                continue
            if f.kind == "check":
                vals[f.key] = w.isChecked()
            elif f.kind == "choice":
                data = w.currentData()
                vals[f.key] = "" if data is None else str(data)
            elif f.kind in ("number", "float"):
                vals[f.key] = w.value()
            elif f.kind == "url" and isinstance(w, MultiUrlEdit):
                vals[f.key] = w.text()
            else:
                vals[f.key] = w.text().strip()
        return vals

    def _collect_net_values(self):
        vals = {}
        for f in NET_FIELDS:
            w = self.net_widgets.get(f.key)
            if w is None:
                continue
            if f.kind == "check":
                vals[f.key] = w.isChecked()
            elif f.kind == "choice":
                data = w.currentData()
                vals[f.key] = "" if data is None else str(data)
            elif f.kind in ("number", "float"):
                vals[f.key] = w.value()
            else:
                vals[f.key] = w.text().strip()
        return vals

    def _build_task_list(self):
        tool = self.tool_edit.text().strip() or DEFAULT_TOOL
        sub = self.cmd_combo.currentText()
        info = COMMANDS[sub]
        action = self.current_action if info.get("actions") else ""
        url_w = self.field_widgets.get("url")
        entries = []
        if isinstance(url_w, MultiUrlEdit):
            url_w.clean_now()
            entries = url_w.entries()
        values = self._collect_values()
        net_vals = self._collect_net_values()
        values.pop("url", None)
        fields = self._fields_for(sub, action)
        net_on = self._net_enabled(sub, action)
        bulk = (sub == "video" and action == "merge")

        # 拆分兜底参数：全局参数前移，其余后置；GUI 无意义的丢弃
        extra_tokens = split_args(self.extra_edit.text())
        global_tokens, local_tokens = [], []
        for t in extra_tokens:
            if t in IGNORED_IN_GUI:
                continue
            if t in GLOBAL_FLAGS:
                global_tokens.append(t)
            else:
                local_tokens.append(t)

        def build_arg_list(positional_items):
            # 顶层全局参数必须在子命令之前（argparse 约束）
            args = [tool] + global_tokens + [sub]
            if info.get("actions"):
                args.append(action)
            pos = list(positional_items)
            opts = []

            for f in fields:
                if f.key == "url" or not f.flag:
                    continue
                val = values.get(f.key)
                if f.kind == "check":
                    if bool(val):
                        opts.append(f.flag)
                    continue
                if val is None:
                    continue
                # dir/save 类型：只要非空就传，避免内核默认与 UI 默认不一致
                if f.kind in ("dir", "save"):
                    sval = str(val).strip()
                    if sval:
                        opts.extend([f.flag, sval])
                    continue
                if str(val) == str(f.default):
                    continue
                sval = str(val)
                if sval == "":
                    continue
                opts.extend([f.flag, sval])

            if net_on:
                for nf in NET_FIELDS:
                    nv = net_vals.get(nf.key)
                    if nf.kind == "check":
                        if bool(nv):
                            opts.append(nf.flag)
                        continue
                    if nv is None:
                        continue
                    sval = str(nv)
                    if sval == "" or sval == str(nf.default):
                        continue
                    opts.extend([nf.flag, sval])

            args += pos + opts
            args += local_tokens
            return args

        # merge 子命令：每个文件是独立的 argv 位置参数（不是拼成一串）
        if bulk:
            return [build_arg_list(entries)] if entries else []
        if entries:
            return [build_arg_list([e]) for e in entries]
        return [build_arg_list([])]

    def run(self):
        if self.proc is not None and self.proc.state() != QProcess.ProcessState.NotRunning:
            return
        tool = self.tool_edit.text().strip() or DEFAULT_TOOL
        if not os.path.isfile(tool):
            QMessageBox.critical(self, "找不到内核", f"未找到CrawlerTool.py：\n{tool}")
            return

        # 校验：命令有 url 字段时，必须至少填一个条目
        sub = self.cmd_combo.currentText()
        info = COMMANDS[sub]
        action = self.current_action if info.get("actions") else ""
        need_input = any(f.kind == "url" for f in self._fields_for(sub, action))
        url_w = self.field_widgets.get("url")
        if need_input and isinstance(url_w, MultiUrlEdit):
            url_w.clean_now()
            if not url_w.entries():
                QMessageBox.warning(self, "缺少输入", "请至少输入一个网址或本地文件路径")
                return

        tasks = self._build_task_list()
        if not tasks:
            QMessageBox.warning(self, "无任务", "没有可执行的命令（请检查输入）")
            return
        self._queue = tasks
        self._total = len(tasks)
        self._index = 0
        self.run_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self._launch_next()

    def _launch_next(self):
        if not self._queue:
            self.run_btn.setEnabled(True)
            self.stop_btn.setEnabled(False)
            self.status_label.setText("空闲")
            return
        args = self._queue.pop(0)
        self._index += 1
        prefix = f"[{self._index}/{self._total}] " if self._total > 1 else ""
        self.append_log("\n" + "=" * 75)
        self.append_log(prefix + "$ " + format_cmd_for_log([python_exe()] + args))
        self.status_label.setText(f"运行中 {self._index}/{self._total}" if self._total > 1 else "运行中…")
        self.proc = QProcess(self)
        self._proc_group = False
        if os.name != "nt" and hasattr(self.proc, "setChildProcessModifier"):
            try:
                self.proc.setChildProcessModifier(os.setsid)
                self._proc_group = True
            except Exception:
                self._proc_group = False
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        env.insert("PYTHONUNBUFFERED", "1")
        self.proc.setProcessEnvironment(env)
        self.proc.readyReadStandardOutput.connect(self._on_output)
        self.proc.finished.connect(self._on_finished)
        self.proc.errorOccurred.connect(self._on_error)
        self.proc.start(python_exe(), args)
        if not self.proc.waitForStarted(3000):
            self.append_log("[启动失败] Python子进程无法启动")
            self._cleanup_proc()
            if self._queue:
                self._launch_next()
            else:
                self.run_btn.setEnabled(True)
                self.stop_btn.setEnabled(False)
                self.status_label.setText("启动失败")

    def stop(self):
        self._queue.clear()
        if self.proc and self.proc.state() != QProcess.ProcessState.NotRunning:
            _stop_process_tree(self.proc, self._proc_group)
            self.status_label.setText("正在停止…")

    def _on_output(self):
        if not self.proc:
            return
        data = bytes(self.proc.readAllStandardOutput()).decode("utf-8", "replace")
        if data:
            self.append_log(data, newline=False)

    def _on_finished(self, exit_code, _status):
        self.append_log(f"\n[进程结束] 退出码={exit_code}")
        self._cleanup_proc()
        if self._queue:
            self._launch_next()
            return
        self.run_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.status_label.setText("空闲" if exit_code == 0 else f"结束，退出码 {exit_code}")

    def _cleanup_proc(self):
        p = self.proc
        self.proc = None
        self._proc_group = False
        if p is not None:
            try:
                p.deleteLater()
            except Exception:
                pass

    def _on_error(self, err):
        self.append_log(f"\n[进程错误] {err}")

    def _pick_tool(self):
        p, _ = QFileDialog.getOpenFileName(self, "选择CrawlerTool.py", HERE, "Python(*.py);;全部文件(*)")
        if p:
            self.tool_edit.setText(p)

    def _pick_path(self, edit: QLineEdit, kind: str):
        if kind == "dir":
            p = QFileDialog.getExistingDirectory(self, "选择目录")
        elif kind == "save":
            p, _ = QFileDialog.getSaveFileName(self, "选择输出文件", "", "全部文件(*)")
        else:
            p, _ = QFileDialog.getOpenFileName(self, "选择文件", "", "全部文件(*)")
        if p:
            edit.setText(p)

    def paste_clipboard_url(self):
        w = self.field_widgets.get("url")
        if not isinstance(w, MultiUrlEdit):
            self.status_label.setText("当前功能没有网址输入框")
            return
        w.extract_from_clipboard()
        self.status_label.setText(f"已提取 {len(w.urls())} 个网址")

    def append_log(self, text: str, newline=True):
        cur = self.log_view.textCursor()
        cur.movePosition(QTextCursor.MoveOperation.End)
        suf = "\n" if newline and not text.endswith("\n") else ""
        cur.insertText(text + suf)
        self.log_view.setTextCursor(cur)
        self.log_view.ensureCursorVisible()
        doc = self.log_view.document()
        if doc.blockCount() > 22000:
            cur.setPosition(0)
            cur.movePosition(QTextCursor.MoveOperation.Down, QTextCursor.MoveMode.KeepAnchor, 2500)
            cur.removeSelectedText()

    def clear_log(self):
        self.log_view.clear()

    def open_out(self):
        w = self.field_widgets.get("output")
        out = w.text().strip() if hasattr(w, "text") else ""
        if not out:
            out = os.getcwd()
        kind = ""
        for f in self._fields_for(self.current_sub, self.current_action):
            if f.key == "output":
                kind = f.kind
                break
        target = out
        if os.path.isfile(target) or (kind == "save" and not os.path.isdir(target)):
            target = os.path.dirname(os.path.abspath(target))
        try:
            os.makedirs(target, exist_ok=True)
            if os.name == "nt":
                os.startfile(target)
            elif sys.platform == "darwin":
                os.system(f'open "{target}"')
            else:
                os.system(f'xdg-open "{target}"')
        except Exception as e:
            QMessageBox.warning(self, "打开失败", str(e))

    def _save_state(self):
        self._stash_current()
        self.net_cache = self._collect_net_values()
        payload = {
            "tool": self.tool_edit.text(),
            "cmd": self.cmd_combo.currentText(),
            "action": self.current_action,
            "extra": self.extra_edit.text(),
            "fields": self.cache,
            "net": self.net_cache,
        }
        try:
            with open(STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _load_state(self):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                d = json.load(f)
        except Exception:
            return
        if isinstance(d.get("fields"), dict):
            self.cache = migrate_cached_fields(d["fields"])
        if isinstance(d.get("net"), dict):
            self.net_cache = d["net"]
            self._build_net_fields()
        tool = d.get("tool")
        if tool:
            self.tool_edit.setText(tool)
        self.extra_edit.setText(d.get("extra", "") or "")
        cmd = d.get("cmd")
        if cmd not in COMMANDS:
            cmd = self.cmd_combo.currentText()
        saved_action = d.get("action") if isinstance(d.get("action"), str) else ""
        self.cmd_combo.blockSignals(True)
        self.cmd_combo.setCurrentText(cmd)
        self.cmd_combo.blockSignals(False)
        # 先应用命令重新填充 action 列表，再恢复保存的 action，避免被重置为第一项
        self._apply_command(cmd, saved_action)

    def closeEvent(self, event):
        busy = self.proc and self.proc.state() != QProcess.ProcessState.NotRunning
        if busy:
            ret = QMessageBox.question(self, "确认退出", "任务正在运行，确定要退出吗？")
            if ret != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self._queue.clear()
            _stop_process_tree(self.proc, self._proc_group)
            self.proc.waitForFinished(1200)
            self._cleanup_proc()
        self._save_state()
        event.accept()


def main():
    app = QApplication(sys.argv)
    win = CrawlerWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()