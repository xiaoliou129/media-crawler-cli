@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ============================================
echo  CrawlerTool build (PyInstaller, one-file exe)
echo ============================================
echo.

set "MODE=%~1"
if "%MODE%"=="" set "MODE=all"

if /i "%MODE%"=="basic" goto check_env
if /i "%MODE%"=="full" goto check_env
if /i "%MODE%"=="all" goto check_env

echo [ERROR] Unknown argument: %MODE%
echo Usage: %~nx0 [all^|basic^|full]
echo   all    build basic and full exe (default)
echo   basic  basic exe without bundled ffmpeg / ffprobe / yt-dlp
echo   full   full exe with ffmpeg / ffprobe / yt-dlp from build_assets
echo.
pause
exit /b 1

:check_env
python -c "import PyInstaller" >nul 2>nul
if errorlevel 1 (
    echo [ERROR] PyInstaller not found, run: python -m pip install pyinstaller
    pause
    exit /b 1
)

python -c "import requests, bs4, tqdm, urllib3, PIL, yt_dlp, PyQt6" >nul 2>nul
if errorlevel 1 (
    echo [INFO] Installing requirements.txt ...
    python -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] Failed to install dependencies.
        pause
        exit /b 1
    )
    python -c "import requests, bs4, tqdm, urllib3, PIL, yt_dlp, PyQt6" >nul 2>nul
    if errorlevel 1 (
        echo [ERROR] Required dependencies still missing after install; check requirements.txt.
        pause
        exit /b 1
    )
)

python -c "import curl_cffi" >nul 2>nul
if errorlevel 1 (
    echo [INFO] Optional dependency curl_cffi not found; TLS stealth will use the bundled tls_client.exe fallback.
)

set "ASSETS_OK=1"
for %%F in (ffmpeg.exe ffprobe.exe yt-dlp.exe) do (
    if not exist "build_assets\%%F" set "ASSETS_OK=0"
)

if /i "%MODE%"=="full" if "%ASSETS_OK%"=="0" (
    echo [ERROR] Full build needs:
    echo         build_assets\ffmpeg.exe
    echo         build_assets\ffprobe.exe
    echo         build_assets\yt-dlp.exe
    echo.
    pause
    exit /b 1
)

if /i "%MODE%"=="all" if "%ASSETS_OK%"=="0" (
    echo [INFO] build_assets incomplete, building basic exe only.
    echo.
    set "MODE=basic"
)

if /i "%MODE%"=="basic" goto build_basic
if /i "%MODE%"=="full" goto build_full

:build_all

:build_basic
echo [1/2] Building basic exe (no bundled ffmpeg / yt-dlp) ...
set "CRAWLERTOOL_BUNDLE_ASSETS=0"
set "CRAWLERTOOL_EXE_NAME=CrawlerTool-basic"
if exist "build\basic" rmdir /s /q "build\basic"
python -m PyInstaller --noconfirm --clean --distpath dist --workpath build\basic CrawlerTool.spec
if errorlevel 1 goto build_failed
if /i "%MODE%"=="basic" goto done
echo.

:build_full
echo [2/2] Building full exe (bundled ffmpeg / ffprobe / yt-dlp) ...
set "CRAWLERTOOL_BUNDLE_ASSETS=1"
set "CRAWLERTOOL_EXE_NAME=CrawlerTool-full"
if exist "build\full" rmdir /s /q "build\full"
python -m PyInstaller --noconfirm --clean --distpath dist --workpath build\full CrawlerTool.spec
if errorlevel 1 goto build_failed
if /i "%MODE%"=="full" goto done

:done
echo.
echo ============================================
echo  Build complete
echo ============================================
if exist "dist\CrawlerTool-basic.exe" echo  Basic: dist\CrawlerTool-basic.exe
if exist "dist\CrawlerTool-full.exe"  echo  Full:  dist\CrawlerTool-full.exe
echo.
echo  Basic needs ffmpeg.exe / ffprobe.exe / yt-dlp.exe in the same folder or PATH.
echo  Full works out of the box.
echo.
pause
exit /b 0

:build_failed
echo.
echo [ERROR] Build failed, see messages above.
pause
exit /b 1
