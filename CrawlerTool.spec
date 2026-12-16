# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置: 生成单文件控制台程序。

用法:
    python -m PyInstaller --noconfirm --clean CrawlerTool.spec

可用环境变量 (打包.bat 会自动设置):
    CRAWLERTOOL_BUNDLE_ASSETS=0|1
        0 = 基础版, 不打包 ffmpeg / ffprobe / yt-dlp
        1 = 全依赖版, 打包 build_assets/ 下的 ffmpeg / ffprobe / yt-dlp
        未设置 = auto, build_assets 里有就打包 (兼容旧行为)
    CRAWLERTOOL_EXE_NAME=名称
        输出 exe 文件名, 默认 CrawlerTool

说明:
- 单文件 exe 内已包含 Python 依赖、stealth 组件、tls_client.exe 及其 DLL、
  CA 证书; 全依赖版还包含 build_assets/ 下的 ffmpeg.exe / ffprobe.exe /
  yt-dlp.exe。运行时由 PyInstaller 解压到临时目录 (_MEIPASS),
  主程序通过 core.BUNDLE_DIR 自动找到它们, 无需另外安装。
- build_assets 里的文件体积较大, 不进 git; 发布前放到该目录即可。
"""

import os
from pathlib import Path

ROOT = Path(SPECPATH)
STEALTH = ROOT / "stealth"
CRAWLER = ROOT / "crawler"
ASSETS = ROOT / "build_assets"

datas = []
for name in ("stealth.js", "tls_fetch.py", "profiles.py", "browser.py", "fingerprint.py", "ca-bundle.crt"):
    path = STEALTH / name
    if path.is_file():
        datas.append((str(path), "stealth"))
# Chromium 150 Public Suffix List 数据 (SchemefulSite / same_site 使用)
psl_data = CRAWLER / "effective_tld_names.dat"
if psl_data.is_file():
    datas.append((str(psl_data), "crawler"))

binaries = []
for path in sorted(STEALTH.glob("*.dll")):
    binaries.append((str(path), "stealth"))
tls_exe = STEALTH / "tls_client.exe"
if tls_exe.is_file():
    binaries.append((str(tls_exe), "stealth"))

# 原生加速模块 (native/build.bat 产物, 存在才会打入)
native_exe = ROOT / "native" / "fastmedia.exe"
if native_exe.is_file():
    binaries.append((str(native_exe), "native"))
wasm_exe = ROOT / "native" / "wasmrun.exe"
if wasm_exe.is_file():
    binaries.append((str(wasm_exe), "native"))

# 外部可执行依赖 (静态 ffmpeg / yt-dlp), 打进 _MEIPASS 根目录。
# 基础版通过 CRAWLERTOOL_BUNDLE_ASSETS=0 跳过, 由用户自行放到 exe 同目录或 PATH。
_bundle_env = os.environ.get("CRAWLERTOOL_BUNDLE_ASSETS", "auto").strip().lower()
_bundle_assets = _bundle_env not in ("0", "false", "no", "basic", "off")
if _bundle_assets:
    for name in ("ffmpeg.exe", "ffprobe.exe", "yt-dlp.exe"):
        path = ASSETS / name
        if path.is_file():
            binaries.append((str(path), "."))

_exe_name = os.environ.get("CRAWLERTOOL_EXE_NAME", "CrawlerTool").strip() or "CrawlerTool"

hiddenimports = []
try:  # requests 的可选加速模块, 有就带上
    import charset_normalizer.md__mypyc  # noqa: F401

    hiddenimports.append("charset_normalizer.md__mypyc")
except Exception:  # noqa: BLE001
    pass

a = Analysis(
    ["CrawlerTool.py"],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "PyQt5",
        "PyQt6",
        "PySide2",
        "PySide6",
        "pytest",
        "numpy",
        "pandas",
        "matplotlib",
        "PIL",
        "lxml",
        "IPython",
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name=_exe_name,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
