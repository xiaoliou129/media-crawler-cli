"""通用 WebAssembly 执行引擎 (native/wasmrun.exe + wasm3).

用途: 加载目标网页自己下发的 ``.wasm`` 模块, 调用其中的导出函数, 得到请求签名
或其他计算结果。和 ``fastmedia`` 一样, 这里只负责"执行", 不绑定任何站点:

* 发现: 从 HTML / JS 文本里找出 ``.wasm`` 地址;
* 缓存: 带 Cookie 下载, 按内容 SHA256 存到本地;
* 解析: 纯 Python 读取 sections, 列出导入/导出/函数签名;
* 执行: 通过 stdin/stdout base64 把输入交给独立进程, 支持硬超时;
* 回退: 运行时缺失、模块不兼容、导入无法解析、执行崩溃时一律返回 ``None``,
  调用方回退到无头浏览器等既有方案。

站点适配只需给出: 导出函数名、输入怎么拼、返回值怎么读。这些都可以在
``run()`` 的参数里描述, 不需要改 C++。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import struct
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import core

__all__ = [
    "exe_path",
    "available",
    "cache_dir",
    "discover",
    "fetch_module",
    "describe",
    "function_signature",
    "candidate_exports",
    "run",
    "run_text",
]

_EXE_NAME = "wasmrun.exe"
_TIMEOUT = 20.0
_MAX_MODULE_BYTES = 32 * 1024 * 1024
_MAX_PAYLOAD_BYTES = 16 * 1024 * 1024
_CACHE_TTL = 7 * 24 * 60 * 60
_DEFAULT_INPUT_PTR = 0x1000
_CACHE_INDEX = "index.json"
_INDEX_LOCK = threading.RLock()

_MISSING = object()
_exe_cache: object = _MISSING

_VALUE_TYPES = {
    0x7F: "i32",
    0x7E: "i64",
    0x7D: "f32",
    0x7C: "f64",
    0x7B: "v128",
    0x70: "funcref",
    0x6F: "externref",
}

_SIGN_HINT = re.compile(
    r"sign|signature|encrypt|decrypt|digest|hash|token|bogus|secsdk|acrawler|"
    r"compute|derive|cipher|encode",
    re.IGNORECASE,
)

_WASM_TOKEN = re.compile(
    r"""(?i)[^\s"'`<>(){}\[\],;\\]+?\.wasm(?:\?[^\s"'`<>(){}\[\],;\\]*)?"""
)


def _candidates() -> list[Path]:
    roots = (core.BUNDLE_DIR, core.APP_DIR, Path(__file__).resolve().parent.parent)
    return [root / "native" / _EXE_NAME for root in roots]


def exe_path() -> Path | None:
    """定位 wasmrun.exe; 结果会缓存 (包括找不到的情况)。"""
    global _exe_cache
    if _exe_cache is not _MISSING:
        return _exe_cache  # type: ignore[return-value]
    found: Path | None = None
    seen: set[Path] = set()
    for path in _candidates():
        try:
            key = path.resolve()
        except OSError:
            key = path
        if key in seen:
            continue
        seen.add(key)
        if path.is_file():
            found = path
            break
    _exe_cache = found
    return found


def available() -> bool:
    return exe_path() is not None


def cache_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) / "CrawlerTool" if base else Path.home() / ".crawler-tool"
    path = root / "wasm"
    path.mkdir(parents=True, exist_ok=True)
    return path


# ============================ 发现 ============================
def discover(html: str, base_url: str) -> list[str]:
    """从 HTML/JS 文本里找出模块地址; 只返回 http(s), 顺序去重。"""
    if not isinstance(html, str) or not html:
        return []
    text = html.replace("\\/", "/").replace("\\u002f", "/").replace("\\u002F", "/")
    seen: set[str] = set()
    result: list[str] = []
    from urllib.parse import urljoin, urlparse

    for match in _WASM_TOKEN.finditer(text):
        token = match.group(0).strip().strip("\"'`")
        token = token.rstrip(".,;:)")
        if not token or token.startswith(("data:", "blob:", "javascript:")):
            continue
        try:
            url = urljoin(base_url, token)
        except ValueError:
            continue
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            continue
        url = url.split("#", 1)[0]
        if url in seen:
            continue
        seen.add(url)
        result.append(url)
    return result


