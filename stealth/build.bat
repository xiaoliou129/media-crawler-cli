@echo off
rem Build tls_client.exe with the msys2 g++ toolchain and bundle runtime DLLs.
rem Keeping this file ASCII-only avoids cmd.exe codepage issues with UTF-8 text.
setlocal

set "MSYS=C:\msys64\ucrt64"
if not exist "%MSYS%\bin\g++.exe" (
    echo [error] not found: %MSYS%\bin\g++.exe
    echo install with:
    echo   pacman -S mingw-w64-ucrt-x86_64-gcc mingw-w64-ucrt-x86_64-curl
    pause
    exit /b 1
)

cd /d "%~dp0"

echo [1/3] compiling tls_client.exe ...
"%MSYS%\bin\g++.exe" -O2 -std=c++17 -Wall -Wextra ^
    tls_client.cpp -o tls_client.exe ^
    -I"%MSYS%\include" -L"%MSYS%\lib" ^
    -lcurl -lssl -lcrypto ^
    -static-libgcc -static-libstdc++
if errorlevel 1 (
    echo [error] compile failed
    pause
    exit /b 1
)

echo [2/3] bundling runtime DLLs ...
set "PY="
where python >nul 2>nul
if not errorlevel 1 set "PY=python"
if not defined PY (
    where py >nul 2>nul
    if not errorlevel 1 set "PY=py -3"
)
if not defined PY if exist "C:\nexus\py\python.exe" set "PY=C:\nexus\py\python.exe"
if not defined PY (
    echo [warn] python not found, skip DLL bundling
    echo        add %MSYS%\bin to PATH before running tls_client.exe
    goto :done
)
%PY% bundle_dlls.py
if errorlevel 1 (
    echo [warn] DLL bundling failed, add %MSYS%\bin to PATH
) else (
    echo        DLLs copied next to tls_client.exe
)

:done
echo [3/3] done: %~dp0tls_client.exe
echo run directly, no PATH needed:
echo   tls_client.exe https://example.com/
echo.
pause
