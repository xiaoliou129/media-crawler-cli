@echo off
rem Build wasmrun.exe: a generic WebAssembly runner (wasm3 + C++ wrapper).
rem The binary is fully static; wasm3 is vendored under third_party\wasm3.
rem Keeping this file ASCII-only avoids cmd.exe codepage issues with UTF-8 text.
setlocal

set "MSYS=C:\msys64\ucrt64"
if not exist "%MSYS%\bin\gcc.exe" (
    echo [error] not found: %MSYS%\bin\gcc.exe
    echo install with:
    echo   pacman -S mingw-w64-ucrt-x86_64-gcc
    pause
    exit /b 1
)
if not exist "%MSYS%\bin\g++.exe" (
    echo [error] not found: %MSYS%\bin\g++.exe
    echo install with:
    echo   pacman -S mingw-w64-ucrt-x86_64-gcc
    pause
    exit /b 1
)

cd /d "%~dp0"
if not exist "third_party\wasm3\source\wasm3.h" (
    echo [error] missing third_party\wasm3
    pause
    exit /b 1
)

set "OBJ=build\wasm3"
if not exist "%OBJ%" mkdir "%OBJ%"

echo [1/3] compiling wasm3 ...
set "CFLAGS=-O2 -std=c99 -fno-strict-aliasing -Dd_m3MaxLinearMemoryPages=1024 -Ithird_party\wasm3\source"
for %%f in (m3_bind m3_code m3_compile m3_core m3_emit m3_env m3_exec m3_function m3_info m3_module m3_parse) do (
    "%MSYS%\bin\gcc.exe" %CFLAGS% -c "third_party\wasm3\source\%%f.c" -o "%OBJ%\%%f.o"
    if errorlevel 1 (
        echo [error] failed: %%f.c
        pause
        exit /b 1
    )
)

echo [2/3] compiling wasmrun.cpp ...
"%MSYS%\bin\g++.exe" -O2 -std=c++17 -Wall -Wextra ^
    -static -static-libgcc -static-libstdc++ ^
    -Ithird_party\wasm3\source ^
    wasmrun.cpp "%OBJ%\m3_bind.o" "%OBJ%\m3_code.o" "%OBJ%\m3_compile.o" ^
    "%OBJ%\m3_core.o" "%OBJ%\m3_emit.o" "%OBJ%\m3_env.o" "%OBJ%\m3_exec.o" ^
    "%OBJ%\m3_function.o" "%OBJ%\m3_info.o" "%OBJ%\m3_module.o" "%OBJ%\m3_parse.o" ^
    -o wasmrun.exe
if errorlevel 1 (
    echo [error] compile failed
    pause
    exit /b 1
)

echo [3/3] done: %~dp0wasmrun.exe
echo fully static, no DLLs required
echo.
pause
