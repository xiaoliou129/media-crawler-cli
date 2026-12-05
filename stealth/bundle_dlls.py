"""把 tls_client.exe 依赖的 msys2 DLL 复制到 exe 同目录。

用法:
    python bundle_dlls.py [exe路径]

原理:
    Windows 加载 DLL 时优先搜索 exe 所在目录, 所以把 libcurl / OpenSSL 等
    运行时 DLL 放到 exe 旁边, 就不再依赖 PATH, 也不会误加载其它软件自带的
    旧版 libcurl (那会导致 "Could not use specified SSL cipher")。

实现:
    用 msys2 的 objdump -p 解析 PE 的 "DLL Name:" 行, 从 exe 开始递归查找,
    只复制 C:\\msys64\\ucrt64\\bin 里存在的 DLL, 系统 DLL 一律跳过。
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

MSYS_BIN = Path(r"C:\msys64\ucrt64\bin")
OBJDUMP = MSYS_BIN / "objdump.exe"
CA_BUNDLE = Path(r"C:\msys64\ucrt64\etc\ssl\certs\ca-bundle.crt")
DLL_RE = re.compile(r"DLL Name:\s*(\S+)", re.IGNORECASE)


def list_deps(binary: Path) -> list[str]:
    """返回一个 PE 文件直接依赖的 DLL 名字。"""
    try:
        proc = subprocess.run(
            [str(OBJDUMP), "-p", str(binary)],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"[警告] objdump 解析失败 {binary.name}: {exc}")
        return []
    if proc.returncode != 0:
        print(f"[警告] objdump 返回 {proc.returncode}: {binary.name}")
        return []
    return [m.group(1) for m in DLL_RE.finditer(proc.stdout)]


def bundle(exe: Path) -> int:
    if not exe.is_file():
        print(f"[错误] 找不到 {exe}, 请先编译")
        return 1
    if not OBJDUMP.is_file():
        print(f"[错误] 找不到 {OBJDUMP}")
        return 1

    out_dir = exe.parent
    queue = [exe]
    seen: set[str] = set()
    copied: list[tuple[str, int]] = []
    missing: set[str] = set()

    while queue:
        current = queue.pop()
        for name in list_deps(current):
            key = name.lower()
            if key in seen:
                continue
            seen.add(key)
            source = MSYS_BIN / name
            if not source.is_file():
                # 系统 DLL (kernel32 等) 或不在 msys2 里, 交给系统加载
                continue
            target = out_dir / name
            try:
                if not target.is_file() or target.stat().st_size != source.stat().st_size:
                    shutil.copy2(source, target)
                copied.append((name, target.stat().st_size))
            except OSError as exc:
                print(f"[警告] 复制 {name} 失败: {exc}")
                missing.add(name)
                continue
            queue.append(target)

    total = sum(size for _, size in copied)
    print(f"[DLL] 已复制 {len(copied)} 个到 {out_dir} (共 {total / 1024 / 1024:.2f} MB)")
    if CA_BUNDLE.is_file():
        try:
            shutil.copy2(CA_BUNDLE, out_dir / "ca-bundle.crt")
            print(f"[CA] 已复制 ca-bundle.crt ({CA_BUNDLE.stat().st_size} B)")
        except OSError as exc:
            print(f"[警告] 复制 ca-bundle.crt 失败: {exc}")
            missing.add("ca-bundle.crt")
    else:
        print(f"[警告] 找不到 {CA_BUNDLE}, 运行时可能报 SSL CA cert 错误")
    if missing:
        print("[警告] 以下 DLL 复制失败: " + ", ".join(sorted(missing)))
        return 1
    return 0


def main(argv: list[str]) -> int:
    exe = Path(argv[1]).expanduser() if len(argv) > 1 else Path(__file__).with_name("tls_client.exe")
    return bundle(exe.resolve())


if __name__ == "__main__":
    sys.exit(main(sys.argv))