# ============================ 下载与缓存 ============================
def _read_index(path: Path) -> dict:
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_index(path: Path, data: dict) -> None:
    tmp_name: str | None = None
    with _INDEX_LOCK:
        try:
            with tempfile.NamedTemporaryFile(
                "w",
                encoding="utf-8",
                dir=str(path.parent),
                prefix=".index_",
                suffix=".tmp",
                delete=False,
            ) as handle:
                tmp_name = handle.name
                handle.write(json.dumps(data, ensure_ascii=False, indent=2))
                handle.flush()
                try:
                    os.fsync(handle.fileno())
                except OSError:
                    pass
            os.replace(tmp_name, path)
            tmp_name = None
        except OSError:
            pass
        finally:
            if tmp_name:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass


def _update_index(path: Path, url: str, entry: dict) -> None:
    """在锁内重新读取并合并索引, 避免并发下载互相覆盖条目。"""
    with _INDEX_LOCK:
        data = _read_index(path)
        data[url] = entry
        _write_index(path, data)


def _index_entry_fresh(entry, now: float | None = None) -> bool:
    if not isinstance(entry, dict):
        return False
    fetched_at = entry.get("fetched_at")
    if isinstance(fetched_at, bool) or not isinstance(fetched_at, (int, float)):
        return False
    age = (time.time() if now is None else now) - float(fetched_at)
    return 0 <= age <= _CACHE_TTL


def fetch_module(url: str, session=None, timeout: float = 30.0, directory: Path | None = None) -> Path | None:
    """下载并缓存 wasm 模块; 已缓存时直接返回本地路径。失败返回 None。"""
    if not isinstance(url, str) or not url.startswith(("http://", "https://")):
        return None
    root = directory or cache_dir()
    index_path = root / _CACHE_INDEX
    index = _read_index(index_path)
    entry = index.get(url)
    if _index_entry_fresh(entry):
        digest = entry.get("sha256")
        if isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest):
            cached = root / f"{digest}.wasm"
            if cached.is_file() and cached.stat().st_size > 8:
                return cached
    content = None
    response = None
    owned_session = None
    try:
        if session is None:
            owned_session = core.make_session()
            session = owned_session
        response = session.get(url, timeout=timeout)
        status = getattr(response, "status_code", 200)
        if isinstance(status, int) and status >= 400:
            return None
        if hasattr(response, "raise_for_status"):
            response.raise_for_status()
        content = getattr(response, "content", None)
        if content is None:
            content = response.text.encode("utf-8")
    except Exception:  # noqa: BLE001 - 网络失败一律回退
        return None
    finally:
        if response is not None:
            close = getattr(response, "close", None)
            if close is not None:
                try:
                    close()
                except Exception:  # noqa: BLE001
                    pass
        if owned_session is not None:
            close_session = getattr(owned_session, "close", None)
            if close_session is not None:
                try:
                    close_session()
                except Exception:  # noqa: BLE001
                    pass
    if not isinstance(content, (bytes, bytearray)):
        return None
    if len(content) > _MAX_MODULE_BYTES or len(content) < 8:
        return None
    if bytes(content[:4]) != b"\x00asm":
        return None
    digest = hashlib.sha256(content).hexdigest()
    target = root / f"{digest}.wasm"
    if not target.is_file():
        tmp_name = None
        try:
            fd, tmp_name = tempfile.mkstemp(
                prefix=f".{digest[:12]}_", suffix=".tmp", dir=str(root)
            )
            with os.fdopen(fd, "wb") as handle:
                handle.write(bytes(content))
            os.replace(tmp_name, target)
            tmp_name = None
        except OSError:
            return None
        finally:
            if tmp_name:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
    _update_index(
        index_path,
        url,
        {
            "sha256": digest,
            "size": len(content),
            "fetched_at": int(time.time()),
        },
    )
    return target


# ============================ 解析 ============================
class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def byte(self) -> int:
        if self.pos >= len(self.data):
            raise ValueError("unexpected end")
        value = self.data[self.pos]
        self.pos += 1
        return value

    def uleb(self) -> int:
        result = 0
        shift = 0
        while True:
            byte = self.byte()
            result |= (byte & 0x7F) << shift
            if not byte & 0x80:
                return result
            shift += 7
            if shift > 63:
                raise ValueError("leb too long")

    def bytes(self, size: int) -> bytes:
        end = self.pos + size
        if end > len(self.data):
            raise ValueError("unexpected end")
        chunk = self.data[self.pos:end]
        self.pos = end
        return chunk

    def name(self) -> str:
        return self.bytes(self.uleb()).decode("utf-8", "replace")


