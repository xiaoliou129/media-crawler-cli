@echo off
rem Build fastmedia.exe with the msys2 g++ toolchain.
rem The binary is fully static, so no DLL bundling is needed.
rem Keeping this file ASCII-only avoids cmd.exe codepage issues with UTF-8 text.
setlocal

set "MSYS=C:\msys64\ucrt64"
if not exist "%MSYS%\bin\g++.exe" (
    echo [error] not found: %MSYS%\bin\g++.exe
    echo install with:
    echo   pacman -S mingw-w64-ucrt-x86_64-gcc
    pause
    exit /b 1
)

cd /d "%~dp0"

echo [1/2] compiling fastmedia.exe ...
"%MSYS%\bin\g++.exe" -O2 -std=c++17 -Wall -Wextra ^
    -static -static-libgcc -static-libstdc++ ^
    fastmedia.cpp -o fastmedia.exe
if errorlevel 1 (
    echo [error] compile failed
    pause
    exit /b 1
)

echo [2/2] done: %~dp0fastmedia.exe
echo fully static, no DLLs required
echo.
pause
