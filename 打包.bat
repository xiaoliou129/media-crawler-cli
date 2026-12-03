@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ============================================
echo  CrawlerTool 打包 (PyInstaller, 单文件 exe)
echo ============================================
echo.

python -c "import PyInstaller" >nul 2>nul
if errorlevel 1 (
    echo [错误] 未安装 PyInstaller, 请先运行:
    echo        python -m pip install pyinstaller
    echo.
    pause
    exit /b 1
)

python -c "import requests, bs4, tqdm, urllib3" >nul 2>nul
if errorlevel 1 (
    echo [提示] 缺少运行依赖, 正在安装 requirements.txt ...
    python -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [错误] 依赖安装失败。
        pause
        exit /b 1
    )
)

echo [1/2] 清理旧的 build / dist ...
if exist build rmdir /s /q build
if exist dist rmdir /s /q dist

echo [2/2] 正在打包, 首次约需 1-3 分钟 ...
python -m PyInstaller --noconfirm --clean CrawlerTool.spec
if errorlevel 1 (
    echo.
    echo [失败] 打包失败, 请查看上面的错误信息。
    pause
    exit /b 1
)

echo.
echo ============================================
echo  打包完成: dist\CrawlerTool.exe
echo ============================================
echo  可选: 把 yt-dlp.exe 放到 exe 同目录即可支持 yt-dlp 站点。
echo        把 ffmpeg.exe / ffprobe.exe 放到同目录 (或 PATH) 即可处理视频。
echo.
pause