def _read_limits(reader: _Reader) -> dict:
    flags = reader.uleb()
    entry = {"min": reader.uleb()}
    if flags & 1:
        entry["max"] = reader.uleb()
    if flags & 2:
        entry["shared"] = True
    if flags & 4:
        entry["memory64"] = True
    return entry


def describe(module) -> dict | None:
    """解析 wasm 二进制, 返回导入/导出/函数签名/内存信息; 解析失败返回 None。"""
    try:
        data = Path(module).read_bytes()
    except OSError:
        return None
    if len(data) < 8 or data[:4] != b"\x00asm":
        return None
    version = struct.unpack("<I", data[4:8])[0]
    reader = _Reader(data)
    reader.pos = 8

    types: list[dict] = []
    imports: list[dict] = []
    function_types: list[int] = []
    exports: list[dict] = []
    memories: list[dict] = []
    start: int | None = None

    try:
        while reader.pos < len(data):
            section_id = reader.byte()
            size = reader.uleb()
            end = reader.pos + size
            if end > len(data):
                return None
            if section_id == 0:  # custom
                reader.pos = end
            elif section_id == 1:
                count = reader.uleb()
                for _ in range(count):
                    form = reader.byte()
                    if form != 0x60:
                        return None
                    params = [
                        _VALUE_TYPES.get(v, hex(v))
                        for v in reader.bytes(reader.uleb())
                    ]
                    results = [
                        _VALUE_TYPES.get(v, hex(v))
                        for v in reader.bytes(reader.uleb())
                    ]
                    types.append({"params": params, "results": results})
            elif section_id == 2:
                count = reader.uleb()
                for _ in range(count):
                    module_name = reader.name()
                    field_name = reader.name()
                    kind = reader.byte()
                    entry = {"module": module_name, "name": field_name, "kind": kind}
                    if kind == 0:
                        entry["type"] = reader.uleb()
                    elif kind == 1:
                        entry["element"] = _VALUE_TYPES.get(reader.byte(), "unknown")
                        entry["table"] = _read_limits(reader)
                    elif kind == 2:
                        entry["memory"] = _read_limits(reader)
                    elif kind == 3:
                        reader.byte()
                        reader.byte()
                    else:
                        return None
                    imports.append(entry)
            elif section_id == 3:
                count = reader.uleb()
                function_types = [reader.uleb() for _ in range(count)]
            elif section_id == 5:
                count = reader.uleb()
                memories = [_read_limits(reader) for _ in range(count)]
            elif section_id == 7:
                count = reader.uleb()
                for _ in range(count):
                    name = reader.name()
                    kind = reader.byte()
                    exports.append({"name": name, "kind": kind, "index": reader.uleb()})
            elif section_id == 8:
                start = reader.uleb()
            reader.pos = end
    except (ValueError, IndexError):
        return None

    imported_funcs = [entry for entry in imports if entry["kind"] == 0]
    functions: list[dict] = []
    for index, entry in enumerate(imported_funcs):
        type_index = entry.get("type")
        signature = types[type_index] if isinstance(type_index, int) and type_index < len(types) else {}
        functions.append(
            {
                "index": index,
                "name": entry["name"],
                "imported": True,
                "exported": False,
                "params": signature.get("params", []),
                "results": signature.get("results", []),
            }
        )
    offset = len(imported_funcs)
    for index, type_index in enumerate(function_types):
        signature = types[type_index] if type_index < len(types) else {}
        functions.append(
            {
                "index": offset + index,
                "name": "",
                "imported": False,
                "exported": False,
                "params": signature.get("params", []),
                "results": signature.get("results", []),
            }
        )

    by_index = {entry["index"]: entry for entry in functions}
    for export in exports:
        if export["kind"] == 0:
            function = by_index.get(export["index"])
            if function is not None:
                export["params"] = function["params"]
                export["results"] = function["results"]
                function["name"] = export["name"]
                function["exported"] = True

    return {
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "version": version,
        "types": types,
        "imports": imports,
        "exports": exports,
        "functions": [entry for entry in functions if entry["exported"]],
        "memories": memories,
        "start": start,
        "has_imports": bool(imports),
    }


def function_signature(desc: dict | None, name: str) -> dict | None:
    if not desc:
        return None
    for function in desc.get("functions", []):
        if function.get("name") == name:
            return function
    return None


