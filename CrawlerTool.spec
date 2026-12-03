# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置: 生成单文件控制台程序 dist/CrawlerTool.exe

用法:
    python -m PyInstaller --noconfirm --clean CrawlerTool.spec
或直接双击 打包.bat

说明:
- 只打包 CrawlerTool.py 本体和 Python 依赖, 不打 yt-dlp / ffmpeg;
  需要时把 yt-dlp.exe、ffmpeg.exe 放到 CrawlerTool.exe 同目录即可。
- 配置文件和 ffmpeg 路径记录保存在 exe 同目录的 crawler_tool_config.json。
"""

hiddenimports = []
try:  # requests 的可选加速模块, 有就带上
    import charset_normalizer.md__mypyc  # noqa: F401

    hiddenimports.append("charset_normalizer.md__mypyc")
except Exception:  # noqa: BLE001
    pass

a = Analysis(
    ["CrawlerTool.py"],
    pathex=[],
    binaries=[],
    datas=[],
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
    name="CrawlerTool",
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
