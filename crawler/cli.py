"""命令行: config/deps 子命令、auto 子命令、参数解析与 main 入口。"""
from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

from . import core
from .core import (
    CONFIG_FILE,
    DEFAULT_CONFIG,
    DEFAULT_UA,
    DownloadOptions,
    _KIND_LABELS,
    _REQUIRED,
    __version__,
    _module_available,
    download,
    human_size,
    load_config,
    resolve_bin,
    safe_name,
    save_config,
)
from .douyin import (
    douyin_download_batch,
    douyin_extract,
    douyin_save_images,
    douyin_sec_uid,
    douyin_user_videos,
    douyin_user_videos_headless,
)
from .downloader import cmd_file, parse_rate
from .images import cmd_images
from . import bilibili
from .media import (
    cmd_music,
    cmd_video,
    ensure_ytdlp,
    video_download_urls,
    ytdlp_available,
)
from .web import (
    _is_douyin,
    _is_drm_music_site,
    _is_music_site,
    _is_video_site,
    analyze_url,
    first_url,
    scrape_page_media,
)


def log(msg: str) -> None:
    """转发到 core.log, 便于统一打补丁。"""
    core.log(msg)

__all__ = [
    "cmd_config",
    "cmd_deps",
    "cmd_auto",
    "build_parser",
    "main",
]


# ============================ 命令: config / deps ============================
def cmd_config(args: argparse.Namespace) -> None:
    cfg = load_config()
    if args.autodetect:
        for name in DEFAULT_CONFIG:
            cfg[name] = resolve_bin(name, {}) or ""  # 跳过手动配置, 纯自动探测
        save_config(cfg)
        log("[配置] 已自动探测并保存。")
    changed = False
    for name in DEFAULT_CONFIG:
        value = getattr(args, name, None)
        if value:
            cfg[name] = value
            changed = True
    if changed:
        save_config(cfg)
    log("当前 ffmpeg 工具配置:")
    for name in DEFAULT_CONFIG:
        resolved = resolve_bin(name, cfg)
        state = resolved if resolved else "未找到"
        log(f"  {name:<8}: {state}")
    log(f"配置文件: {CONFIG_FILE}")


def cmd_deps(_args: argparse.Namespace) -> None:
    log("检查第三方库:")
    missing: list[str] = []
    for mod, pkg in _REQUIRED.items():
        ok = _module_available(mod)
        log(f"  {pkg:<18}: {'已安装' if ok else '缺失'}")
        if not ok:
            missing.append(pkg)
    ytdlp_ok = ytdlp_available()
    log(f"  {'yt-dlp':<18}: {'已安装' if ytdlp_ok else '缺失'}")
    if not ytdlp_ok:
        missing.append("yt-dlp")
    if missing:
        log(f"缺少: {', '.join(missing)}")
        if getattr(sys, "frozen", False):
            log("打包版: 把 yt-dlp.exe 放到程序同目录即可 (无需安装 Python)。")
            log("下载地址: https://github.com/yt-dlp/yt-dlp/releases/latest")
        else:
            log("安装命令: python -m pip install -r requirements.txt")
    else:
        log("全部依赖就绪。")
    ffmpeg = resolve_bin("ffmpeg")
    log(f"ffmpeg: {ffmpeg or '未找到 (请运行 config --autodetect, 或放到程序同目录)'}")



