"""下载引擎: 多线程分块 / 断点续传 / 限速, 以及 file 子命令。"""
from __future__ import annotations

import argparse
import json
import os
import queue
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import requests
from tqdm import tqdm

from . import core
from .core import (
    DownloadOptions,
    download,
    human_size,
    make_session,
    name_from_url,
    resolve_bin,
    run_command,
)


def log(msg: str) -> None:
    """转发到 core.log, 便于统一打补丁。"""
    core.log(msg)

__all__ = [
    "cmd_file",
    "_MULTI_MIN",
    "_CHUNK_MIN",
    "_CHUNK_MAX",
    "_STATE_SUFFIX",
    "parse_rate",
    "_rate_text",
    "_probe_duration",
    "_warn_preview_clips",
    "RateLimiter",
    "_DownloadCtx",
    "_choose_chunk_size",
    "_chunk_len",
    "_state_matches",
    "probe_download",
    "_payload",
    "_save_state",
    "_load_state",
    "_remove_state",
    "_finish_state",
    "_download_single",
    "_download_multi",
    "download_one",
]


# ============================ 命令: file (多线程文件下载) ============================
def cmd_file(args: argparse.Namespace) -> None:
    opts = DownloadOptions.from_args(args)
    download("file", args.urls, opts)


# ============================ 下载引擎 (对标 MDM: 动态分块 / 校验续传 / 直接落盘 / 限速) ============================
_MULTI_MIN = 1024 * 1024          # 小于 1 MiB 不走多连接
_CHUNK_MIN = 256 * 1024
_CHUNK_MAX = 4 * 1024 * 1024
_STATE_SUFFIX = ".crawler.json"


def parse_rate(value: str | None) -> int:
    """把 2M / 500K / 1.5MB 解析为字节/秒; 0 表示不限速。"""
    if value is None:
        return 0
    text = str(value).strip().lower().replace(" ", "")
    if text in ("", "0", "none", "off", "unlimited"):
        return 0
    match = re.fullmatch(r"(\d+(?:\.\d+)?)([kmgt]?)(?:i?b)?(?:/s)?", text)
    if not match:
        raise argparse.ArgumentTypeError(f"无效限速: {value} (示例: 500K, 2M, 1.5MB)")
    number = float(match.group(1))
    factor = {"": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3, "t": 1024 ** 4}[match.group(2)]
    return max(0, int(number * factor))


def _rate_text(rate: int) -> str:
    """把字节/秒转成 yt-dlp 能识别的 2M / 500K 形式。"""
    if rate <= 0:
        return "0"
    for unit, size in (("G", 1024 ** 3), ("M", 1024 ** 2), ("K", 1024)):
        if rate >= size:
            value = rate / size
            text = f"{value:.1f}".rstrip("0").rstrip(".")
            return f"{text}{unit}"
    return str(rate)


