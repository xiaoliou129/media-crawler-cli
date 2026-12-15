#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CrawlerTool PyQt6 图形外壳【增强完整版·修复优化】
- 全部常用参数做成UI控件，不再大量依赖手动输入附加参数
- 包装同目录 CrawlerTool.py
- 多行网址输入、队列执行、实时日志、配置持久化
依赖：pip install PyQt6
"""
import json
import os
import re
import shlex
import shutil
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

# -------------------------- 命令元数据，全部参数UI化 --------------------------
# 注意：choice 类型用 hint 以 "/" 分隔选项；选项中的空字符串表示“不使用该参数”，
# UI 上会显示为 "(不使用)"。
COMMANDS = {
    "auto": {
        "desc": "自动分析网址：文件 / 视频 / 图片 / 网页媒体",
        "fields": [
            Field("url", "网址", "url", None, "", "每行一个链接"),
            Field("out", "输出目录", "dir", "-o", "", "留空使用当前目录"),
            Field("dry_run", "只分析不下载", "check", "--dry-run", False, ""),
            Field("workers", "图片并发数", "number", "-n", 12, ""),
            Field("parts", "下载分块数", "number", "--parts", 8, ""),
            Field("keep_parts", "保留续传状态文件", "check", "--keep-parts", False, ""),
            Field("min_kb", "图片最小KB", "number", "--min-kb", 0, ""),
            Field("ext", "图片扩展名", "text", "--ext", "jpg,jpeg,png,gif,webp,bmp", ""),
            Field("limit", "媒体最大下载数", "number", "--limit", 0, "0=不限制"),
            Field("method", "视频策略", "choice", "--method", "auto", "auto/ffmpeg/yt-dlp"),
            Field("cookies_file", "Cookie文件", "file", "--cookies-file", "", "json/txt"),
            Field("cookies_from_browser", "从浏览器读取Cookie", "choice",
                  "--cookies-from-browser", "", "/edge/chrome/firefox/safari"),
            Field("name", "输出文件名", "text", "--name", "", "不含扩展名"),
            Field("audio_only", "仅下载音频", "check", "--audio-only", False, ""),
            Field("audio_format", "音频格式", "choice", "--audio-format", "mp3",
                  "mp3/m4a/opus/flac/wav/aac"),
            Field("audio_quality", "音频质量", "text", "--audio-quality", "0", ""),
            Field("playlist", "下载播放列表", "check", "--playlist", False, ""),
            Field("douyin_limit", "抖音主页下载上限", "number", "--douyin-limit", 0, "0全部"),
            Field("douyin_workers", "抖音并行数", "number", "--douyin-workers", 4, "并发下载线程"),
            Field("collection", "B站合集数量", "opt_number", "--collection", "", "留空=只下当前视频；0=全部；N=前N个"),
            Field("images_only", "仅处理图片", "check", "--images-only", False, ""),
            Field("videos_only", "仅处理视频", "check", "--videos-only", False, ""),
        ],
    },
    "file": {
        "desc": "多线程断点续传文件下载器",
        "fields": [
            Field("url", "文件网址", "url", None, "", ""),
            Field("out", "输出目录/文件", "dir", "-o", "", ""),
            Field("parts", "分块连接数", "number", "-n", 8, ""),
            Field("keep_parts", "保留续传状态", "check", "--keep-parts", False, ""),
            Field("cookies_file", "Cookie文件", "file", "--cookies-file", "", ""),
        ],
    },
    "images": {
        "desc": "批量下载网页 / 列表中的图片",
        "fields": [
            Field("url", "网页/本地txt/html", "url", None, "", ""),
            Field("out", "输出目录", "dir", "-o", "images", ""),
            Field("workers", "并发数", "number", "-n", 12, ""),
            Field("ext", "图片扩展名", "text", "--ext", "jpg,jpeg,png,gif,webp,bmp", ""),
            Field("min_kb", "图片最小KB", "number", "--min-kb", 0, ""),
            Field("cookies_file", "Cookie文件", "file", "--cookies-file", "", ""),
        ],
    },
    "video": {
        "desc": "视频 / 音频下载与处理",
        "actions": ["download", "merge", "convert", "audio", "info"],
        "fields": [
            Field("url", "网址/本地文件", "url", None, "", "merge多行填本地文件路径"),
            Field("out", "输出目录/文件", "save", "-o", "", ""),
            Field("name", "输出文件名", "text", "--name", "", ""),
            Field("method", "下载方式", "choice", "--method", "ffmpeg", "ffmpeg/yt-dlp"),
            Field("cookies_file", "Cookie文件", "file", "--cookies-file", "", ""),
            Field("cookies_from_browser", "浏览器读取Cookie", "choice",
                  "--cookies-from-browser", "", "/edge/chrome/firefox/safari"),
            Field("format", "yt-dlp格式筛选", "text", "--format", "", ""),
            Field("container", "输出容器", "text", "--container", "mp4", ""),
            Field("audio_only", "仅音频", "check", "--audio-only", False, ""),
            Field("audio_format", "音频格式", "choice", "--audio-format", "mp3",
                  "mp3/m4a/opus/flac/wav/aac"),
            Field("codec", "视频编码", "text", "--codec", "copy", ""),
            Field("crf", "CRF质量", "number", "--crf", 23, ""),
            Field("width", "缩放宽度", "number", "--width", 0, "0不缩放"),
            Field("height", "缩放高度", "number", "--height", 0, "0不缩放"),
            Field("aac_adtstoasc", "AAC修复(m3u8)", "check", "--aac-adtstoasc", False, ""),
            Field("reencode", "重新编码(merge)", "check", "--reencode", False, ""),
            Field("fps", "帧率(convert)", "number", "--fps", 0, "0不修改"),
            Field("no_audio", "去除音频(convert)", "check", "--no-audio", False, ""),
            Field("bitrate", "音频码率(audio)", "text", "--bitrate", "192k", ""),
        ],
    },
    "music": {
        "desc": "下载音乐：单曲 / 专辑 / 播放列表",
        "fields": [
            Field("url", "音乐网址", "url", None, "", ""),
            Field("out", "输出目录", "dir", "-o", "music", ""),
            Field("audio_format", "音频格式", "choice", "--audio-format", "mp3",
                  "mp3/m4a/opus/flac/wav/aac"),
            Field("quality", "音频质量", "text", "--quality", "0", ""),
            Field("playlist", "下载播放列表", "check", "--playlist", False, ""),
            Field("name", "文件名/专辑目录名", "text", "--name", "", ""),
            Field("source_format", "yt-dlp源格式", "text", "--source-format", "", ""),
            Field("no_metadata", "不写入标签", "check", "--no-metadata", False, ""),
            Field("no_cover", "不嵌入封面", "check", "--no-cover", False, ""),
            Field("write_cover", "保存封面图片", "check", "--write-cover", False, ""),
            Field("archive", "归档文件路径", "file", "--archive", "", ""),
            Field("no_preview_check", "关闭试听片段检测", "check", "--no-preview-check", False, ""),
            Field("cookies_file", "Cookie文件", "file", "--cookies-file", "", ""),
            Field("cookies_from_browser", "浏览器读取Cookie", "choice",
                  "--cookies-from-browser", "", "/edge/chrome/firefox/safari"),
        ],
    },
    "wasm": {
        "desc": "通用 WASM：发现模块 / 解析导出 / 调用签名函数",
        "actions": ["inspect", "run", "discover"],
        "fields": [
            Field("url", "模块 / 网页 / HTML", "url", None, "",
                  "本地 .wasm、http(s) 链接；discover 填网页"),
            Field("export_name", "导出函数名", "text", "--export", "", "run 必填"),
            Field("data", "文本输入", "text", "--data", "", "按 UTF-8 传入"),
            Field("data_hex", "十六进制输入", "text", "--data-hex", "", "如 616263"),
            Field("data_file", "二进制输入文件", "file", "--data-file", "", ""),
            Field("args", "参数模式", "text", "--args", "bytes",
                  "bytes / none / i32:ptr,len,..."),
            Field("ret", "返回模式", "text", "--ret", "cstr",
                  "cstr / i32 / i64 / void / cstr_len:x / fixed:addr:len"),
            Field("malloc_export", "malloc 导出名", "text", "--malloc", "", ""),
            Field("input_ptr", "输入地址", "text", "--ptr", "", "留空自动，如 0x1000"),
            Field("init", "初始化导出", "text", "--init", "", "逗号分隔，如 __wasm_call_ctors"),
            Field("exec_timeout", "执行超时秒", "number", "--exec-timeout", 20, ""),
            Field("describe", "解析每个模块", "check", "--describe", False, "discover 用"),
        ],
    },
    "config": {
        "desc": "查看 / 设置 ffmpeg 工具路径",
        "fields": [
            Field("ffmpeg", "ffmpeg路径", "file", "--ffmpeg", "", ""),
            Field("ffprobe", "ffprobe路径", "file", "--ffprobe", "", ""),
            Field("ffplay", "ffplay路径", "file", "--ffplay", "", ""),
            Field("autodetect", "自动检测ffmpeg", "check", "--autodetect", False, ""),
        ],
    },
    "deps": {
        "desc": "检查第三方库是否齐全（只检查）",
        "fields": [],
    },
}

# 公共网络高级参数，所有下载命令共用
NET_FIELDS = [
    Field("proxy", "代理地址", "text", "--proxy", "", "http://127.0.0.1:7890"),
    Field("timeout", "超时秒数", "number", "--timeout", 30, ""),
    Field("retries", "重试次数", "number", "--retries", 3, ""),
    Field("ua", "User-Agent", "text", "--ua", "", "留空使用内置UA"),
    Field("speed_limit", "下载限速", "text", "--speed-limit", "", "2M / 500K"),
    Field("cookie", "Cookie字符串", "text", "--cookie", "", "name=value; ..."),
    Field("header", "自定义请求头", "text", "-H", "", "如 Referer: https://x.com"),
    Field("stealth", "TLS指纹后端", "choice", "--stealth", "", "/auto/curl_cffi/exe/off"),
    Field("stealth_js", "无头浏览器反检测JS", "check", "--stealth-js", False, "实验性, 可能影响渲染"),
    Field("browser_visible", "显示浏览器窗口", "check", "--browser-visible", False, "手动过安全验证用"),
    Field("browser_profile", "浏览器配置目录", "dir", "--browser-profile", "", "留空用默认目录"),
    Field("fingerprint", "设备指纹", "choice", "--fingerprint", "", "/auto/windows/macos/linux/off"),
]


def python_exe() -> str:
    if getattr(sys, "frozen", False):
        for name in ("python", "python3"):
            p = shutil.which(name)
            if p:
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
        self.proc = None
        self._queue = []
        self._total = 0
        self._index = 0
        self._build_ui()
        self._load_state()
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
        self.action_combo.addItems(["download", "merge", "convert", "audio", "info"])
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

    def _on_cmd_changed(self, sub: str):
        if self.current_sub:
            self.cache[self.current_sub] = self._collect_values()
        self.current_sub = sub
        info = COMMANDS[sub]
        self.desc_label.setText(info["desc"])
        show_action = bool(info.get("actions"))
        if show_action:
            self.action_combo.clear()
            self.action_combo.addItems(info["actions"])
        self.action_label.setVisible(show_action)
        self.action_combo.setVisible(show_action)
        self._rebuild_params(sub)

    def _rebuild_params(self, sub: str):
        while self.param_layout.count():
            item = self.param_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
        self.field_widgets.clear()
        info = COMMANDS[sub]
        saved = self.cache.get(sub, {})
        grid_row = 0
        col = 0
        for f in info["fields"]:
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
        info = COMMANDS[self.current_sub]
        for f in info["fields"]:
            w = self.field_widgets.get(f.key)
            if w is None:
                continue
            if f.kind == "check":
                vals[f.key] = w.isChecked()
            elif f.kind == "choice":
                data = w.currentData()
                vals[f.key] = "" if data is None else str(data)
            elif f.kind == "number":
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
            elif f.kind == "number":
                vals[f.key] = w.value()
            else:
                vals[f.key] = w.text().strip()
        return vals

    def _build_task_list(self):
        tool = self.tool_edit.text().strip() or DEFAULT_TOOL
        sub = self.cmd_combo.currentText()
        action = self.action_combo.currentText() if sub in ("video", "wasm") else ""
        url_w = self.field_widgets.get("url")
        entries = []
        if isinstance(url_w, MultiUrlEdit):
            url_w.clean_now()
            entries = url_w.entries()
        values = self._collect_values()
        net_vals = self._collect_net_values()
        values.pop("url", None)
        info = COMMANDS[sub]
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
            if sub in ("video", "wasm"):
                args.append(action)
            pos = list(positional_items)
            opts = []

            for f in info["fields"]:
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

            for nf in NET_FIELDS:
                nv = net_vals.get(nf.key)
                if nf.kind == "check":
                    if bool(nv):
                        opts.append(nf.flag)
                    continue
                if nv is None or nv == "":
                    continue
                if nf.kind == "number" and int(nv) == int(nf.default):
                    continue
                opts.extend([nf.flag, str(nv)])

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
        need_input = any(f.kind == "url" for f in info["fields"])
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
            self.proc.kill()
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
        w = self.field_widgets.get("out")
        out = w.text().strip() if hasattr(w, "text") else ""
        if not out:
            out = os.getcwd()
        try:
            os.makedirs(out, exist_ok=True)
            if os.name == "nt":
                os.startfile(out)
            elif sys.platform == "darwin":
                os.system(f'open "{out}"')
            else:
                os.system(f'xdg-open "{out}"')
        except Exception as e:
            QMessageBox.warning(self, "打开失败", str(e))

    def _save_state(self):
        if self.current_sub:
            self.cache[self.current_sub] = self._collect_values()
        self.net_cache = self._collect_net_values()
        payload = {
            "tool": self.tool_edit.text(),
            "cmd": self.cmd_combo.currentText(),
            "action": self.action_combo.currentText(),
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
            self.cache = d["fields"]
        if isinstance(d.get("net"), dict):
            self.net_cache = d["net"]
            self._build_net_fields()
        tool = d.get("tool")
        if tool:
            self.tool_edit.setText(tool)
        action = d.get("action")
        if action:
            self.action_combo.setCurrentText(action)
        self.extra_edit.setText(d.get("extra", ""))
        cmd = d.get("cmd")
        if cmd in COMMANDS:
            self.cmd_combo.setCurrentText(cmd)

    def closeEvent(self, event):
        busy = self.proc and self.proc.state() != QProcess.ProcessState.NotRunning
        if busy:
            ret = QMessageBox.question(self, "确认退出", "任务正在运行，确定要退出吗？")
            if ret != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self._queue.clear()
            self.proc.kill()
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