#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
CrawlerTool PyQt6 图形外壳（多网址版）
- 包装同目录 CrawlerTool.py 内核
- 网址区为多行大输入框：粘贴 / 拖放 / 失焦 / Ctrl+Enter / 右键 / 按钮 均可自动提取
- 支持一次提取多个网址，逐个排队执行（video merge 则合并为一次调用）
- 依赖：pip install PyQt6
"""

import json
import os
import re
import shlex
import sys
from collections import namedtuple

from PyQt6.QtCore import Qt, pyqtSignal, QProcess, QProcessEnvironment
from PyQt6.QtGui import QTextCursor
from PyQt6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QComboBox, QCheckBox, QSpinBox,
    QGroupBox, QGridLayout, QPlainTextEdit, QFileDialog, QMessageBox,
)

APP_TITLE = "CrawlerTool 图形外壳 (Qt6 · 多网址)"
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_TOOL = os.path.join(HERE, "CrawlerTool.py")
STATE_FILE = os.path.join(HERE, ".crawler_gui_state.json")

# URL 正则：排除中文标点 / 括号 / 引号
URL_RE = re.compile(
    r'https?://[^\s<>"\'`()\[\]{}（）【】「」『』《》，。；;、]+',
    re.IGNORECASE,
)
TAIL_PUNCT = ".,;:!?)]}>\'\""


def extract_urls(text: str):
    """提取 http(s) URL，去重且保持顺序。"""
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
    """按行解析为条目列表：
    - 含 URL 的行 -> 拆出 URL（每行可多个）
    - 无 URL 的非空行 -> 原样保留（兼容 video merge 的本地文件路径）
    """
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

COMMANDS = {
    "auto": {
        "desc": "自动分析网址：文件 / 视频 / 图片 / 网页媒体",
        "fields": [
            Field("url", "网址", "url", None, "", "http(s)://..."),
            Field("out", "输出目录", "dir", "-o", "", "留空=当前目录"),
            Field("dry_run", "只分析不下载", "check", "--dry-run", False, ""),
            Field("cookies_file", "Cookie 文件", "file", "--cookies-file", "", "浏览器导出 json/txt"),
        ],
    },
    "file": {
        "desc": "多线程断点续传文件下载器",
        "fields": [
            Field("url", "文件网址", "url", None, "", ""),
            Field("out", "输出目录", "dir", "-o", "", ""),
            Field("threads", "线程数", "number", "-n", "8", ""),
            Field("speed_limit", "限速", "text", "--speed-limit", "", "如 2M"),
        ],
    },
    "images": {
        "desc": "批量下载网页 / 列表中的图片",
        "fields": [
            Field("url", "网址", "url", None, "", ""),
            Field("out", "输出目录", "dir", "-o", "", ""),
            Field("threads", "线程数", "number", "-n", "12", ""),
            Field("cookies_file", "Cookie 文件", "file", "--cookies-file", "", ""),
        ],
    },
    "video": {
        "desc": "视频 / 音频下载与处理（依赖桌面 ffmpeg）",
        "actions": ["download", "merge", "info"],
        "fields": [
            Field("url", "网址 / 文件", "url", None, "", "merge 时可多行多个文件"),
            Field("out", "输出目录 / 文件", "save", "-o", "", ""),
            Field("name", "输出文件名", "text", "--name", "", "不含扩展名"),
            Field("audio_only", "仅音频", "check", "--audio-only", False, ""),
            Field("audio_format", "音频格式", "choice", "--audio-format", "mp3", "mp3/m4a/wav/flac"),
            Field("reencode", "重新编码", "check", "--reencode", False, "merge 时用"),
            Field("cookies_file", "Cookie 文件", "file", "--cookies-file", "", ""),
        ],
    },
    "music": {
        "desc": "下载音乐：单曲 / 专辑 / 播放列表（yt-dlp + ffmpeg）",
        "fields": [
            Field("url", "网址", "url", None, "", ""),
            Field("out", "输出目录", "dir", "-o", "", ""),
            Field("playlist", "整个播放列表", "check", "--playlist", False, ""),
            Field("cookies_file", "Cookie 文件", "file", "--cookies-file", "", ""),
        ],
    },
    "config": {
        "desc": "查看 / 设置 ffmpeg 工具路径",
        "fields": [
            Field("autodetect", "自动检测 ffmpeg", "check", "--autodetect", False, ""),
        ],
    },
    "deps": {
        "desc": "检查第三方库是否齐全（只检查）",
        "fields": [],
    },
}


def python_exe() -> str:
    if getattr(sys, "frozen", False):
        return "python"
    exe = sys.executable or "python"
    if os.name == "nt" and exe.lower().endswith("pythonw.exe"):
        exe = exe[: -len("pythonw.exe")] + "python.exe"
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


# ============================================================
# 多行网址编辑框（核心编辑控件）
# ============================================================
class UrlTextEdit(QPlainTextEdit):
    clipboardRequested = pyqtSignal()
    cleanRequested = pyqtSignal()
    focusLost = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setTabChangesFocus(True)
        self.setPlaceholderText(
            "每行一个网址；也可直接粘贴整段含多个链接的文本，自动提取为多行\n"
            "（Ctrl+Enter 清洗；右键可提取/清洗）"
        )

    # 粘贴：只要含 URL，就替换为提取出的 URL 列表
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
        act_clip.triggered.connect(lambda _=False: self.clipboardRequested.emit())
        act_clean = menu.addAction("✨ 清洗为每行一个条目")
        act_clean.triggered.connect(lambda _=False: self.cleanRequested.emit())
        text = self.toPlainText().strip()
        if text:
            act_copy = menu.addAction("📋 复制全部条目")
            act_copy.triggered.connect(
                lambda _=False: QApplication.clipboard().setText(
                    "\n".join(parse_entries(text))
                )
            )
        menu.exec(event.globalPos())


# ============================================================
# 多网址组件（编辑框 + 计数 + 快捷按钮）
# ============================================================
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

    # ---------- 数据接口 ----------
    def entries(self):
        return parse_entries(self.edit.toPlainText())

    def urls(self):
        return extract_urls(self.edit.toPlainText())

    def joined(self):
        return " ".join(self.entries())

    def text(self):
        return self.edit.toPlainText()

    def setText(self, text):
        self.edit.setPlainText(text or "")

    # ---------- 操作 ----------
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
        elif text.strip() and not self.text().strip():
            self.edit.setPlainText(text.strip())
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


# ============================================================
# 主窗口
# ============================================================
class CrawlerWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        self.resize(1000, 900)

        self.cache = {}
        self.field_widgets = {}
        self.current_sub = None
        self.proc = None
        self._queue = []
        self._total = 0
        self._index = 0

        self._build_ui()
        self._load_state()
        self._on_cmd_changed(self.cmd_combo.currentText())

    # ---------------- 界面 ----------------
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

        # 功能行
        row = QHBoxLayout()
        row.addWidget(QLabel("功能："))
        self.cmd_combo = QComboBox()
        self.cmd_combo.addItems(list(COMMANDS.keys()))
        self.cmd_combo.currentTextChanged.connect(self._on_cmd_changed)
        row.addWidget(self.cmd_combo)

        self.action_label = QLabel("子命令：")
        row.addWidget(self.action_label)
        self.action_combo = QComboBox()
        self.action_combo.addItems(["download", "merge", "info"])
        row.addWidget(self.action_combo)
        self.action_label.hide()
        self.action_combo.hide()

        self.desc_label = QLabel()
        self.desc_label.setStyleSheet("color: #666;")
        row.addWidget(self.desc_label)
        row.addStretch()
        root.addLayout(row)

        # 参数区
        self.param_group = QGroupBox("参数")
        self.param_layout = QGridLayout(self.param_group)
        root.addWidget(self.param_group)

        # 附加参数
        extra = QHBoxLayout()
        extra.addWidget(QLabel("附加参数："))
        self.extra_edit = QLineEdit()
        self.extra_edit.setPlaceholderText("原样追加，如 --debug --wait")
        extra.addWidget(self.extra_edit, 1)
        root.addLayout(extra)

        # 按钮行
        btns = QHBoxLayout()
        self.run_btn = QPushButton("▶ 运行")
        self.run_btn.clicked.connect(self.run)
        self.stop_btn = QPushButton("■ 停止")
        self.stop_btn.clicked.connect(self.stop)
        self.stop_btn.setEnabled(False)
        self.paste_btn = QPushButton("📋 从剪贴板提取网址")
        self.paste_btn.clicked.connect(self.paste_clipboard_url)
        clear_btn = QPushButton("清空日志")
        clear_btn.clicked.connect(self.clear_log)
        open_btn = QPushButton("打开输出目录")
        open_btn.clicked.connect(self.open_out)

        btns.addWidget(self.run_btn)
        btns.addWidget(self.stop_btn)
        btns.addWidget(self.paste_btn)
        btns.addWidget(clear_btn)
        btns.addWidget(open_btn)
        btns.addStretch()
        self.status_label = QLabel("空闲")
        btns.addWidget(self.status_label)
        root.addLayout(btns)

        # 日志
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setStyleSheet(
            "font-family: Consolas, 'Courier New', monospace; font-size: 9pt;"
        )
        root.addWidget(self.log_view, 1)

    # ---------------- 参数动态重建 ----------------
    def _on_cmd_changed(self, sub: str):
        if self.current_sub:
            self.cache[self.current_sub] = self._collect_values()
        self.current_sub = sub
        info = COMMANDS[sub]
        self.desc_label.setText(info["desc"])

        show_action = "actions" in info
        self.action_label.setVisible(show_action)
        self.action_combo.setVisible(show_action)

        self._rebuild_params(sub)

    def _make_cell(self, f, saved):
        cell = QWidget()
        h = QHBoxLayout(cell)
        h.setContentsMargins(0, 0, 0, 0)
        h.addWidget(QLabel(f.label + "："))

        if f.kind == "check":
            w = QCheckBox()
            if f.key in saved:
                w.setChecked(bool(saved[f.key]))
            elif f.default is not None:
                w.setChecked(bool(f.default))
            h.addWidget(w)
            h.addStretch()
        elif f.kind == "choice":
            w = QComboBox()
            w.addItems((f.hint or "mp3").split("/"))
            val = str(saved.get(f.key, f.default or ""))
            if val:
                w.setCurrentText(val)
            h.addWidget(w)
            h.addStretch()
        elif f.kind == "number":
            w = QSpinBox()
            w.setRange(1, 999)
            try:
                w.setValue(int(saved.get(f.key, f.default or 1)))
            except (ValueError, TypeError):
                w.setValue(1)
            h.addWidget(w)
            h.addStretch()
        elif f.kind in ("file", "dir", "save"):
            w = QLineEdit()
            if f.key in saved:
                w.setText(str(saved[f.key]))
            w.setPlaceholderText(f.hint or "")
            h.addWidget(w, 1)
            pbtn = QPushButton("…")
            pbtn.setFixedWidth(30)
            pbtn.clicked.connect(
                lambda _=False, v=w, k=f.kind: self._pick_path(v, k)
            )
            h.addWidget(pbtn)
        else:  # text
            w = QLineEdit()
            if f.key in saved:
                w.setText(str(saved[f.key]))
            w.setPlaceholderText(f.hint or "")
            h.addWidget(w, 1)
        return cell, w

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
                v.setSpacing(2)
                v.addWidget(QLabel(f.label + "："))
                w = MultiUrlEdit()
                if f.key in saved:
                    w.setText(str(saved[f.key]))
                v.addWidget(w)
                self.param_layout.addWidget(cell, grid_row, 0, 1, 2)
                self.field_widgets[f.key] = w
                grid_row += 1
                continue

            cell, w = self._make_cell(f, saved)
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
        for f in COMMANDS[self.current_sub]["fields"]:
            w = self.field_widgets.get(f.key)
            if w is None:
                continue
            if f.kind == "check":
                vals[f.key] = w.isChecked()
            elif f.kind == "choice":
                vals[f.key] = w.currentText()
            elif f.kind == "number":
                vals[f.key] = w.value()
            elif f.kind == "url" and isinstance(w, MultiUrlEdit):
                vals[f.key] = w.text()
            else:
                vals[f.key] = w.text().strip()
        return vals

    # ---------------- 任务列表 ----------------
    def _build_task_list(self):
        """返回要执行的任务（每个任务为完整参数列表）。
        - video merge: 所有条目合并为一次调用
        - 其他命令: 每个条目一次调用（多网址排队）
        """
        tool = self.tool_edit.text().strip() or DEFAULT_TOOL
        sub = self.cmd_combo.currentText()
        action = self.action_combo.currentText() if sub == "video" else ""

        url_w = self.field_widgets.get("url")
        entries = []
        if isinstance(url_w, MultiUrlEdit):
            url_w.clean_now()
            entries = url_w.entries()

        values = self._collect_values()
        values.pop("url", None)

        bulk = (sub == "video" and action == "merge")

        def make_args(url_value):
            args = [tool, sub]
            if sub == "video":
                args.append(action)

            positional, options = [], []
            if url_value:
                if bulk:
                    positional.extend(split_args(url_value))
                else:
                    positional.append(url_value)

            for f in COMMANDS[sub]["fields"]:
                if f.key == "url":
                    continue
                val = values.get(f.key)
                if val is None:
                    continue
                if f.kind == "check":
                    if val and f.flag:
                        options.append(f.flag)
                    continue
                if val == "":
                    continue
                val = str(val)
                if f.kind == "choice" and f.default is not None and val == str(f.default):
                    continue
                options.extend([f.flag, val])

            args += positional + options
            args += split_args(self.extra_edit.text())
            return args

        if bulk:
            return [make_args(" ".join(entries))]
        if entries:
            return [make_args(e) for e in entries]
        return [make_args(None)]

    # ---------------- 运行 / 停止 ----------------
    def run(self):
        if self.proc is not None and self.proc.state() != QProcess.ProcessState.NotRunning:
            return
        tool = self.tool_edit.text().strip() or DEFAULT_TOOL
        if not os.path.isfile(tool):
            QMessageBox.critical(self, "找不到内核", f"找不到 CrawlerTool.py：\n{tool}")
            return

        tasks = self._build_task_list()
        self._queue = list(tasks)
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
        self.append_log("\n" + "=" * 72)
        self.append_log(prefix + "$ " + " ".join([python_exe()] + args))
        self.status_label.setText(
            f"运行中 ({self._index}/{self._total})" if self._total > 1 else "运行中…"
        )

        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.proc.setWorkingDirectory(os.getcwd())

        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8")
        env.insert("PYTHONUNBUFFERED", "1")
        self.proc.setProcessEnvironment(env)

        self.proc.readyReadStandardOutput.connect(self._on_output)
        self.proc.finished.connect(self._on_finished)
        self.proc.errorOccurred.connect(self._on_error)

        self.proc.start(python_exe(), args)
        if not self.proc.waitForStarted(3000):
            self.append_log("[启动失败] 无法启动 Python 子进程")
            self.proc = None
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

    def _on_finished(self, exit_code, _exit_status):
        self.append_log(f"\n[进程结束] 退出码: {exit_code}")
        self.proc = None
        if self._queue:
            self._launch_next()
            return
        self.run_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.status_label.setText(
            "空闲" if exit_code == 0 else f"结束（退出码 {exit_code}）"
        )

    def _on_error(self, err):
        self.append_log(f"\n[进程错误] {err}")

    # ---------------- 小工具 ----------------
    def _pick_tool(self):
        p, _ = QFileDialog.getOpenFileName(
            self, "选择 CrawlerTool.py", HERE,
            "Python 文件 (*.py);;所有文件 (*.*)",
        )
        if p:
            self.tool_edit.setText(p)

    def _pick_path(self, edit: QLineEdit, kind: str):
        if kind == "dir":
            p = QFileDialog.getExistingDirectory(self, "选择目录")
        elif kind == "save":
            p, _ = QFileDialog.getSaveFileName(self, "选择输出文件")
        else:
            p, _ = QFileDialog.getOpenFileName(self, "选择文件")
        if p:
            edit.setText(p)

    def paste_clipboard_url(self):
        w = self.field_widgets.get("url")
        if not isinstance(w, MultiUrlEdit):
            self.status_label.setText("当前功能没有网址字段")
            return
        before = w.text().strip()
        w.extract_from_clipboard()
        after = w.text().strip()
        if before == after:
            self.status_label.setText("剪贴板中没有可用网址")
        else:
            n = len(w.urls())
            self.status_label.setText(f"已提取 {n} 个网址")

    def append_log(self, text: str, newline: bool = True):
        cursor = self.log_view.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        suffix = "\n" if newline and not text.endswith("\n") else ""
        cursor.insertText(text + suffix)
        self.log_view.setTextCursor(cursor)
        self.log_view.ensureCursorVisible()
        doc = self.log_view.document()
        if doc.blockCount() > 20000:
            cursor = self.log_view.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.Start)
            for _ in range(2000):
                cursor.movePosition(
                    QTextCursor.MoveOperation.Down,
                    QTextCursor.MoveMode.KeepAnchor,
                )
            cursor.removeSelectedText()

    def clear_log(self):
        self.log_view.clear()

    def open_out(self):
        w = self.field_widgets.get("out")
        out = w.text().strip() if isinstance(w, QLineEdit) else ""
        if not out:
            out = os.getcwd()
        try:
            if not os.path.exists(out):
                os.makedirs(out, exist_ok=True)
            if os.name == "nt":
                os.startfile(out)
            elif sys.platform == "darwin":
                os.system(f'open "{out}"')
            else:
                os.system(f'xdg-open "{out}"')
        except Exception as e:
            QMessageBox.warning(self, "打开失败", str(e))

    # ---------------- 状态持久化 ----------------
    def _save_state(self):
        if self.current_sub:
            self.cache[self.current_sub] = self._collect_values()
        data = {
            "tool": self.tool_edit.text(),
            "cmd": self.cmd_combo.currentText(),
            "action": self.action_combo.currentText(),
            "extra": self.extra_edit.text(),
            "fields": self.cache,
        }
        try:
            with open(STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _load_state(self):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return
        if isinstance(data.get("fields"), dict):
            self.cache = data["fields"]
        if data.get("tool"):
            self.tool_edit.setText(data["tool"])
        if data.get("action"):
            self.action_combo.setCurrentText(data["action"])
        self.extra_edit.setText(data.get("extra", ""))
        if data.get("cmd") in COMMANDS:
            self.cmd_combo.setCurrentText(data["cmd"])

    def closeEvent(self, event):
        busy = self.proc and self.proc.state() != QProcess.ProcessState.NotRunning
        if busy:
            ret = QMessageBox.question(self, "确认退出", "任务仍在运行，确定退出？")
            if ret != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self._queue.clear()
            self.proc.kill()
            self.proc.waitForFinished(1000)
        self._save_state()
        event.accept()


def main():
    app = QApplication(sys.argv)
    win = CrawlerWindow()
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()