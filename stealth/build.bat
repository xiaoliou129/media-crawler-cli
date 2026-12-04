@echo off
chcp 65001 >nul
rem 用 msys2 的 g++ 工具链编译 TLS 指纹客户端
setlocal

set "MSYS=C:\msys64\ucrt64"
if not exist "%MSYS%\bin\g++.exe" (
    echo [错误] 没找到 %MSYS%\bin\g++.exe
    echo 请先安装 msys2 并执行:
    echo   pacman -S mingw-w64-ucrt-x86_64-gcc mingw-w64-ucrt-x86_64-curl
    pause
    exit /b 1
)

cd /d "%~dp0"

echo [1/2] 编译 tls_client.exe ...
"%MSYS%\bin\g++.exe" -O2 -std=c++17 -Wall -Wextra ^
    tls_client.cpp -o tls_client.exe ^
    -I"%MSYS%\include" -L"%MSYS%\lib" ^
    -lcurl -lssl -lcrypto -lnghttp2 -lws2_32 -liphlpapi -lbcrypt ^
    -static-libgcc -static-libstdc++
if errorlevel 1 (
    echo [错误] 编译失败
    pause
    exit /b 1
)

echo [2/2] 完成: %~dp0tls_client.exe
echo.
echo 运行需要 %MSYS%\bin 在 PATH 中 (或把相关 DLL 复制到本目录), 例如:
echo   set PATH=%MSYS%\bin;%%PATH%%
echo   tls_client.exe https://tls.browserleaks.com/json
echo.
pause