def cmd_auto(args: argparse.Namespace) -> None:
    opts = DownloadOptions.from_args(args)
    session = opts.session()
    out_dir = opts.out_dir

    for raw in args.urls:
        # 支持直接粘贴抖音分享口令: 自动取出其中的短链
        url = first_url(raw) or raw.strip()
        log(f"\n[分析] {url}")
        try:
            info = analyze_url(url, session, args.timeout)
        except Exception as exc:  # noqa: BLE001
            log(f"[错误] 无法访问网址: {exc}")
            continue

        url_opts = opts

        kind = info["kind"]
        size_text = human_size(info["size"]) if info["size"] else "未知"
        log(f"       类型: {_KIND_LABELS.get(kind, kind)}")
        log(f"       Content-Type: {info['content_type'] or '未知'}")
        log(f"       大小: {size_text}")
        log(f"       文件名: {info['filename']}")

        if _is_drm_music_site(info["final_url"]):
            log("[提示] 该音乐站点有 DRM 保护, yt-dlp 无法直接下载。")
            log("       请改用 YouTube Music / SoundCloud / Bandcamp / Mixcloud 等来源。")
            continue

        music_site = _is_music_site(info["final_url"]) and args.method != "ffmpeg"
        if music_site and not args.images_only:
            log("       [音乐] 检测到音乐站点, 将按音频下载 (含标签/封面)")

        # bilibili 合集 / 多 P: 展开后逐个用 yt-dlp 下载
        if not args.images_only and bilibili.is_bilibili(info["final_url"]):
            collection = None
            collection_count = getattr(args, "collection", None)
            collection_mode = collection_count is not None
            expand_limit = (collection_count or 0) if collection_mode else args.limit
            try:
                collection = bilibili.expand(
                    info["final_url"],
                    session,
                    args.timeout,
                    stealth=getattr(args, "stealth", "auto"),
                    limit=expand_limit,
                    expand_season=collection_mode,
                )
            except Exception as exc:  # noqa: BLE001
                log(f"[bilibili] 合集解析失败: {exc}")
            if collection and collection["kind"] in ("collection", "multi"):
                videos = collection["videos"]
                log(
                    f"       [bilibili] {'合集' if collection['kind'] == 'collection' else '多 P'}"
                    f"「{collection['title']}」共 {len(videos)} 个视频"
                )
                if args.dry_run:
                    for video in videos:
                        log(f"         {video['index']:02d}. {video['title']}  {video['url']}")
                    continue
                ensure_ytdlp()
                result = bilibili.download_collection(
                    collection,
                    url_opts,
                    workers=max(1, int(getattr(args, "workers", 1) or 1)),
                    audio_only=args.audio_only,
                    audio_format=args.audio_format,
                    fmt=getattr(args, "fmt", None),
                )
                log(f"[bilibili] 合集下载完成: 成功 {result.succeeded}, 失败 {result.failed}")
                continue
            if collection and collection["kind"] == "single":
                log(f"       [bilibili] 单个视频: {collection['title']}")
                if not args.dry_run:
                    ensure_ytdlp()
                    single = bilibili.download_single(
                        collection,
                        url_opts,
                        name=args.name,
                        audio_only=args.audio_only,
                        audio_format=args.audio_format,
                        fmt=getattr(args, "fmt", None),
                    )
                    log(f"[bilibili] 下载完成: 成功 {single.succeeded}, 失败 {single.failed}")
                    continue

        # 抖音主页: 批量下载该用户的作品
        if _is_douyin(info["final_url"]) and not args.images_only:
            sec_uid = douyin_sec_uid(info["final_url"])
            if sec_uid:
                limit = max(0, int(getattr(args, "douyin_limit", 0) or 0))
                has_cookie = bool(url_opts.cookie_file or url_opts.cookie)
                log(f"       [抖音] 主页批量下载 (数量: {'全部' if not limit else limit})")
                videos = []
                if has_cookie:
                    videos = douyin_user_videos(
                        sec_uid,
                        session,
                        cookie_file=url_opts.cookie_file,
                        cookie=url_opts.cookie,
                        timeout=args.timeout,
                        limit=limit,
                    )
                if not videos:
                    if has_cookie:
                        log("[抖音] 接口被限制, 改用无头 Edge 渲染主页 ...")
                    else:
                        log("[抖音] 未提供 Cookie, 直接用无头 Edge 渲染主页 ...")
                    videos = douyin_user_videos_headless(
                        sec_uid,
                        limit=limit,
                        cookie_file=url_opts.cookie_file,
                        cookie=url_opts.cookie,
                        stealth_js=getattr(args, "stealth_js", False),
                        headless=not getattr(args, "browser_visible", False),
                        profile_dir=getattr(args, "browser_profile", None),
                        fingerprint=getattr(args, "fingerprint", "auto"),
                    )
                if not videos:
                    log("[提示] 未取到主页作品列表: 接口需要签名, 无头浏览器也未拿到。")
                    log("       被安全验证拦截时加 --browser-visible 手动完成一次验证后重试。")
                    log("       也可把主页里要下载的视频链接一起粘贴给 auto (支持一次多个网址)。")
                    continue
                log(f"[抖音] 共 {len(videos)} 个作品")
                if args.dry_run:
                    for idx, item in enumerate(videos, 1):
                        log(f"       {idx:03d}. {item['title']}  ({item['aweme_id']})")
                    log("       [dry-run] 仅分析, 不下载。")
                    continue
                done, skipped = douyin_download_batch(
                    videos,
                    session,
                    url_opts,
                    workers=getattr(args, "douyin_workers", 4),
                    cookie_file=url_opts.cookie_file,
                    cookie=url_opts.cookie,
                    timeout=args.timeout,
                    videos_only=args.videos_only,
                    audio_only=args.audio_only,
                    audio_format=args.audio_format,
                )
                log(f"[抖音] 主页下载完成: 成功 {done}/{len(videos)}"
                    + (f", 跳过 {skipped} 个图文" if skipped else ""))
                continue

        # 抖音网页接口需要 a_bogus / x-secsdk 签名, 优先用移动端分享页解析
        douyin_info = None
        if _is_douyin(info["final_url"]) and kind in ("page", "video") and not args.images_only:
            stealth_mode = getattr(args, "stealth", "auto")
            anonymous = not url_opts.cookie_file and not url_opts.cookie
            if anonymous and stealth_mode != "off":
                log("       [抖音] 未提供 Cookie, 先尝试匿名解析分享页 ...")
            douyin_info = douyin_extract(
                info["final_url"],
                session,
                cookie_file=url_opts.cookie_file,
                cookie=url_opts.cookie,
                timeout=args.timeout,
                stealth=stealth_mode,
                headless=not getattr(args, "browser_visible", False),
                profile_dir=getattr(args, "browser_profile", None),
                fingerprint=getattr(args, "fingerprint", "auto"),
            )
            if douyin_info:
                log(f"       [抖音] 已解析: {douyin_info['title']}")
            elif anonymous:
                if stealth_mode == "off":
                    log("[提示] 匿名解析需要 stealth, 当前是 --stealth off。")
                    log("       去掉 --stealth off, 或加 --cookies-file / --cookie 后重试。")
                else:
                    log("[提示] 匿名解析失败 (作品可能被风控, 或该作品需要 Cookie)。")
                    log("       稍后重试, 或加 --cookies-file <JSON 或 cookies.txt> / --cookie '...'。")
                continue
            else:
                log("[提示] 抖音分享页解析失败, 尝试 yt-dlp ...")

        # auto: 音乐/视频站优先用 yt-dlp, 其余走 ffmpeg 直链
        method = args.method
        if method == "auto":
            if music_site:
                method = "yt-dlp"
            else:
                method = "yt-dlp" if _is_video_site(info["final_url"]) else "ffmpeg"
        if douyin_info:
            pass
        elif music_site and kind in ("video", "stream", "page"):
            log("       策略: 音乐下载 (yt-dlp 提取音频 + 标签/封面)")
        elif method == "yt-dlp" and kind in ("video", "stream", "page"):
            log(f"       策略: yt-dlp ({_KIND_LABELS.get(kind, kind)})")
        elif kind in ("video", "stream"):
            log("       策略: ffmpeg 直链下载")
        elif kind == "page":
            log("       策略: 解析网页中的图片/视频")

        if args.dry_run:
            log("       [dry-run] 仅分析, 不下载。")
            continue

        if music_site and kind in ("video", "stream", "page"):
            download(
                "music",
                [info["final_url"]],
                url_opts,
                audio_format=args.audio_format,
                audio_quality=args.audio_quality,
                playlist=args.playlist,
                name=args.name,
            )
            continue

        if douyin_info:
            images = douyin_info.get("images") or []
            if images and not args.videos_only:
                log(f"       策略: 抖音图文作品 ({len(images)} 张图片)")
                post_dir = url_opts.out_dir / safe_name(
                    args.name or douyin_info["title"], f"douyin_{douyin_info['aweme_id']}"
                )
                image_opts = replace(
                    url_opts, headers={**url_opts.headers, "Referer": "https://www.douyin.com/"}
                )
                saved = douyin_save_images(images, post_dir, image_opts)
                log(f"[抖音] 图文下载完成: {saved}/{len(images)} -> {post_dir}")
                continue
            log("       策略: 抖音分享页解析 (play 接口)")
            name = safe_name(args.name or douyin_info["title"], f"douyin_{douyin_info['aweme_id']}")
            for play_url in (
                douyin_info["play_url"],
                douyin_info["play_720_url"],
                douyin_info["playwm_url"],
            ):
                if not play_url:
                    continue
                if video_download_urls(
                    [play_url],
                    replace(url_opts, headers={**url_opts.headers, "Referer": "https://www.douyin.com/"}),
                    method="ffmpeg",
                    name=name,
                    audio_only=args.audio_only,
                    audio_format=args.audio_format,
                ):
                    break
                log("[提示] 该播放地址失败, 尝试备用地址 ...")
            continue

        try:
            if kind == "image":
                if args.videos_only:
                    log("[跳过] 指定了 --videos-only, 不下载图片。")
                    continue
                download(
                    "images",
                    [info["final_url"]],
                    replace(url_opts, workers=1),
                )
            elif kind in ("video", "stream"):
                if args.images_only:
                    log("[跳过] 指定了 --images-only, 不下载视频。")
                    continue
                if method == "yt-dlp" and not ensure_ytdlp():
                    log("[提示] yt-dlp 不可用, 改用 ffmpeg 直链下载。")
                    method = "ffmpeg"
                is_stream = kind == "stream" or info["filename"].lower().endswith((".m3u8", ".mpd"))
                video_download_urls(
                    [info["final_url"]],
                    url_opts,
                    method=method,
                    name=args.name,
                    audio_only=args.audio_only,
                    audio_format=args.audio_format,
                    aac_adtstoasc=is_stream,
                )
            elif kind == "page":
                if method == "yt-dlp" and not args.images_only and ensure_ytdlp():
                    video_download_urls(
                        [info["final_url"]],
                        url_opts,
                        method="yt-dlp",
                        name=args.name,
                        audio_only=args.audio_only,
                        audio_format=args.audio_format,
                    )
                else:
                    scrape_page_media(info["final_url"], session, url_opts, args)
            else:
                download(
                    "file",
                    [info["final_url"]],
                    url_opts,
                    target=out_dir / info["filename"],
                )
        except Exception as exc:  # noqa: BLE001
            log(f"[错误] 处理失败: {exc}")