def _probe_duration(path: str | Path, ffprobe: str | None = None) -> float | None:
    """用 ffprobe 读取媒体时长(秒), 失败返回 None。"""
    target = Path(path).expanduser()
    if not target.is_file():
        return None
    probe = ffprobe or resolve_bin("ffprobe")
    if not probe:
        return None
    result = run_command(
        [probe, "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(target)],
        capture=True,
    )
    if result.returncode != 0:
        return None
    try:
        return float(result.stdout.strip())
    except ValueError:
        return None


def _warn_preview_clips(info_path: Path) -> None:
    """检查下载结果是否只是源站的试听片段(如网易云未授权时的 30 秒)。

    分隔符用 \x1f: 路径和标题里都可能出现 | , 用它避免字段错位。
    """
    if not info_path.is_file():
        return
    probe = resolve_bin("ffprobe")
    if not probe:
        return
    clips: list[tuple[str, float, float]] = []
    text = info_path.read_text(encoding="utf-8", errors="replace")
    for line in text.splitlines():
        parts = line.split("\x1f", 2)
        if len(parts) < 2:
            continue
        expected, filepath = parts[0].strip(), parts[1].strip()
        title = parts[2].strip() if len(parts) > 2 else Path(filepath).stem
        try:
            full = float(expected)
        except ValueError:
            continue
        if full <= 0:
            continue
        actual = _probe_duration(filepath, probe)
        if actual is None:
            continue
        if actual <= 60 and actual + 10 < full:
            clips.append((title, actual, full))
    if not clips:
        return
    log("\n[提示] 以下文件只是试听片段, 不是完整歌曲:")
    for title, actual, full in clips:
        log(f"       {title}  实际 {actual:.1f}s / 完整 {full:.1f}s")
    log("       源站对未授权/未登录账号只返回试听片段(如网易云非 VIP 歌曲)。")
    log("       请用有权限的账号导出该站点 Cookie 后重试:")
    log('         python CrawlerTool.py music "<链接>" --cookies-file cookies.json')
    log("       网易云需包含 MUSIC_U; 会员歌曲需会员账号。")


class RateLimiter:
    """跨线程共享的令牌桶限速器。rate=0 表示不限速。"""

    def __init__(self, rate: int):
        self.rate = max(0, int(rate))
        self._tokens = float(self.rate)
        self._last = time.monotonic()
        self._lock = threading.Lock()

    def consume(self, amount: int) -> None:
        if not self.rate or amount <= 0:
            return
        remaining = amount
        while remaining > 0:
            with self._lock:
                now = time.monotonic()
                self._tokens = min(self.rate, self._tokens + (now - self._last) * self.rate)
                self._last = now
                take = min(remaining, self.rate, int(self._tokens))
                if take > 0:
                    self._tokens -= take
                    remaining -= take
                    continue
                need = (min(remaining, self.rate) - self._tokens) / self.rate
            time.sleep(min(max(need, 0.001), 0.5))


@dataclass
class _DownloadCtx:
    url: str
    output: Path
    total: int
    range_ok: bool
    etag: str | None
    last_modified: str | None
    headers: dict[str, str]
    cookie: str | None
    proxy: str | None
    timeout: float
    retries: int
    ua: str
    parts: int
    keep_parts: bool
    limiter: RateLimiter
    state_path: Path


def _choose_chunk_size(total: int, parts: int) -> int:
    size = total // max(parts * 8, 1)
    size = max(_CHUNK_MIN, min(_CHUNK_MAX, size))
    size = ((size + 65535) // 65536) * 65536
    # 分块数过多时放大分块, 但不能突破 _CHUNK_MAX; 超大文件宁可多几个分块,
    # 也不要让单个 Range 请求大到无法重试。
    while (total + size - 1) // size > 20000 and size < _CHUNK_MAX:
        size = min(size * 2, _CHUNK_MAX)
    return max(min(size, _CHUNK_MAX), 1)


def _chunk_len(index: int, chunk_size: int, total: int) -> int:
    return min(chunk_size, total - index * chunk_size)


def _validator_matches(state: dict, info: dict, key: str) -> bool:
    """校验器只有双方都有值时才能比较; 单侧缺失说明无法确认是同一份内容。"""
    old = state.get(key)
    new = info.get(key)
    if old and new:
        return old == new
    return not old and not new


def _state_matches(state: dict, url: str, info: dict) -> bool:
    if state.get("url") != url:
        return False
    total = int(info.get("total") or 0)
    if total and int(state.get("total") or 0) != total:
        return False
    # 服务器不再返回 ETag/Last-Modified 时无法校验内容是否已变, 宁可重下
    if not _validator_matches(state, info, "etag"):
        return False
    if not _validator_matches(state, info, "last_modified"):
        return False
    return True


def probe_download(session: requests.Session, url: str, timeout: float) -> dict:
    """用 Range: bytes=0-0 实际探测; HEAD 不返回 Accept-Ranges 的服务器也能识别。

    注意: 与 analyze_url 的 HEAD→GET 探测不同, 这里先发 Range GET 是为了拿到
    真实的总长度和是否支持分块, 不做媒体类型判断, 两者不要合并。
    """
    info = {"total": 0, "range": False, "etag": None, "last_modified": None}
    try:
        with session.get(
            url,
            headers={"Range": "bytes=0-0", "Accept-Encoding": "identity"},
            stream=True,
            timeout=timeout,
        ) as r:
            info["etag"] = r.headers.get("ETag")
            info["last_modified"] = r.headers.get("Last-Modified")
            if r.status_code == 206:
                info["range"] = True
                match = re.search(r"/\s*(\d+)\s*$", r.headers.get("Content-Range", ""))
                if match:
                    info["total"] = int(match.group(1))
            elif r.status_code == 416:
                info["range"] = True
                match = re.search(r"/\s*(\d+)\s*$", r.headers.get("Content-Range", ""))
                if match:
                    info["total"] = int(match.group(1))
            elif r.status_code == 200:
                info["total"] = int(r.headers.get("Content-Length", 0) or 0)
                # 已经发了 Range 仍返回 200，说明服务器没有真正按范围响应。
                info["range"] = False
            else:
                r.raise_for_status()
            if r.headers.get("Content-Encoding") not in (None, "identity"):
                log("[提示] 服务器返回压缩内容，改用单线程。")
                info["range"] = False
                info["total"] = 0
    except Exception as exc:  # noqa: BLE001
        log(f"[提示] Range 探测失败 ({exc})，改用 HEAD。")
        try:
            r = session.head(
                url,
                headers={"Accept-Encoding": "identity"},
                allow_redirects=True,
                timeout=timeout,
            )
            r.raise_for_status()
            info["etag"] = r.headers.get("ETag")
            info["last_modified"] = r.headers.get("Last-Modified")
            info["total"] = int(r.headers.get("Content-Length", 0) or 0)
            info["range"] = r.headers.get("Accept-Ranges", "").lower() == "bytes"
            if r.headers.get("Content-Encoding") not in (None, "identity"):
                info["range"] = False
                info["total"] = 0
        except Exception as exc2:  # noqa: BLE001
            log(f"[提示] HEAD 也失败 ({exc2})，将尝试单线程流式下载。")
    return info


def _payload(
    ctx: _DownloadCtx,
    mode: str,
    chunk_size: int = 0,
    done: set[int] | None = None,
) -> dict:
    return {
        "version": 1,
        "url": ctx.url,
        "total": ctx.total,
        "etag": ctx.etag,
        "last_modified": ctx.last_modified,
        "mode": mode,
        "chunk_size": chunk_size,
        "done": sorted(done or []),
    }


def _save_state(path: Path, payload: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception as exc:  # noqa: BLE001
        log(f"[警告] 保存续传状态失败: {exc}")


def _load_state(path: Path) -> dict | None:
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) and data else None
    except FileNotFoundError:
        return None
    except Exception as exc:  # noqa: BLE001
        log(f"[警告] 读取续传状态失败: {exc}")
        return None


def _remove_state(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass


def _finish_state(
    ctx: _DownloadCtx,
    mode: str,
    chunk_size: int = 0,
    done: set[int] | None = None,
) -> None:
    if ctx.keep_parts:
        _save_state(ctx.state_path, _payload(ctx, mode, chunk_size, done))
        log(f"[提示] 已保留状态文件: {ctx.state_path}")
    else:
        _remove_state(ctx.state_path)


def _fail_state(
    ctx: _DownloadCtx,
    mode: str,
    chunk_size: int = 0,
    done: set[int] | None = None,
) -> None:
    """失败收尾: keep_parts 为真时保存状态以便续传, 否则清掉状态和不完整文件。"""
    if ctx.keep_parts:
        _save_state(ctx.state_path, _payload(ctx, mode, chunk_size, done))
        log(f"[提示] 已保留状态文件: {ctx.state_path}")
        return
    _remove_state(ctx.state_path)
    if mode == "multi":
        # 多线程模式会预分配成完整大小, 没有状态就无法区分缺块, 必须删掉
        ctx.output.unlink(missing_ok=True)


def _download_single(ctx: _DownloadCtx) -> bool:
    start = ctx.output.stat().st_size if ctx.output.exists() else 0
    if ctx.total and start == ctx.total:
        log(f"[跳过] 文件已存在且大小一致: {ctx.output}")
        _finish_state(ctx, "single")
        return True
    if ctx.total and start > ctx.total:
        log("[续传] 本地文件大于服务器文件，重新下载。")
        start = 0
    if start and not ctx.range_ok:
        log("[续传] 服务器不支持 Range，从头下载。")
        start = 0
    if start:
        log(f"[续传] 从 {human_size(start)} 处继续。")

    bar = tqdm(
        total=ctx.total or None,
        initial=start,
        unit="B",
        unit_scale=True,
        desc=ctx.output.name[:30],
        dynamic_ncols=True,
    )
    session = make_session(
        ctx.headers,
        ctx.cookie,
        ctx.proxy,
        ctx.timeout,
        ctx.retries,
        ctx.ua,
        browser_headers=False,
    )
    req_headers = {"Accept-Encoding": "identity"}
    if start:
        req_headers["Range"] = f"bytes={start}-"
    mode = "ab" if start else "wb"
    try:
        with session.get(ctx.url, headers=req_headers, stream=True, timeout=ctx.timeout) as r:
            if start and r.status_code == 416:
                match = re.search(r"/\s*(\d+)\s*$", r.headers.get("Content-Range", ""))
                remote_total = int(match.group(1)) if match else 0
                if remote_total and start == remote_total:
                    bar.close()
                    log(f"[跳过] 文件已完整: {ctx.output}")
                    _finish_state(ctx, "single")
                    return True
                # 本地文件比服务器上的大, 或拿不到服务端总长: 不能判定已完成, 删掉重下
                bar.close()
                log("[续传] 服务器拒绝续传 (416)，本地文件与服务端不一致，重新下载。")
                ctx.output.unlink(missing_ok=True)
                return _download_single(ctx)
            r.raise_for_status()
            if start and r.status_code != 206:
                log("[续传] 服务器忽略 Range，从头下载。")
                start = 0
                mode = "wb"
                bar.reset(total=ctx.total or None)
            if start and r.status_code == 206:
                match = re.match(r"bytes\s+(\d+)-", r.headers.get("Content-Range", ""))
                if match and int(match.group(1)) != start:
                    raise RuntimeError(
                        f"Content-Range 起始位置不符: {r.headers.get('Content-Range')}"
                    )
            if r.headers.get("Content-Encoding") not in (None, "identity"):
                raise RuntimeError("服务器返回了压缩内容，无法按字节续传")
            with open(ctx.output, mode) as f:
                for data in r.iter_content(64 * 1024):
                    if data:
                        ctx.limiter.consume(len(data))
                        f.write(data)
                        bar.update(len(data))
    except Exception as exc:  # noqa: BLE001
        bar.close()
        _fail_state(ctx, "single")
        log(f"[错误] 下载失败: {exc}")
        return False
    finally:
        session.close()

    bar.close()
    size = ctx.output.stat().st_size if ctx.output.exists() else 0
    if ctx.total and size != ctx.total:
        _fail_state(ctx, "single")
        log(f"[错误] 下载不完整: {human_size(size)} / {human_size(ctx.total)}。")
        return False
    _finish_state(ctx, "single")
    log(f"[完成] {ctx.output}  ({human_size(size)})")
    return True


def _download_multi(ctx: _DownloadCtx, state: dict | None) -> bool:
    chunk_size = 0
    state_chunk_ok = False
    if state and state.get("mode") == "multi":
        try:
            chunk_size = int(state.get("chunk_size") or 0)
            state_chunk_ok = 0 < chunk_size <= ctx.total
        except (TypeError, ValueError):
            chunk_size = 0
    if not state_chunk_ok:
        chunk_size = _choose_chunk_size(ctx.total, ctx.parts)
    nchunks = (ctx.total + chunk_size - 1) // chunk_size

    done: set[int] = set()
    if state and state.get("mode") == "multi" and state_chunk_ok:
        try:
            done = {int(i) for i in state.get("done", []) if 0 <= int(i) < nchunks}
        except (TypeError, ValueError):
            done = set()

    # 多连接模式要求目标文件已预分配为完整大小; 大小不符说明状态不可信。
    if not ctx.output.exists() or ctx.output.stat().st_size != ctx.total:
        try:
            if ctx.output.exists():
                ctx.output.unlink()
            with open(ctx.output, "wb") as f:
                f.truncate(ctx.total)
        except OSError as exc:
            # 磁盘满 / 权限不足等预分配失败不能把异常抛给上层, 否则整批 URL 中断
            log(f"[错误] 预分配文件失败: {exc}")
            _fail_state(ctx, "multi", chunk_size, done)
            return False
        done = set()

    missing = [i for i in range(nchunks) if i not in done]
    if not missing:
        log(f"[跳过] 文件已完整: {ctx.output}")
        _finish_state(ctx, "multi", chunk_size, done)
        return True

    initial = sum(_chunk_len(i, chunk_size, ctx.total) for i in done)
    if initial:
        log(f"[续传] 已完成 {human_size(initial)} / {human_size(ctx.total)}，剩余 {len(missing)} 块。")
    bar = tqdm(
        total=ctx.total,
        initial=initial,
        unit="B",
        unit_scale=True,
        desc=ctx.output.name[:30],
        dynamic_ncols=True,
    )

    q: queue.Queue = queue.Queue()
    for index in missing:
        q.put(index)
    done_lock = threading.Lock()
    save_lock = threading.Lock()
    failed: list[int] = []
    range_lost = [False]
    last_save = [0.0]

    def save_if_needed(force: bool = False) -> None:
        with save_lock:
            now = time.monotonic()
            if not force and now - last_save[0] < 2:
                return
            last_save[0] = now
            with done_lock:
                snapshot = sorted(done)
            _save_state(ctx.state_path, _payload(ctx, "multi", chunk_size, set(snapshot)))

    def worker() -> None:
        session = make_session(
            ctx.headers,
            ctx.cookie,
            ctx.proxy,
            ctx.timeout,
            ctx.retries,
            ctx.ua,
            browser_headers=False,
        )
        try:
            handle = open(ctx.output, "r+b", buffering=0)
        except OSError as exc:
            session.close()
            log(f"[错误] 打开目标文件失败: {exc}")
            return
        try:
            while not range_lost[0]:
                try:
                    index = q.get_nowait()
                except queue.Empty:
                    break
                offset = index * chunk_size
                end = min(ctx.total - 1, offset + chunk_size - 1)
                need = end - offset + 1
                attempt = 0
                # 同一个工作线程原地重试该分块，避免把分块重新入队后
                # 其他线程已经退出、导致队列里的重试任务无人处理。
                while not range_lost[0]:
                    try:
                        r = session.get(
                            ctx.url,
                            headers={
                                "Range": f"bytes={offset}-{end}",
                                "Accept-Encoding": "identity",
                            },
                            stream=True,
                            timeout=ctx.timeout,
                        )
                        try:
                            if r.status_code == 200:
                                range_lost[0] = True
                                return
                            if r.status_code != 206:
                                raise RuntimeError(f"HTTP {r.status_code}")
                            content_range = r.headers.get("Content-Range", "")
                            match = re.match(r"bytes\s+(\d+)-(\d+)/", content_range)
                            if (
                                not match
                                or int(match.group(1)) != offset
                                or int(match.group(2)) != end
                            ):
                                raise RuntimeError(f"Content-Range 不符: {content_range}")
                            if r.headers.get("Content-Encoding") not in (None, "identity"):
                                raise RuntimeError("服务器返回了压缩内容")
                            buf = bytearray()
                            for data in r.iter_content(64 * 1024):
                                if data:
                                    ctx.limiter.consume(len(data))
                                    buf.extend(data)
                            if len(buf) != need:
                                raise RuntimeError(f"分块长度不符: {len(buf)} != {need}")
                            handle.seek(offset)
                            view = memoryview(buf)
                            while view:
                                written = handle.write(view)
                                if not written:
                                    raise RuntimeError("写入失败")
                                view = view[written:]
                            handle.flush()
                            with done_lock:
                                done.add(index)
                                bar.update(len(buf))
                            save_if_needed()
                            break
                        finally:
                            r.close()
                    except Exception as exc:  # noqa: BLE001
                        attempt += 1
                        if attempt <= ctx.retries:
                            log(f"[重试] 分块 {index} 第 {attempt} 次失败: {exc}")
                            time.sleep(min(2 ** (attempt - 1), 5))
                            continue
                        with done_lock:
                            failed.append(index)
                        log(f"[错误] 分块 {index} 失败: {exc}")
                        break
        finally:
            handle.close()
            session.close()

    threads = [
        threading.Thread(target=worker, daemon=True)
        for _ in range(min(ctx.parts, len(missing)))
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    bar.close()

    if range_lost[0]:
        log("[提示] 服务器中途不再支持 Range，改为单线程重新下载。")
        _remove_state(ctx.state_path)
        ctx.output.unlink(missing_ok=True)
        ctx.range_ok = False
        return _download_single(ctx)

    if failed:
        log(
            f"[错误] 有 {len(failed)} 个分块下载失败"
            + ("，已保留进度，重跑可续传。" if ctx.keep_parts else "。")
        )
        _fail_state(ctx, "multi", chunk_size, done)
        return False
    with done_lock:
        missing_after = [i for i in range(nchunks) if i not in done]
    if missing_after:
        log(
            f"[错误] 仍有 {len(missing_after)} 个分块未完成"
            + ("，重跑可续传。" if ctx.keep_parts else "。")
        )
        _fail_state(ctx, "multi", chunk_size, done)
        return False
    size = ctx.output.stat().st_size
    if size != ctx.total:
        log(f"[错误] 文件大小不符: {human_size(size)} / {human_size(ctx.total)}")
        _fail_state(ctx, "multi", chunk_size, done)
        return False
    _finish_state(ctx, "multi", chunk_size, done)
    log(f"[完成] {ctx.output}  ({human_size(size)})")
    return True


def download_one(url: str, output: Path, opts: DownloadOptions) -> bool:
    output = Path(output)
    if output.exists() and output.is_dir():
        output = output / name_from_url(url)
    output.parent.mkdir(parents=True, exist_ok=True)
    parts = min(max(1, int(opts.parts)), 128)
    retries = max(0, int(opts.retries))
    limiter = RateLimiter(opts.speed_limit)

    log(f"\n[下载] {url}")
    session = opts.session(browser_headers=False)
    try:
        info = probe_download(session, url, opts.timeout)
    finally:
        session.close()
    total = int(info.get("total") or 0)
    range_ok = bool(info.get("range"))
    log(
        f"[探测] 大小: {human_size(total) if total else '未知'} | "
        f"Range: {'支持' if range_ok else '不支持/未知'}"
    )

    state_path = Path(str(output) + _STATE_SUFFIX)
    state = _load_state(state_path)
    if state and not _state_matches(state, url, info):
        log("[续传] 服务器文件已变化或链接不同，重新下载。")
        state = None
        _remove_state(state_path)
        output.unlink(missing_ok=True)

    mode = "multi" if (range_ok and total >= _MULTI_MIN and parts > 1) else "single"
    if state and state.get("mode") != mode:
        log("[续传] 下载模式变化，重新下载。")
        state = None
        _remove_state(state_path)
        output.unlink(missing_ok=True)

    if output.exists() and total and output.stat().st_size == total:
        if not state or state.get("mode") == "single":
            log(f"[跳过] 文件已存在且大小一致: {output}")
            if not opts.keep_parts:
                _remove_state(state_path)
            return True

    if output.exists() and total and output.stat().st_size > total:
        log("[续传] 本地文件大于服务器文件，重新下载。")
        output.unlink(missing_ok=True)
        state = None
        _remove_state(state_path)

    if state and not output.exists():
        state = None
        _remove_state(state_path)

    ctx = _DownloadCtx(
        url=url,
        output=output,
        total=total,
        range_ok=range_ok,
        etag=info.get("etag"),
        last_modified=info.get("last_modified"),
        headers=opts.headers,
        cookie=opts.cookie,
        proxy=opts.proxy,
        timeout=opts.timeout,
        retries=retries,
        ua=opts.ua,
        parts=parts,
        keep_parts=opts.keep_parts,
        limiter=limiter,
        state_path=state_path,
    )
    limit_text = f"{human_size(opts.speed_limit)}/s" if opts.speed_limit else "不限"
    if mode == "multi":
        log(f"[引擎] 动态分块 | 最大连接: {parts} | 限速: {limit_text}")
        return _download_multi(ctx, state)
    log(f"[引擎] 单线程流式 | 限速: {limit_text}")
    return _download_single(ctx)


