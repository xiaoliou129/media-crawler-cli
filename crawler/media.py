"""视频/音频: ffmpeg 直链下载、yt-dlp 封装与 video/music 子命令。"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlparse, urlunparse

from . import core
from . import iqiyi as iqiyi_mod
from . import recipes as recipes_mod
from . import stealth as stealth_bridge
from . import videoproc as videoproc_mod
from .core import (
    APP_DIR,
    BUNDLE_DIR,
    DATA_DIR,
    DEFAULT_UA,
    DownloadOptions,
    DownloadResult,
    _VIDEO_EXT,
    _module_available,
    human_size,
    name_from_url,
    require_bin,
    resolve_bin,
    run_command,
    safe_name,
)
from .cookies import cookie_domains, load_cookie_dict, normalize_cookie_file
from .downloader import _rate_text, _warn_preview_clips
from .web import _browser_available, _browser_running

# HLS/DASH 分片并发数: yt-dlp 默认单分片串行, 单连接被限速时极慢。
_YTDLP_CONCURRENT_FRAGMENTS = "32"


def log(msg: str) -> None:
    """转发到 core.log, 便于统一打补丁。"""
    core.log(msg)

__all__ = [
    "cmd_video",
    "video_download",
    "video_download_urls",
    "music_download",
    "normalize_music_url",
    "cmd_music",
    "video_merge",
    "video_convert",
    "video_audio",
    "video_info",
    "_ytdlp_candidates",
    "ytdlp_available",
    "ytdlp_command",
    "ensure_ytdlp",
]


def _is_direct_http_media(url: str) -> bool:
    """是否是可直接用 HTTP 客户端下载的媒体地址 (排除 m3u8 等播放列表)。"""
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    return not parsed.path.lower().endswith((".m3u8", ".m3u", ".mpd"))


def normalize_music_url(url: str) -> str:
    text = str(url or "").strip()
    if not text:
        return text
    try:
        parsed = urlparse(text)
    except ValueError:
        return text
    host = (parsed.hostname or "").lower()
    if host == "y.qq.com" or host.endswith(".y.qq.com"):
        path = parsed.path
        if path.startswith("/n/ryqq_v2/"):
            path = "/n/ryqq/" + path[len("/n/ryqq_v2/"):]
            return urlunparse(parsed._replace(path=path))
    return text


def _is_qq_music_url(url: str) -> bool:
    try:
        host = (urlparse(normalize_music_url(str(url or ""))).hostname or "").lower()
    except ValueError:
        return False
    return host == "y.qq.com" or host.endswith(".y.qq.com")


def _qq_music_cookie_status(
    opts: DownloadOptions,
) -> tuple[str, list[str], list[str]]:
    if not opts.cookie_file:
        return "no_file", [], []
    domains = cookie_domains(opts.cookie_file)
    qq_domains = [
        domain
        for domain in domains
        if domain == "qq.com" or domain.endswith(".qq.com")
    ]
    if not qq_domains:
        return "no_qq_domain", domains, []
    cookies = load_cookie_dict(opts.cookie_file, domains=("qq.com",))
    missing = [name for name in ("uin", "fqm_pvqid") if not cookies.get(name)]
    if missing:
        return "missing_login", domains, missing
    return "logged_in", domains, []


def _log_qq_music_cookie_hint(opts: DownloadOptions, tried_browser: bool) -> None:
    status, domains, missing = _qq_music_cookie_status(opts)
    if status == "no_file":
        if opts.cookies_from_browser or tried_browser:
            log("[提示] 已尝试读取浏览器 Cookie，但 QQ 音乐仍拒绝下载。")
            log("       该歌曲可能是 VIP/付费单曲，需浏览器已登录具备相应权限的账号，且 Cookie 未过期。")
        else:
            log("[提示] QQ 音乐歌曲需要登录 Cookie，VIP/付费歌曲还需要对应会员权限。")
            log("       可用 --cookies-from-browser edge，或将登录 https://y.qq.com 后导出的 Cookie 文件传给 --cookies-file。")
        return
    if status == "no_qq_domain":
        shown = "、".join(domains[:6]) if domains else "无有效 Cookie"
        log("[提示] 当前 Cookie 文件不包含 qq.com 域的 Cookie，无法用于 QQ 音乐登录。")
        log(f"       文件中的 Cookie 域名: {shown}。")
        log("       请先在浏览器登录 https://y.qq.com，再重新导出包含 y.qq.com 的 cookies.txt 或 JSON。")
        if tried_browser:
            log("       已尝试用浏览器 Cookie 重试，仍未找到可用的 QQ 音乐登录 Cookie。")
        return
    if status == "missing_login":
        log("[提示] Cookie 文件包含 qq.com，但缺少 QQ 音乐登录字段: " + ", ".join(missing) + "。")
        log("       请确认已在浏览器登录 https://y.qq.com 后重新导出完整 Cookie。")
        if tried_browser:
            log("       已尝试用浏览器 Cookie 重试，仍未找到可用的 QQ 音乐登录 Cookie。")
        return
    log("[提示] 已检测到 QQ 音乐登录 Cookie，但下载仍失败。")
    log("       该歌曲可能是 VIP/付费单曲，需使用已开通相应权限的账号 Cookie；也可能是 Cookie 已过期。")
    if tried_browser:
        log("       已尝试用浏览器 Cookie 重试，仍未能下载该歌曲。")


def _ytdlp_header_args(opts: DownloadOptions) -> list[str]:
    """yt-dlp 的 --add-headers 每次只接受一条 FIELD:VALUE, 多行请求头要逐行拆开。"""
    text = opts.ffmpeg_headers() or ""
    args: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if line and ":" in line:
            args += ["--add-headers", line]
    return args


def _ffmpeg_media_command(
    ffmpeg: str,
    opts: DownloadOptions,
    hdr_str: str | None,
    input_arg: str,
    output: Path,
    *,
    with_headers: bool,
    audio_only: bool,
    audio_format: str,
    codec: str,
    crf: int,
    width: int | None,
    height: int | None,
    aac_adtstoasc: bool,
    input_protocol_whitelist: bool = False,
) -> list[str]:
    """拼出 ffmpeg 下载/转码命令; input_arg 可以是 URL 或本地临时文件。"""
    cmd = [ffmpeg, "-y"]
    if getattr(opts, "progress", None) is not None:
        cmd += ["-progress", "pipe:2"]
    if opts.ffmpeg_quiet:
        cmd += ["-nostats", "-hide_banner"]
    if with_headers and hdr_str:
        cmd += ["-headers", hdr_str]
    if input_protocol_whitelist:
        # 本地 m3u8 内的 https 分片需要放开协议白名单 (默认只允许 file,crypto,data)
        cmd += ["-protocol_whitelist", "file,http,https,tcp,tls,crypto,data"]
    container = output.suffix.lower().lstrip(".")
    cmd += ["-i", input_arg]
    if audio_only:
        audio_codec = {
            "mp3": "libmp3lame",
            "m4a": "aac",
            "wav": "pcm_s16le",
            "flac": "flac",
        }[audio_format]
        cmd += ["-vn", "-c:a", audio_codec]
        if audio_format == "mp3":
            cmd += ["-q:a", "2"]
    elif codec == "copy":
        cmd += ["-c", "copy"]
        if container in ("mp4", "m4v", "mov", "3gp"):
            cmd += ["-movflags", "+faststart"]
        if aac_adtstoasc:
            cmd += ["-bsf:a", "aac_adtstoasc"]
    elif container == "webm":
        video_codec = "libvpx-vp9" if codec in ("copy", "libx264", "h264") else codec
        cmd += [
            "-c:v", video_codec, "-b:v", "0", "-crf", str(crf),
            "-deadline", "good", "-cpu-used", "4", "-c:a", "libopus",
        ]
    else:
        cmd += ["-c:v", codec, "-crf", str(crf), "-preset", "veryfast", "-c:a", "aac"]
    if not audio_only:
        if width and height:
            cmd += ["-vf", f"scale={width}:{height}"]
        elif width:
            cmd += ["-vf", f"scale={width}:-2"]
        elif height:
            cmd += ["-vf", f"scale=-2:{height}"]
    cmd += [str(output)]
    return cmd


def _fetch_media_to_temp(
    url: str, out_dir: Path, opts: DownloadOptions
) -> Path | None:
    """用 requests + DoH 解析把媒体下到临时文件; 失败返回 None。

    ffmpeg 使用自己的 DNS 解析, 无法继承 Python 侧的 DoH 补丁, 所以系统 DNS
    解析不了 CDN 域名时先由 Python 下载, 再把本地文件交给 ffmpeg。
    """
    from .dns import doh_getaddrinfo

    fd, name = tempfile.mkstemp(prefix=".crawler_media_", suffix=".bin", dir=str(out_dir))
    os.close(fd)
    dest = Path(name)
    session = opts.session()
    done = False
    try:
        cookie_header = opts.cookie
        if opts.cookie_file:
            file_cookies = load_cookie_dict(opts.cookie_file)
            if file_cookies:
                joined = "; ".join(f"{key}={value}" for key, value in file_cookies.items())
                cookie_header = f"{cookie_header}; {joined}" if cookie_header else joined
        # stealth 与 requests 两条路共用同一份合并后的 Cookie (含 --cookie)
        if cookie_header:
            session.headers["Cookie"] = cookie_header
        if opts.stealth != "off":
            resp = stealth_bridge.download(
                url,
                dest,
                headers=opts.headers,
                cookie=cookie_header,
                timeout=opts.timeout,
                backend=opts.stealth,
            )
            if resp is not None and resp.status < 400:
                content_type = resp.content_type.split(";")[0].strip().lower()
                if not content_type.startswith(("text/", "application/json", "application/xml")):
                    size = dest.stat().st_size
                    if size > 0:
                        log(f"[下载] stealth 下载完成 ({human_size(size)})。")
                        done = True
                        return dest
                dest.unlink(missing_ok=True)
        with doh_getaddrinfo():
            with session.get(
                url, stream=True, timeout=opts.timeout, allow_redirects=True
            ) as resp:
                if resp.status_code >= 400:
                    log(f"[提示] HTTP 下载失败 (status={resp.status_code})。")
                    return None
                content_type = (
                    (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
                )
                if content_type.startswith(("text/", "application/json", "application/xml")):
                    log(f"[提示] 返回内容不是媒体 (Content-Type: {content_type})。")
                    return None
                with dest.open("wb") as fh:
                    for chunk in resp.iter_content(chunk_size=256 * 1024):
                        if chunk:
                            fh.write(chunk)
        size = dest.stat().st_size
        if size <= 0:
            log("[提示] HTTP 下载内容为空。")
            return None
        log(f"[下载] HTTP 回退完成 ({human_size(size)})。")
        done = True
        return dest
    except Exception as exc:  # noqa: BLE001
        # stealth/requests/磁盘写入都可能抛不同异常, 统一转成回退失败
        log(f"[提示] HTTP 下载失败: {exc}")
        return None
    finally:
        session.close()
        if not done:
            dest.unlink(missing_ok=True)


# ============================ 命令: video ============================
def cmd_video(args: argparse.Namespace) -> None:
    sub = getattr(args, "vcmd", None)
    if sub == "download":
        video_download(args)
    elif sub == "merge":
        video_merge(args)
    elif sub in ("convert", "transcode"):
        video_convert(args)
    elif sub == "audio":
        video_audio(args)
    elif sub == "info":
        video_info(args)
    else:
        log("[提示] 请用 video download / merge / convert / audio / info 子命令。")


def video_download(args: argparse.Namespace) -> None:
    opts = DownloadOptions.from_args(args)
    video_download_urls(
        args.urls,
        opts,
        method=args.method,
        name=args.name,
        fmt=args.format,
        audio_only=args.audio_only,
        audio_format=args.audio_format,
        container=args.container,
        codec=args.codec,
        crf=args.crf,
        width=args.width,
        height=args.height,
        aac_adtstoasc=args.aac_adtstoasc,
    )


def _run_ffmpeg_with_progress(
    cmd: list[str], callback
) -> subprocess.CompletedProcess:
    kwargs = dict(
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        stdin=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
    )
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(cmd, **kwargs)
    duration = 0.0
    skipped = re.compile(
        r"^(?:frame|fps|stream_\d+_\d+_q|bitrate|total_size|out_time_us|"
        r"out_time_ms|out_time|dup_frames|drop_frames|speed|progress)="
    )

    def report(percent: float) -> None:
        try:
            callback(percent)
        except Exception:
            pass

    try:
        for raw in proc.stderr:
            line = raw.rstrip("\r\n")
            text = line.strip()
            if not text:
                continue
            match = re.search(
                r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text
            )
            if match:
                duration = (
                    int(match.group(1)) * 3600
                    + int(match.group(2)) * 60
                    + float(match.group(3))
                )
                log(line)
                continue
            match = re.match(r"out_time=(\d+):(\d+):(\d+(?:\.\d+)?)", text)
            if match:
                if duration > 0:
                    seconds = (
                        int(match.group(1)) * 3600
                        + int(match.group(2)) * 60
                        + float(match.group(3))
                    )
                    percent = max(0.0, min(99.0, seconds / duration * 100.0))
                    report(percent)
                continue
            if text.startswith("progress="):
                if text == "progress=end":
                    report(99.0)
                continue
            if skipped.match(text):
                continue
            log(line)
    finally:
        try:
            proc.stderr.close()
        except Exception:
            pass
    code = proc.wait()
    if code == 0:
        report(100.0)
    return subprocess.CompletedProcess(cmd, code)


def video_download_urls(
    urls: list[str],
    opts: DownloadOptions,
    *,
    method: str = "ffmpeg",
    name: str | None = None,
    fmt: str | None = None,
    audio_only: bool = False,
    audio_format: str = "mp3",
    container: str = "mp4",
    codec: str = "copy",
    crf: int = 23,
    width: int | None = None,
    height: int | None = None,
    aac_adtstoasc: bool = False,
) -> DownloadResult:
    """下载一组视频/音频链接 (ffmpeg 直链/m3u8 或 yt-dlp)。返回统一下载结果。

    proxy / timeout / retries / ua / speed_limit 作用于 yt-dlp 分支;
    ffmpeg 直链分支只使用 headers / cookie。
    """
    out_dir = Path(opts.out_dir).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)

    succeeded = failed = 0
    for url in urls:
        url_opts = opts.for_url(url)
        hdr_str = url_opts.ffmpeg_headers()
        temp_playlist: Path | None = None
        effective_url = url
        effective_method = method
        resolved: dict | None = None
        resolved_default_name: str | None = None
        try:
            recipe_match = None
            if not iqiyi_mod.is_iqiyi_url(url):
                try:
                    recipe_match = recipes_mod.load_recipe_for_url(url)
                except Exception:  # noqa: BLE001
                    recipe_match = None
            if recipe_match:
                session = url_opts.session()
                try:
                    resolved = recipes_mod.resolve_recipe(
                        url,
                        session,
                        recipe=recipe_match,
                        timeout=url_opts.timeout,
                        user_agent=url_opts.ua,
                        headers=url_opts.headers,
                    )
                except Exception as exc:  # noqa: BLE001
                    log(f"[配方] 解析失败: {exc}; 尝试原有下载方式 ...")
                finally:
                    session.close()
                if resolved:
                    inline = resolved.get("m3u8")
                    playlist_url = resolved.get("m3u8_url") or resolved.get("media_url")
                    if inline:
                        fd, playlist_name = tempfile.mkstemp(
                            prefix=".crawler_recipe_",
                            suffix=".m3u8",
                            dir=str(out_dir),
                        )
                        os.close(fd)
                        temp_playlist = Path(playlist_name)
                        temp_playlist.write_text(str(inline), encoding="utf-8")
                        effective_url = str(temp_playlist)
                    elif playlist_url:
                        effective_url = str(playlist_url)
                    else:
                        resolved = None
                        log("[配方] 接口未返回媒体地址, 尝试原有下载方式 ...")
                    if resolved:
                        effective_method = "ffmpeg"
                        title = str(resolved.get("title") or "").strip()
                        resolved_default_name = safe_name(title, "recipe_media")
                        log(
                            f"[配方] 已解析: {title or recipe_match.get('host')} "
                            f"({resolved.get('kind')})"
                        )
            elif iqiyi_mod.is_iqiyi_url(url):
                session = url_opts.session()
                try:
                    resolved = iqiyi_mod.resolve_iqiyi(
                        url,
                        session,
                        timeout=url_opts.timeout,
                        user_agent=url_opts.ua,
                    )
                except Exception as exc:  # noqa: BLE001
                    log(f"[爱奇艺] 播放接口解析失败: {exc}; 尝试原有下载方式 ...")
                finally:
                    session.close()
                if resolved:
                    inline = resolved.get("m3u8")
                    playlist_url = resolved.get("m3u8_url")
                    if inline:
                        fd, playlist_name = tempfile.mkstemp(
                            prefix=".crawler_iqiyi_",
                            suffix=".m3u8",
                            dir=str(out_dir),
                        )
                        os.close(fd)
                        temp_playlist = Path(playlist_name)
                        temp_playlist.write_text(str(inline), encoding="utf-8")
                        effective_url = str(temp_playlist)
                    elif playlist_url:
                        effective_url = str(playlist_url)
                    else:
                        resolved = None
                        log("[爱奇艺] 接口未返回播放列表, 尝试原有下载方式 ...")
                    if resolved:
                        effective_method = "ffmpeg"
                        resolved_default_name = safe_name(
                            str(resolved.get("title") or ""),
                            f"iqiyi_{resolved.get('tvid')}",
                        )
                        log(
                            f"[爱奇艺] 已解析: {resolved.get('title')} "
                            f"(tvid={resolved.get('tvid')})"
                        )

            out_name = name or resolved_default_name or name_from_url(url, "video")
            # 避免 URL 自带扩展名再拼一次 (如 a.mp4 -> a.mp4.mp4)
            stem, url_suffix = os.path.splitext(out_name)
            if stem and url_suffix.lstrip(".").lower() in _VIDEO_EXT:
                out_name = stem
            if effective_method == "yt-dlp":
                # 未指定 --name 时用视频标题命名, 避免所有下载都叫 video.mp4
                if name:
                    outtmpl = str(out_dir / (out_name + ".%(ext)s"))
                else:
                    outtmpl = str(out_dir / "%(title)s.%(ext)s")
                base_cmd = [
                    *ytdlp_command(),
                    "--no-playlist",
                    "--concurrent-fragments",
                    _YTDLP_CONCURRENT_FRAGMENTS,
                ]
                ffmpeg_bin = resolve_bin("ffmpeg")
                if ffmpeg_bin:
                    base_cmd += ["--ffmpeg-location", str(Path(ffmpeg_bin).parent)]
                if url_opts.cookies_from_browser:
                    base_cmd += ["--cookies-from-browser", url_opts.cookies_from_browser]
                if url_opts.cookie_file:
                    base_cmd += ["--cookies", normalize_cookie_file(url_opts.cookie_file)]
                if url_opts.proxy:
                    base_cmd += ["--proxy", url_opts.proxy]
                base_cmd += _ytdlp_header_args(url_opts)
                if url_opts.timeout:
                    base_cmd += ["--socket-timeout", str(url_opts.timeout)]
                if url_opts.retries:
                    base_cmd += ["--retries", str(url_opts.retries), "--fragment-retries", str(url_opts.retries)]
                if url_opts.ua and url_opts.ua != DEFAULT_UA:
                    base_cmd += ["--user-agent", url_opts.ua]
                if url_opts.speed_limit:
                    base_cmd += ["--limit-rate", _rate_text(url_opts.speed_limit)]
                if fmt:
                    base_cmd += ["-f", fmt]
                if audio_only:
                    base_cmd += ["-x", "--audio-format", audio_format]
                target_container = (container or "mp4").strip().lower().lstrip(".")
                if not audio_only and target_container != "mp4":
                    base_cmd += ["--merge-output-format", target_container]
                    if target_container in ("webm", "avi"):
                        base_cmd += ["--recode-video", target_container]
                    else:
                        base_cmd += ["--remux-video", target_container]
                base_cmd += ["-o", outtmpl]
                cmd = base_cmd + [effective_url]
            else:
                try:
                    ffmpeg = require_bin("ffmpeg")
                except RuntimeError as exc:
                    # 单个链接缺少 ffmpeg 不应中断整批 URL
                    log(f"[错误] {exc}")
                    failed += 1
                    continue
                target_container = (container or "mp4").strip().lower().lstrip(".")
                ext = target_container
                if audio_only:
                    ext = audio_format
                output = out_dir / f"{out_name}.{ext}"
                effective_codec = codec
                if (
                    not audio_only
                    and codec == "copy"
                    and target_container not in ("mp4", "m4v")
                ):
                    effective_codec = (
                        "libvpx-vp9" if target_container == "webm" else "libx264"
                    )

                def build(input_arg: str, with_headers: bool = True) -> list[str]:
                    lower_input = str(input_arg).lower()
                    local_playlist = lower_input.endswith(
                        (".m3u8", ".m3u")
                    ) and not lower_input.startswith(("http://", "https://"))
                    return _ffmpeg_media_command(
                        ffmpeg,
                        url_opts,
                        hdr_str,
                        input_arg,
                        output,
                        with_headers=with_headers,
                        audio_only=audio_only,
                        audio_format=audio_format,
                        codec=effective_codec,
                        crf=crf,
                        width=width,
                        height=height,
                        aac_adtstoasc=aac_adtstoasc,
                        input_protocol_whitelist=local_playlist,
                    )

                cmd = build(effective_url)
            log(f"\n[下载视频] {url}")

            def run_ffmpeg(command: list[str]) -> subprocess.CompletedProcess:
                progress = getattr(url_opts, "progress", None)
                if progress is not None:
                    return _run_ffmpeg_with_progress(command, progress)
                return run_command(command)

            result = run_ffmpeg(cmd)

            # ffmpeg 用自己的 DNS 解析, 无法使用 Python 的 DoH 补丁。
            # 直连失败时改用 requests 下载到临时文件, 再让 ffmpeg 处理本地文件。
            if result.returncode != 0 and effective_method != "yt-dlp" and _is_direct_http_media(effective_url):
                log("[提示] ffmpeg 直连失败, 改用 HTTP 客户端 (DoH 解析) 下载后转码 ...")
                temp_file = _fetch_media_to_temp(effective_url, out_dir, url_opts)
                if temp_file is not None:
                    try:
                        result = run_ffmpeg(build(str(temp_file), with_headers=False))
                    finally:
                        temp_file.unlink(missing_ok=True)

            # 站点要求 Cookie 时 (如抖音), 自动尝试从本机浏览器读取
            if result.returncode != 0 and effective_method == "yt-dlp" and not url_opts.cookies_from_browser and not url_opts.cookie_file:
                for browser in ("edge", "chrome", "firefox"):
                    if not _browser_available(browser):
                        continue
                    if _browser_running(browser):
                        log(f"[提示] {browser} 正在运行, Cookie 数据库被占用, 已跳过。请完全退出后重试。")
                        continue
                    log(f"[重试] 使用 {browser} 的 Cookie 重试 ...")
                    result = run_command(
                        base_cmd + ["--cookies-from-browser", browser, effective_url]
                    )
                    if result.returncode == 0:
                        break

            if result.returncode != 0:
                if effective_method == "yt-dlp":
                    log(f"[错误] yt-dlp 下载失败 (退出码 {result.returncode})。")
                    log("[提示] 该站点可能需要 Cookie 才能解析, 可任选其一:")
                    log("       1) 完全关闭浏览器后重试: --cookies-from-browser edge")
                    log("       2) 用浏览器扩展导出 cookies.txt 或 JSON: --cookies-file cookies.txt")
                    log("       注: Edge/Chrome 新版 Cookie 为 App-Bound 加密, 解密失败时请用方案 2。")
                else:
                    log(f"[错误] 下载失败 (退出码 {result.returncode})。若是 m3u8 的 AAC 问题, 试试 --aac-adtstoasc。")
            else:
                log("[完成] 下载成功。")
            if result.returncode == 0:
                succeeded += 1
            else:
                failed += 1
        finally:
            if temp_playlist is not None:
                temp_playlist.unlink(missing_ok=True)

    return DownloadResult(failed == 0 and succeeded > 0, succeeded, failed)


def music_download(
    urls: list[str],
    opts: DownloadOptions,
    *,
    audio_format: str = "mp3",
    audio_quality: str = "0",
    playlist: bool = False,
    name: str | None = None,
    source_format: str | None = None,
    embed_metadata: bool = True,
    embed_thumbnail: bool = True,
    write_thumbnail: bool = False,
    archive: str | None = None,
    detect_preview: bool = True,
) -> DownloadResult:
    """用 yt-dlp 下载音乐, 提取音频并写入标签/封面。"""
    if getattr(opts, "cookie_profiles", None) and urls:
        groups = {}
        for url in urls:
            resolved = opts.for_url(url)
            if resolved is opts:
                resolved = replace(opts, cookie_profiles={})
            key = (
                resolved.cookie,
                resolved.cookie_file,
                resolved.cookies_from_browser,
            )
            groups.setdefault(key, [resolved, []])[1].append(url)
        if len(groups) > 1:
            ok = True
            succeeded = failed = 0
            for resolved, group_urls in groups.values():
                result = music_download(
                    group_urls,
                    resolved,
                    audio_format=audio_format,
                    audio_quality=audio_quality,
                    playlist=playlist,
                    name=name,
                    source_format=source_format,
                    embed_metadata=embed_metadata,
                    embed_thumbnail=embed_thumbnail,
                    write_thumbnail=write_thumbnail,
                    archive=archive,
                    detect_preview=detect_preview,
                )
                succeeded += result.succeeded
                failed += result.failed
                ok = ok and result.ok
            return DownloadResult(ok, succeeded, failed)
        opts = next(iter(groups.values()))[0]
    if not ensure_ytdlp():
        return DownloadResult(False)
    ffmpeg_bin = resolve_bin("ffmpeg")
    if not ffmpeg_bin:
        log("[错误] 音乐下载需要 ffmpeg, 请先运行: python CrawlerTool.py config --autodetect")
        return DownloadResult(False)

    out_dir = Path(opts.out_dir).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)

    if name:
        if playlist:
            outtmpl = str(
                out_dir
                / safe_name(name, "music")
                / "%(playlist_index)02d - %(title)s.%(ext)s"
            )
        else:
            outtmpl = str(out_dir / (safe_name(name, "music") + ".%(ext)s"))
    elif playlist:
        outtmpl = str(
            out_dir
            / "%(playlist_title,album,artist,uploader)s"
            / "%(playlist_index)02d - %(title)s.%(ext)s"
        )
    else:
        outtmpl = str(out_dir / "%(artist,uploader,channel)s - %(title)s.%(ext)s")

    base_cmd = ytdlp_command()
    base_cmd += ["--yes-playlist"] if playlist else ["--no-playlist"]
    base_cmd += ["--concurrent-fragments", _YTDLP_CONCURRENT_FRAGMENTS]
    base_cmd += ["--ffmpeg-location", str(Path(ffmpeg_bin).parent)]
    if opts.cookies_from_browser:
        base_cmd += ["--cookies-from-browser", opts.cookies_from_browser]
    if opts.cookie_file:
        base_cmd += ["--cookies", normalize_cookie_file(opts.cookie_file)]
    if opts.proxy:
        base_cmd += ["--proxy", opts.proxy]
    base_cmd += _ytdlp_header_args(opts)
    if opts.ua and opts.ua != DEFAULT_UA:
        base_cmd += ["--user-agent", opts.ua]
    if opts.timeout:
        base_cmd += ["--socket-timeout", str(opts.timeout)]
    if opts.retries:
        base_cmd += ["--retries", str(opts.retries), "--fragment-retries", str(opts.retries)]
    if opts.speed_limit:
        base_cmd += ["--limit-rate", _rate_text(opts.speed_limit)]
    base_cmd += ["-f", source_format or "bestaudio/best", "-x", "--audio-format", audio_format]
    if audio_quality and audio_format in ("mp3", "m4a", "opus"):
        base_cmd += ["--audio-quality", str(audio_quality)]
    if embed_metadata:
        base_cmd += ["--embed-metadata"]
    if embed_thumbnail or write_thumbnail:
        base_cmd += ["--convert-thumbnails", "jpg"]
    if embed_thumbnail and audio_format in ("mp3", "m4a", "flac"):
        base_cmd += ["--embed-thumbnail"]
    if write_thumbnail:
        base_cmd += ["--write-thumbnail"]
    if archive:
        archive_path = Path(archive).expanduser()
        archive_path.parent.mkdir(parents=True, exist_ok=True)
        base_cmd += ["--download-archive", str(archive_path)]
    # 始终记录实际落盘文件: 既用于试听片段检测, 也用于统计真实成功数量
    fd, info_name = tempfile.mkstemp(prefix="crawler_music_", suffix=".txt")
    os.close(fd)
    info_path = Path(info_name)
    base_cmd += [
        "--print-to-file",
        "after_move:%(duration)s\x1f%(filepath)s\x1f%(title)s",
        str(info_path),
    ]
    base_cmd += ["--windows-filenames", "--no-overwrites", "-o", outtmpl]
    urls = [normalize_music_url(url) for url in urls]
    cmd = base_cmd + urls

    log(f"\n[音乐] 下载 {len(urls)} 个链接 -> {out_dir}")
    log(
        f"       格式: {audio_format} | 质量: {audio_quality or '默认'} | "
        f"播放列表: {'是' if playlist else '否'}"
    )
    result = run_command(cmd)

    has_qq_urls = any(_is_qq_music_url(url) for url in urls)
    retry_with_browser = (
        result.returncode != 0
        and not opts.cookies_from_browser
        and (
            not opts.cookie_file
            or (
                has_qq_urls
                and _qq_music_cookie_status(opts)[0]
                in ("no_qq_domain", "missing_login")
            )
        )
    )
    tried_browser = False
    if retry_with_browser:
        for browser in ("edge", "chrome", "firefox"):
            if not _browser_available(browser):
                continue
            if _browser_running(browser):
                log(f"[提示] {browser} 正在运行, Cookie 数据库被占用, 已跳过。请完全退出后重试。")
                continue
            tried_browser = True
            log(f"[重试] 使用 {browser} 的 Cookie 重试 ...")
            result = run_command(
                base_cmd + ["--cookies-from-browser", browser] + urls
            )
            if result.returncode == 0:
                break

    if result.returncode != 0:
        log(f"[错误] 音乐下载失败 (退出码 {result.returncode})。")
        if has_qq_urls:
            _log_qq_music_cookie_hint(opts, tried_browser)
        else:
            log("[提示] 该站点可能需要 Cookie 才能解析, 可任选其一:")
            log("       1) 完全关闭浏览器后重试: --cookies-from-browser edge")
            log("       2) 用浏览器扩展导出 cookies.txt 或 JSON: --cookies-file cookies.txt")
            log("       注: Spotify/Apple Music/Tidal 等有 DRM, 不支持直接下载; 请用 YouTube Music/SoundCloud/Bandcamp 等。")
        info_path.unlink(missing_ok=True)
        return DownloadResult(False)
    log("[完成] 音乐下载成功。")
    succeeded = 0
    try:
        if detect_preview:
            _warn_preview_clips(info_path)
        try:
            text = info_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        succeeded = sum(1 for line in text.splitlines() if line.strip())
    finally:
        info_path.unlink(missing_ok=True)
    if succeeded <= 0:
        succeeded = len(urls)
    return DownloadResult(True, succeeded, 0)


def cmd_music(args: argparse.Namespace) -> None:
    opts = DownloadOptions.from_args(args, out_dir=args.output)
    music_download(
        args.urls,
        opts,
        audio_format=args.audio_format,
        audio_quality=args.quality,
        playlist=args.playlist,
        name=args.name,
        source_format=args.source_format,
        embed_metadata=not args.no_metadata,
        embed_thumbnail=not args.no_cover,
        write_thumbnail=args.write_cover,
        archive=args.archive,
        detect_preview=not args.no_preview_check,
    )


def _same_media_path(first, second) -> bool:
    try:
        return os.path.normcase(os.path.abspath(str(first))) == os.path.normcase(
            os.path.abspath(str(second))
        )
    except OSError:
        return str(first) == str(second)


def _remove_failed_output(output: Path, sources) -> None:
    try:
        for src in sources:
            if _same_media_path(output, src):
                return
        if output.exists():
            output.unlink()
    except OSError:
        pass


def video_merge(args: argparse.Namespace) -> None:
    ffmpeg = require_bin("ffmpeg")
    output = Path(args.output).expanduser()
    if any(_same_media_path(src, output) for src in args.files):
        log(f"[错误] 输出文件不能覆盖输入视频: {output}")
        return
    output.parent.mkdir(parents=True, exist_ok=True)
    preset = getattr(args, "preset", "veryfast") or "veryfast"
    if videoproc_mod.available():
        try:
            result = videoproc_mod.run_merge(
                args.files,
                output,
                reencode=bool(args.reencode),
                crf=getattr(args, "crf", 23),
                preset=preset,
                ffmpeg=ffmpeg,
            )
        except (OSError, RuntimeError):
            result = None
        if result is not None and result.returncode == 0:
            log(f"[合并] {len(args.files)} 个文件 -> {output}")
            log("[完成] 合并成功。")
            return
        if result is not None:
            log("[回退] C++ 合并失败，改用 ffmpeg 重试。")
    # mkdtemp 保证并发合并时临时目录不会因秒级时间戳相同而碰撞
    tmp_dir = Path(tempfile.mkdtemp(prefix=".crawlertool_merge_", dir=str(output.parent)))
    try:
        inputs = list(args.files)
        if args.reencode:
            new_inputs = []
            for i, src in enumerate(inputs):
                ts = tmp_dir / f"seg_{i}.ts"
                log(f"[转码] {src} -> ts")
                cmd = [
                    ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-nostats",
                    "-i", src,
                    "-c:v", "libx264", "-preset", preset, "-crf", str(args.crf),
                    "-c:a", "aac", "-b:a", "128k",
                    "-f", "mpegts", str(ts),
                ]
                if run_command(cmd).returncode != 0:
                    log(f"[错误] 转码失败: {src}")
                    return
                new_inputs.append(ts)
            inputs = new_inputs
        list_file = tmp_dir / "list.txt"
        list_file.write_text(
            "".join(f"file '{str(Path(p).resolve()).replace(chr(92), '/')}'\n" for p in inputs),
            encoding="utf-8",
        )
        cmd = [
            ffmpeg, "-y", "-f", "concat", "-safe", "0",
            "-hide_banner", "-loglevel", "error", "-nostats",
            "-i", str(list_file), "-c", "copy",
        ]
        if output.suffix.lower() in (".mp4", ".mov", ".m4a"):
            cmd += ["-bsf:a", "aac_adtstoasc", "-movflags", "+faststart"]
        cmd += [str(output)]
        log(f"[合并] {len(inputs)} 个文件 -> {output}")
        result = run_command(cmd)
        if result.returncode == 0:
            log("[完成] 合并成功。")
        else:
            _remove_failed_output(output, args.files)
            log("[错误] 合并失败。")
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def video_convert(args: argparse.Namespace) -> None:
    ffmpeg = require_bin("ffmpeg")
    output = Path(args.output).expanduser()
    if _same_media_path(args.input, output):
        log(f"[错误] 输出文件不能覆盖输入视频: {output}")
        return
    output.parent.mkdir(parents=True, exist_ok=True)
    preset = getattr(args, "preset", "veryfast") or "veryfast"
    audio_bitrate = getattr(args, "audio_bitrate", "128k") or "128k"
    if videoproc_mod.available():
        try:
            result = videoproc_mod.run_convert(
                args.input,
                output,
                codec=getattr(args, "codec", "libx264"),
                crf=getattr(args, "crf", 23),
                preset=preset,
                width=getattr(args, "width", 0) or 0,
                height=getattr(args, "height", 0) or 0,
                fps=getattr(args, "fps", 0) or 0,
                no_audio=bool(getattr(args, "no_audio", False)),
                audio_bitrate=audio_bitrate,
                ffmpeg=ffmpeg,
            )
        except (OSError, RuntimeError):
            result = None
        if result is not None and result.returncode == 0:
            log(f"[转码] {args.input} -> {output}")
            log("[完成] 转码成功。")
            return
        if result is not None:
            log("[回退] C++ 转码失败，改用 ffmpeg 重试。")
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-nostats",
        "-i", args.input, "-c:v", args.codec,
    ]
    if str(args.codec).lower() != "copy":
        cmd += ["-crf", str(args.crf), "-preset", preset]
    if args.width and args.height:
        cmd += ["-vf", f"scale={args.width}:{args.height}"]
    elif args.width:
        cmd += ["-vf", f"scale={args.width}:-2"]
    elif args.height:
        cmd += ["-vf", f"scale=-2:{args.height}"]
    if args.fps:
        cmd += ["-r", str(args.fps)]
    cmd += ["-an"] if args.no_audio else ["-c:a", "aac", "-b:a", audio_bitrate]
    cmd += [str(output)]
    log(f"[转码] {args.input} -> {output}")
    result = run_command(cmd)
    if result.returncode == 0:
        log("[完成] 转码成功。")
    else:
        _remove_failed_output(output, [args.input])
        log("[错误] 转码失败。")


def video_audio(args: argparse.Namespace) -> None:
    ffmpeg = require_bin("ffmpeg")
    output = Path(args.output).expanduser()
    output.parent.mkdir(parents=True, exist_ok=True)
    codec = {"mp3": "libmp3lame", "m4a": "aac", "wav": "pcm_s16le", "flac": "flac"}.get(
        getattr(args, "format", "")
    )
    if not codec:
        log(f"[错误] 不支持的音频格式: {getattr(args, 'format', '')}")
        return
    cmd = [ffmpeg, "-y", "-i", args.input, "-vn", "-c:a", codec]
    if args.format == "mp3":
        cmd += ["-b:a", args.bitrate]
    elif args.format == "m4a":
        cmd += ["-b:a", args.bitrate]
    cmd += [str(output)]
    log(f"[提取音频] {args.input} -> {output}")
    result = run_command(cmd)
    log("[完成] 提取成功。" if result.returncode == 0 else "[错误] 提取失败。")


def video_info(args: argparse.Namespace) -> None:
    ffprobe = require_bin("ffprobe")
    cmd = [
        ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(args.input)
    ]
    result = run_command(cmd, capture=True)
    if result.returncode != 0:
        log(f"[错误] ffprobe 失败: {result.stderr.strip()}")
        return
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        log(f"[错误] 解析 ffprobe 输出失败: {exc}")
        return
    def as_float(value) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0

    def as_int(value) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return 0

    fmt = data.get("format")
    if not isinstance(fmt, dict):
        fmt = {}
    log(f"文件: {args.input}")
    log(f"时长: {as_float(fmt.get('duration')):.1f} 秒")
    log(f"大小: {human_size(as_int(fmt.get('size')))}")
    log(f"码率: {human_size(as_int(fmt.get('bit_rate')))}/s")
    log("流信息:")
    streams = data.get("streams")
    if not isinstance(streams, list):
        streams = []
    for stream in streams:
        if not isinstance(stream, dict):
            continue
        kind = stream.get("codec_type")
        codec = stream.get("codec_name")
        if kind == "video":
            log(f"  [视频] {codec}  {stream.get('width')}x{stream.get('height')}  "
                f"{stream.get('r_frame_rate')} fps")
        elif kind == "audio":
            log(f"  [音频] {codec}  {stream.get('sample_rate')} Hz  "
                f"{stream.get('channels')} 声道")
        else:
            log(f"  [{kind}] {codec}")



def _ytdlp_candidates() -> list[Path]:
    """yt-dlp 可执行文件的候选位置 (数据目录/bin / 程序目录 / bin / 随包目录)。"""
    names = ("yt-dlp.exe", "yt-dlp")
    dirs = (DATA_DIR / "bin", APP_DIR, APP_DIR / "bin", BUNDLE_DIR, BUNDLE_DIR / "bin")
    return [base / name for base in dirs for name in names]


def ytdlp_available() -> bool:
    """yt-dlp 是否可用: Python 模块, 或同目录/PATH 里的 yt-dlp 可执行文件。"""
    if _module_available("yt_dlp"):
        return True
    if any(path.is_file() for path in _ytdlp_candidates()):
        return True
    return shutil.which("yt-dlp") is not None


def ytdlp_command() -> list[str]:
    """返回调用 yt-dlp 的命令前缀; 打包成 exe 后只用外部 yt-dlp.exe。"""
    for candidate in _ytdlp_candidates():
        if candidate.is_file():
            return [str(candidate)]
    if getattr(sys, "frozen", False):
        found = shutil.which("yt-dlp")
        if found:
            return [found]
        # 让调用处的 returncode/异常暴露问题, 而不是重新启动自身
        return ["yt-dlp"]
    return [sys.executable, "-m", "yt_dlp"]


def ensure_ytdlp() -> bool:
    """检查 yt-dlp 是否可用 (不自动安装, 便于打包)。"""
    if ytdlp_available():
        return True
    log("[依赖] 未找到 yt-dlp, 无法下载视频/音乐。")
    if getattr(sys, "frozen", False):
        log("       请下载 yt-dlp.exe 放到程序同目录:")
        log("       https://github.com/yt-dlp/yt-dlp/releases/latest")
    else:
        log("       请先安装: python -m pip install -r requirements.txt")
    log("       或: python -m pip install yt-dlp")
    return False