# ============================ 命令行解析 ============================
def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-H", "--header", action="append", default=[], help="自定义 HTTP 头, 可多次, 如 -H 'Referer: https://x.com'")
    common.add_argument("--cookie", default=None, help="Cookie 字符串")
    common.add_argument("--proxy", default=None, help="代理, 如 http://127.0.0.1:7890")
    common.add_argument("--timeout", type=float, default=30, help="超时秒数 (默认 30)")
    common.add_argument("--retries", type=int, default=3, help="失败重试次数 (默认 3)")
    common.add_argument("--ua", default=DEFAULT_UA, help="自定义 User-Agent")
    common.add_argument(
        "--speed-limit",
        type=parse_rate,
        default=0,
        metavar="RATE",
        help="下载限速, 如 500K / 2M / 1.5MB (0 不限; 所有下载命令有效)",
    )
    common.add_argument(
        "--stealth",
        choices=("auto", "curl_cffi", "exe", "off"),
        default="auto",
        help="TLS 指纹后端: auto(默认, 优先 curl_cffi)/curl_cffi/exe/off",
    )
    common.add_argument(
        "--stealth-js",
        action="store_true",
        help="无头浏览器注入反检测 JS (实验, 可能影响抖音渲染)",
    )
    common.add_argument(
        "--browser-visible",
        action="store_true",
        help="抖音主页枚举时显示浏览器窗口, 便于手动完成安全验证 (验证结果会保存到持久配置)",
    )
    common.add_argument(
        "--browser-profile",
        default=None,
        metavar="DIR",
        help="浏览器持久配置目录 (默认 LOCALAPPDATA/CrawlerTool/browser-profile)",
    )
    common.add_argument(
        "--fingerprint",
        choices=("auto", "windows", "macos", "linux", "off"),
        default="auto",
        help="无头浏览器设备指纹: auto(跟随本机系统)/windows/macos/linux/off",
    )

    parser = argparse.ArgumentParser(
        prog=Path(sys.executable).name if getattr(sys, "frozen", False) else "CrawlerTool.py",
        description="通用下载/爬虫 CLI 工具 (视频音频 + 音乐 + ffmpeg、多线程文件、图片批量)",
        epilog=(
            "示例:\n"
            "  python CrawlerTool.py auto https://example.com/xxx -o D:\\out\n"
            "  python CrawlerTool.py https://example.com/xxx        # 直接传网址 = auto\n"
            "  python CrawlerTool.py https://x.com/a.mp4 --dry-run  # 只分析类型\n"
            "  python CrawlerTool.py file https://example.com/big.zip -n 16 --speed-limit 2M -o D:\\down\n"
            "  python CrawlerTool.py images https://example.com/album -o D:\\pics -n 12\n"
            "  python CrawlerTool.py video download https://x.com/a.m3u8 -o D:\\v --name movie\n"
            "  python CrawlerTool.py video download URL --audio-only --audio-format mp3\n"
            "  python CrawlerTool.py music https://soundcloud.com/artist/track -o D:\\music\n"
            "  python CrawlerTool.py music \"https://music.youtube.com/playlist?list=xxx\" --playlist -o D:\\music\n"
            "  python CrawlerTool.py https://music.youtube.com/watch?v=xxx  # auto 自动按音乐下载\n"
            "  python CrawlerTool.py \"https://www.douyin.com/video/xxx\" -o D:\\v --cookies-file douyin.json\n"
            "  python CrawlerTool.py \"https://v.douyin.com/xxxx/\" --cookies-file douyin.json  # 抖音视频/图文(按标题建目录)\n"
            "  python CrawlerTool.py \"7.48 复制打开抖音... https://v.douyin.com/xxxx/ ...\" --cookies-file douyin.json\n"
            "  python CrawlerTool.py \"https://www.douyin.com/user/MS4w...\" --cookies-file douyin.json --douyin-limit 20\n"
            "  # 抖音网页需要 Cookie: 用浏览器扩展导出 JSON 或 cookies.txt 传给 --cookies-file\n"
            "  # Spotify/Apple Music/Tidal 等有 DRM, 请用 YouTube Music/SoundCloud/Bandcamp 等来源\n"
            "  python CrawlerTool.py video merge a.mp4 b.mp4 -o D:\\v\\out.mp4 --reencode\n"
            "  python CrawlerTool.py video info D:\\v\\movie.mp4\n"
            "  python CrawlerTool.py config --autodetect\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--wait", action="store_true", help="运行结束后按回车退出 (双击运行时有用)")
    parser.add_argument("--debug", action="store_true", help="显示调试信息")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="cmd")

    # auto
    p_auto = sub.add_parser("auto", parents=[common], help="自动分析网址: 文件/视频/图片/网页媒体")
    p_auto.add_argument("urls", nargs="+", help="一个或多个网址 (也可直接 python CrawlerTool.py <网址>)")
    p_auto.add_argument("-o", "--output", help="输出目录 (默认当前目录)")
    p_auto.add_argument("-n", "--workers", type=int, default=12, help="图片并发数 (默认 12)")
    p_auto.add_argument("--parts", type=int, default=8, help="最大连接数 (默认 8)")
    p_auto.add_argument("--keep-parts", action="store_true", help="完成后保留 .crawler.json 状态文件 (调试用)")
    p_auto.add_argument("--min-kb", type=int, default=0, help="跳过小于该大小(KB)的图片")
    p_auto.add_argument("--ext", default="jpg,jpeg,png,gif,webp,bmp", help="网页中保留的图片扩展名")
    p_auto.add_argument("--limit", type=int, default=0, help="网页中每类媒体最多下载数量 (0 不限制)")
    p_auto.add_argument("--method", choices=["auto", "ffmpeg", "yt-dlp"], default="auto",
                        help="视频下载方式: auto=视频站用 yt-dlp、直链用 ffmpeg (默认 auto)")
    p_auto.add_argument("--cookies-from-browser", help="yt-dlp 从浏览器读取 Cookie, 如 chrome / edge / firefox")
    p_auto.add_argument("--cookies-file", dest="cookie_file", help="Cookie 文件: Netscape cookies.txt 或浏览器扩展导出的 JSON (自动转换)")
    p_auto.add_argument("--name", help="视频/音乐输出文件名 (不含扩展名)")
    p_auto.add_argument("--audio-only", action="store_true", help="只下载音频")
    p_auto.add_argument("--audio-format", choices=["mp3", "m4a", "wav", "flac"], default="mp3", help="音频格式")
    p_auto.add_argument("--audio-quality", default="0", help="音乐质量: 0 最好, 或 320K/192K (默认 0)")
    p_auto.add_argument("--playlist", action="store_true", help="音乐站点下载整个播放列表/专辑")
    p_auto.add_argument(
        "--collection",
        nargs="?",
        type=int,
        const=0,
        default=None,
        metavar="N",
        help="B 站: 加此参数才按合集/多 P 下载, N 为数量 (0 或省略 N = 全部; 默认只下当前视频)",
    )
    p_auto.add_argument(
        "--douyin-limit", type=int, default=0,
        help="抖音主页批量下载数量 (0 或留空 = 全部; 无头浏览器会自动滚动加载, 需提供 Cookie)",
    )
    p_auto.add_argument(
        "--douyin-workers", type=int, default=4,
        help="抖音主页并行下载线程数 (作品数超过 8 时生效, 默认 4; 0 = 串行)",
    )
    p_auto.add_argument("--images-only", action="store_true", help="网页中只处理图片")
    p_auto.add_argument("--videos-only", action="store_true", help="网页中只处理视频/音频")
    p_auto.add_argument("--dry-run", action="store_true", help="只分析类型, 不下载")
    p_auto.set_defaults(func=cmd_auto)

    # file
    p_file = sub.add_parser("file", parents=[common], help="多线程断点续传文件下载器")
    p_file.add_argument("urls", nargs="+", help="一个或多个下载链接")
    p_file.add_argument("-o", "--output", help="输出文件或目录")
    p_file.add_argument("-n", "--parts", type=int, default=8, help="最大连接数 (默认 8)")
    p_file.add_argument("--keep-parts", action="store_true", help="完成后保留 .crawler.json 状态文件 (调试用)")
    p_file.set_defaults(func=cmd_file)

    # images
    p_img = sub.add_parser("images", parents=[common], help="批量下载网页/列表中的图片")
    p_img.add_argument("target", nargs="+", help="网页 URL、本地 html 文件或每行一个链接的 txt 文件")
    p_img.add_argument("-o", "--output", default="images", help="输出目录 (默认 images)")
    p_img.add_argument("-n", "--workers", type=int, default=12, help="并发数 (默认 12)")
    p_img.add_argument("--ext", default="jpg,jpeg,png,gif,webp,bmp", help="保留的扩展名, 逗号分隔")
    p_img.add_argument("--min-kb", type=int, default=0, help="跳过小于该大小(KB)的图片")
    p_img.set_defaults(func=cmd_images)

    # video
    p_video = sub.add_parser("video", help="视频/音频下载与处理 (使用桌面 ffmpeg)")
    p_video.set_defaults(func=cmd_video)
    vsub = p_video.add_subparsers(dest="vcmd")

    p_vd = vsub.add_parser("download", parents=[common], help="下载视频/音频 (ffmpeg 或 yt-dlp)")
    p_vd.add_argument("urls", nargs="+", help="视频链接 (m3u8 / 直链 / 网站页面)")
    p_vd.add_argument("-o", "--output", help="输出目录 (默认当前目录)")
    p_vd.add_argument("--name", help="输出文件名 (不含扩展名)")
    p_vd.add_argument("--method", choices=["ffmpeg", "yt-dlp"], default="ffmpeg", help="下载方式")
    p_vd.add_argument("--cookies-from-browser", help="yt-dlp 从浏览器读取 Cookie, 如 chrome / edge / firefox")
    p_vd.add_argument("--cookies-file", dest="cookie_file", help="Cookie 文件: Netscape cookies.txt 或浏览器扩展导出的 JSON (自动转换)")
    p_vd.add_argument("--format", help="yt-dlp 的格式选择, 如 bestvideo+bestaudio/best")
    p_vd.add_argument("--container", default="mp4", help="ffmpeg 输出容器 (默认 mp4)")
    p_vd.add_argument("--audio-only", action="store_true", help="只下载音频")
    p_vd.add_argument("--audio-format", choices=["mp3", "m4a", "wav", "flac"], default="mp3", help="音频格式")
    p_vd.add_argument("--codec", default="copy", help="视频编码: copy 或 libx264 等 (默认 copy)")
    p_vd.add_argument("--crf", type=int, default=23, help="重编码质量, 越小越好 (默认 23)")
    p_vd.add_argument("--width", type=int, help="缩放宽度")
    p_vd.add_argument("--height", type=int, help="缩放高度")
    p_vd.add_argument("--aac-adtstoasc", action="store_true", help="m3u8 转 mp4 出现音轨问题时启用")

    p_vm = vsub.add_parser("merge", help="合并多个视频")
    p_vm.add_argument("files", nargs="+", help="待合并的视频文件 (按顺序)")
    p_vm.add_argument("-o", "--output", required=True, help="输出文件")
    p_vm.add_argument("--reencode", action="store_true", help="先统一转码为 ts 再合并 (编码不一致时用)")
    p_vm.add_argument("--crf", type=int, default=23, help="--reencode 的质量 (默认 23)")

    p_vc = vsub.add_parser("convert", help="转码 / 缩放")
    p_vc.add_argument("input", help="输入视频")
    p_vc.add_argument("-o", "--output", required=True, help="输出视频")
    p_vc.add_argument("--codec", default="libx264", help="视频编码 (默认 libx264)")
    p_vc.add_argument("--crf", type=int, default=23, help="质量 (默认 23)")
    p_vc.add_argument("--width", type=int, help="缩放宽度")
    p_vc.add_argument("--height", type=int, help="缩放高度")
    p_vc.add_argument("--fps", type=int, help="帧率")
    p_vc.add_argument("--no-audio", action="store_true", help="去除音轨")

    p_va = vsub.add_parser("audio", help="从视频中提取音频")
    p_va.add_argument("input", help="输入视频")
    p_va.add_argument("-o", "--output", required=True, help="输出音频文件")
    p_va.add_argument("--format", choices=["mp3", "m4a", "wav", "flac"], default="mp3", help="音频格式")
    p_va.add_argument("--bitrate", default="192k", help="码率 (默认 192k, wav/flac 无效)")

    p_vi = vsub.add_parser("info", help="ffprobe 查看媒体信息")
    p_vi.add_argument("input", help="媒体文件路径")

    # music
    p_music = sub.add_parser(
        "music", parents=[common], help="下载音乐: 单曲/专辑/播放列表 (yt-dlp + ffmpeg)"
    )
    p_music.add_argument("urls", nargs="+", help="音乐页面、单曲或播放列表链接")
    p_music.add_argument("-o", "--output", default="music", help="输出目录 (默认 music)")
    p_music.add_argument(
        "--audio-format", choices=["mp3", "m4a", "flac", "wav", "opus"],
        default="mp3", help="音频格式 (默认 mp3)",
    )
    p_music.add_argument("--quality", default="0", help="音频质量: 0 最好, 或 320K/192K (默认 0)")
    p_music.add_argument("--name", help="单曲输出文件名; 播放列表时作为子目录名")
    p_music.add_argument("--playlist", action="store_true", help="下载整个播放列表/专辑 (默认只下当前单曲)")
    p_music.add_argument("--source-format", help="yt-dlp 源格式, 默认 bestaudio/best")
    p_music.add_argument("--no-metadata", action="store_true", help="不写入音乐标签")
    p_music.add_argument("--no-cover", action="store_true", help="不嵌入封面")
    p_music.add_argument("--write-cover", action="store_true", help="同时保存封面图片")
    p_music.add_argument("--archive", help="下载归档文件, 避免重复下载")
    p_music.add_argument(
        "--no-preview-check", action="store_true",
        help="下载后不检查是否为 30 秒试听片段",
    )
    p_music.add_argument("--cookies-from-browser", help="yt-dlp 从浏览器读取 Cookie, 如 chrome / edge / firefox")
    p_music.add_argument(
        "--cookies-file", dest="cookie_file",
        help="Cookie 文件: Netscape cookies.txt 或浏览器扩展导出的 JSON (自动转换)",
    )
    p_music.set_defaults(func=cmd_music)

    # config
    p_cfg = sub.add_parser("config", help="查看/设置 ffmpeg 工具路径")
    p_cfg.add_argument("--ffmpeg", help="设置 ffmpeg.exe 完整路径")
    p_cfg.add_argument("--ffprobe", help="设置 ffprobe.exe 完整路径")
    p_cfg.add_argument("--ffplay", help="设置 ffplay.exe 完整路径")
    p_cfg.add_argument("--autodetect", action="store_true", help="自动探测并保存 (优先桌面 ffmpeg 文件夹)")
    p_cfg.set_defaults(func=cmd_config)

    # deps
    p_deps = sub.add_parser("deps", help="检查第三方库是否齐全 (只检查)")
    p_deps.set_defaults(func=cmd_deps)

    return parser