def candidate_exports(desc: dict | None) -> list[dict]:
    """按名字与签名猜测可能的签名/加解密函数, 仅用于探测, 不保证正确。"""
    if not desc:
        return []
    found: list[dict] = []
    for function in desc.get("functions", []):
        if not _SIGN_HINT.search(function.get("name", "")):
            continue
        found.append(function)
    found.sort(key=lambda item: (len(item.get("params", [])), item.get("name", "")))
    return found


# ============================ 执行 ============================
def run(
    module,
    export: str,
    payload: bytes | str = b"",
    *,
    args: str = "bytes",
    ret: str = "cstr",
    malloc_export: str = "",
    input_ptr: int | None = None,
    init=(),
    timeout: float = _TIMEOUT,
    error: dict | None = None,
) -> bytes | None:
    """在独立进程里执行 wasm 导出函数, 返回原始结果字节; 失败返回 None。

    参数:
        args: ``bytes`` (默认, 传 ptr+len) / ``none`` / ``i32:ptr,len,0x10`` /
              ``i64:...`` (支持 token: ptr、len、time_ms、数字)
        ret:  ``cstr`` / ``i32`` / ``i64`` / ``void`` /
              ``cstr_len:<导出名>`` / ``fixed:<地址>:<长度>``
        malloc_export: 优先用模块自己的分配器取输入缓冲区, 推荐。
        input_ptr: 没有 malloc 时输入写入地址; 默认 0x1000 (尽力而为)。
    """
    exe = exe_path()
    if exe is None or not isinstance(export, str) or not export:
        return None
    if any(char in export for char in ("\x00", "\n", "\r")):
        return None
    if not isinstance(malloc_export, str) or not isinstance(args, str) or not isinstance(ret, str):
        return None
    if any(char in malloc_export for char in ("\x00", "\n", "\r")):
        return None
    init_names = [str(item) for item in init]
    if any(any(char in item for char in ("\x00", "\n", "\r")) for item in init_names):
        return None
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    if not isinstance(payload, (bytes, bytearray)):
        return None
    if len(payload) > _MAX_PAYLOAD_BYTES:
        if error is not None:
            error.update(
                {
                    "stage": "payload",
                    "message": f"输入数据超过上限 ({_MAX_PAYLOAD_BYTES} 字节)",
                }
            )
        return None
    path = Path(module)
    if not path.is_file():
        return None

    if args == "bytes" and payload and not malloc_export and input_ptr is None:
        input_ptr = _DEFAULT_INPUT_PTR
    init_fields = ",".join(init_names)
    meta_fields = [
        str(path),
        export,
        args,
        ret,
        malloc_export,
        "" if input_ptr is None else hex(int(input_ptr)),
        "",
        init_fields,
    ]
    if any("\n" in field or "\r" in field or "\x00" in field for field in meta_fields):
        return None
    meta = "\n".join(meta_fields)
    try:
        request = (
            base64.b64encode(meta.encode("utf-8"))
            + b"\n"
            + base64.b64encode(bytes(payload))
            + b"\n"
        )
    except UnicodeEncodeError:
        return None

    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            [str(exe), "run"],
            input=request,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=creationflags,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        if error is not None:
            error.update({"stage": "timeout", "message": f"执行超时: {exc}"})
        return None
    except (OSError, subprocess.SubprocessError) as exc:
        if error is not None:
            error.update({"stage": "exec", "message": f"无法启动运行器: {exc}"})
        return None
    if proc.returncode != 0:
        raw_err = getattr(proc, "stderr", b"") or b""
        if isinstance(raw_err, (bytes, bytearray)):
            stderr_text = bytes(raw_err).decode("utf-8", "replace").strip()
        else:
            stderr_text = str(raw_err).strip()
        if error is not None:
            error.update(
                {
                    "stage": "run",
                    "returncode": proc.returncode,
                    "stderr": stderr_text,
                }
            )
        return None
    line = proc.stdout.strip()
    if not line:
        return b""
    try:
        return base64.b64decode(line, validate=True)
    except (ValueError, TypeError):
        if error is not None:
            error.update({"stage": "decode", "message": "运行器输出不是合法 base64"})
        return None


def run_text(module, export: str, payload: bytes | str = b"", **kwargs) -> str | None:
    """同 ``run``, 把结果按 UTF-8 解码; 解码失败返回 None。"""
    raw = run(module, export, payload, **kwargs)
    if raw is None:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