def main() -> None:
    global DEBUG
    argv = sys.argv[1:]
    wait = "--wait" in argv
    argv = [a for a in argv if a != "--wait"]
    # 直接传网址时自动走 auto 子命令
    commands = {"auto", "file", "images", "video", "music", "config", "deps"}
    if argv and argv[0].lower() not in commands and not argv[0].startswith("-"):
        if argv[0].lower().startswith(("http://", "https://")):
            argv = ["auto", *argv]
        elif any(first_url(token) for token in argv):
            # 直接粘贴抖音分享口令 / 整段文字时, 取出其中的网址走 auto
            argv = ["auto", *[first_url(token) or token for token in argv]]
    parser = build_parser()
    if not argv:
        parser.print_help()
        log("\n[提示] 双击运行时可加 --wait 参数避免窗口一闪而过; 或在 cmd 中运行。")
        if wait:
            input("\n按回车退出 ...")
        return
    args = parser.parse_args(argv)
    DEBUG = getattr(args, "debug", False)
    func = getattr(args, "func", None)
    if func is None:
        parser.print_help()
    else:
        try:
            func(args)
        except Exception as exc:  # noqa: BLE001
            log(f"[错误] {exc}")
            if DEBUG:
                import traceback

                traceback.print_exc()
    if wait:
        input("\n按回车退出 ...")


if __name__ == "__main__":
    main()
