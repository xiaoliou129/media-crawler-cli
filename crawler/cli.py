"""命令行: config/deps 子命令、auto 子命令、参数解析与 main 入口。"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import replace
from pathlib import Path

from . import core
from .headers import navigation_headers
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
from .iqiyi import is_iqiyi_url
from . import bilibili
from . import recipes as recipes_mod
from . import scanner as scanner_mod
from . import search as search_mod
from . import github as github_mod
from .media import (
    cmd_music,
    cmd_video,
    ensure_ytdlp,
    normalize_music_url,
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
from . import wasm as wasm_mod
from . import updater as updater_mod


def log(msg: str) -> None:
    """转发到 core.log, 便于统一打补丁。"""
    core.log(msg)


def _result_failed(result) -> bool:
    if result is None:
        return False
    if isinstance(result, bool):
        return not result
    if getattr(result, "ok", None) is False:
        return True
    failed = getattr(result, "failed", 0)
    if isinstance(failed, int) and failed > 0:
        return True
    return False

__all__ = [
    "cmd_config",
    "cmd_deps",
    "cmd_scan",
    "cmd_auto",
    "cmd_search",
    "cmd_releases",
    "cmd_wasm_inspect",
    "cmd_wasm_run",
    "cmd_wasm_discover",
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



def cmd_scan(args: argparse.Namespace) -> None:
    opts = DownloadOptions.from_args(args)
    session = opts.session()
    for raw in args.urls:
        url = first_url(raw) or raw.strip()
        log(f"\n[扫描] {url}")
        try:
            report = scanner_mod.scan_url(
                url,
                session,
                timeout=opts.timeout,
                headers=opts.headers,
                max_candidates=int(getattr(args, "max_candidates", 40)),
                max_scripts=int(getattr(args, "max_scripts", 6)),
                fetch_scripts=not bool(getattr(args, "no_scripts", False)),
                recipe_dir=getattr(args, "recipe_dir", None),
                save=not bool(getattr(args, "no_save", False)),
            )
        except Exception as exc:  # noqa: BLE001
            log(f"[错误] 扫描失败: {exc}")
            continue
        endpoints = report.get("endpoints") or []
        found_results = report.get("found_results") or []
        log(
            f"[扫描] 探测候选 {len(endpoints)} 项, 验证到 {len(found_results)} 个媒体/文件结果"
        )
        for item in found_results:
            log(f"       [{item['kind']}] {item['url']} ({item['source']})")
        recipe = report.get("recipe")
        if recipe:
            if report.get("recipe_path"):
                log(f"[配方] 已保存: {report['recipe_path']}")
            else:
                log("[配方] 已识别可复用爬取方法 (--no-save, 未写入文件)。")
            log(
                f"       站点: {recipe.get('host')}  类型: {recipe.get('media_kind')}  "
                f"来源: {recipe.get('source')}"
            )
            if recipe.get("api_url_template"):
                log(f"       接口模板: {recipe['api_url_template']}")
            if recipe.get("extract", {}).get("path"):
                log(f"       提取路径: {recipe['extract']['path']}")
        else:
            log("[提示] 未找到可验证的视频/流媒体/音频/文件接口。")
            log("       可加 --cookie / -H 传递登录态, 或增大 --max-scripts/--max-candidates 重试。")


def _log_github_assets(assets, chosen_names=None):
    chosen = set(chosen_names or ())
    for item in assets:
        name = str(item.get("name") or "")
        size = human_size(item.get("size")) if item.get("size") else "大小未知"
        target_platform = github_mod.asset_platform(name) or "通用"
        target_arch = github_mod.asset_arch(name) or "通用"
        mark = "*" if name in chosen else " "
        log(f"       {mark} {name} ({size}, {target_platform}/{target_arch})")


def _handle_github_target(
    target: dict,
    args: argparse.Namespace,
    opts: DownloadOptions,
    session,
    *,
    list_only: bool = False,
) -> bool:
    token = github_mod.resolve_token(getattr(args, "token", None))
    if target.get("kind") == "asset":
        url = str(target.get("url") or "")
        asset_name = str(target.get("asset") or name_from_url(url))
        log(f"[GitHub] 安装包直链: {asset_name}")
        if list_only or getattr(args, "dry_run", False):
            log(f"       {url}")
            return True
        download_opts = opts
        if token:
            headers = dict(opts.headers or {})
            if not any(key.lower() == "authorization" for key in headers):
                headers["Authorization"] = f"Bearer {token}"
            download_opts = replace(opts, headers=headers)
        result = download("file", [url], download_opts)
        return not _result_failed(result)
    owner = str(target.get("owner") or "")
    repo = str(target.get("repo") or "")
    tag = target.get("tag") or getattr(args, "tag", None)
    suffix = f"@{tag}" if tag else ""
    log(f"[GitHub] 获取 Release: {owner}/{repo}{suffix}")
    try:
        release = github_mod.fetch_release(
            owner,
            repo,
            tag=tag,
            include_prerelease=bool(getattr(args, "pre", False)),
            token=token,
            session=session,
            timeout=opts.timeout,
        )
    except github_mod.GitHubReleaseError as exc:
        log(f"[GitHub] 获取失败: {exc}")
        return False
    log(
        f"       版本: {release.get('tag_name') or '-'} | "
        f"名称: {release.get('name') or '-'} | "
        f"预发布: {'是' if release.get('prerelease') else '否'}"
    )
    assets = list(release.get("assets") or [])
    if not assets:
        log("[GitHub] 该 Release 没有可下载资产。")
        return False
    chosen = []
    selection_error = ""
    try:
        chosen = github_mod.select_release_assets(
            assets,
            platform=str(getattr(args, "platform", "auto") or "auto"),
            arch=str(getattr(args, "arch", "auto") or "auto"),
            pattern=getattr(args, "asset", None),
            all_assets=bool(getattr(args, "all_assets", False)),
        )
    except github_mod.GitHubReleaseError as exc:
        selection_error = str(exc)
    listing = bool(
        list_only
        or getattr(args, "list", False)
        or getattr(args, "dry_run", False)
    )
    if listing:
        chosen_names = {str(item.get("name") or "") for item in chosen}
        log(f"[GitHub] 资产列表 ({len(assets)} 个):")
        _log_github_assets(assets, chosen_names)
        if selection_error:
            log(f"[GitHub] 提示: {selection_error}")
            return bool(list_only or getattr(args, "list", False))
        return True
    if selection_error:
        log(f"[GitHub] 无法选择安装包: {selection_error}")
        return False
    log(f"[GitHub] 已选择 {len(chosen)} 个安装包:")
    for item in chosen:
        size = human_size(item.get("size")) if item.get("size") else "大小未知"
        log(f"       - {item.get('name')} ({size})")
    log(f"[GitHub] 下载 -> {opts.out_dir}")
    result = github_mod.download_release_assets(
        chosen, opts, out_dir=opts.out_dir, token=token
    )
    if _result_failed(result):
        log(
            f"[GitHub] 下载失败: 成功 {getattr(result, 'succeeded', 0)}, "
            f"失败 {getattr(result, 'failed', 1) or 1}"
        )
        return False
    log(
        f"[GitHub] 下载完成: 成功 {getattr(result, 'succeeded', 0)}, "
        f"失败 {getattr(result, 'failed', 0)}"
    )
    return True


def cmd_releases(args: argparse.Namespace) -> int:
    opts = DownloadOptions.from_args(args)
    session = opts.session()
    failed = False
    try:
        for raw in args.targets:
            log(f"\n[GitHub] {raw}")
            target = github_mod.parse_target(raw)
            if target is None:
                log(
                    "[GitHub] 无法识别目标: 请输入 owner/repo、"
                    "GitHub 仓库 / Release 链接或安装包直链"
                )
                failed = True
                continue
            if not _handle_github_target(
                target,
                args,
                opts,
                session,
                list_only=bool(getattr(args, "list", False)),
            ):
                failed = True
    finally:
        close = getattr(session, "close", None)
        if callable(close):
            close()
    return 1 if failed else 0


def cmd_auto(args: argparse.Namespace) -> int:
    opts = DownloadOptions.from_args(args)
    session = opts.session()
    out_dir = opts.out_dir
    image_format = getattr(args, "image_format", None)
    video_format = (getattr(args, "video_format", "mp4") or "mp4").strip().lower().lstrip(".")
    douyin_image_format = image_format or "jpg"
    failed = False
    extra_sessions = []

    for raw in args.urls:
        # 支持直接粘贴抖音分享口令: 自动取出其中的短链
        url = first_url(raw) or raw.strip()
        log(f"\n[分析] {url}")
        github_target = github_mod.parse_release_url(url)
        if github_target is not None:
            if not _handle_github_target(github_target, args, opts, session):
                failed = True
            continue
        url_opts = opts.for_url(url)
        url_session = session
        if url_opts is not opts:
            url_session = url_opts.session()
            extra_sessions.append(url_session)
        try:
            info = analyze_url(url, url_session, args.timeout)
        except Exception as exc:  # noqa: BLE001
            log(f"[错误] 无法访问网址: {exc}")
            failed = True
            continue

        kind = info["kind"]
        size_text = human_size(info["size"]) if info["size"] else "未知"
        log(f"       类型: {_KIND_LABELS.get(kind, kind)}")
        log(f"       Content-Type: {info['content_type'] or '未知'}")
        log(f"       大小: {size_text}")
        log(f"       文件名: {info['filename']}")

        if _is_drm_music_site(info["final_url"]):
            log("[提示] 该音乐站点有 DRM 保护, yt-dlp 无法直接下载。")
            log("       请改用 YouTube Music / SoundCloud / Bandcamp / Mixcloud 等来源。")
            failed = True
            continue

        audio_url = kind == "video" and str(
            info.get("content_type") or ""
        ).startswith("audio/")
        music_site = (
            _is_music_site(info["final_url"]) or audio_url
        ) and args.method != "ffmpeg"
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
                    url_session,
                    args.timeout,
                    stealth=getattr(args, "stealth", "auto"),
                    limit=expand_limit,
                    expand_season=collection_mode,
                    proxy=getattr(args, "proxy", None),
                )
            except Exception as exc:  # noqa: BLE001
                log(f"[bilibili] 合集解析失败: {exc}")
            if collection and collection["kind"] in ("collection", "multi"):
                videos = collection["videos"]
                picks = [
                    token.strip()
                    for token in re.split(r"[,，\s]+", str(getattr(args, "bilibili_picks", "") or ""))
                    if token.strip()
                ]
                if picks:
                    chosen = []
                    seen_chosen = set()
                    pick_set = set(picks)
                    for video in videos:
                        keys = {
                            str(video.get("url") or ""),
                            str(video.get("bvid") or ""),
                            str(video.get("index") or ""),
                        }
                        if not (keys & pick_set):
                            continue
                        marker = str(video.get("url") or video.get("bvid") or video.get("index"))
                        if marker in seen_chosen:
                            continue
                        seen_chosen.add(marker)
                        chosen.append(video)
                    if not chosen:
                        log("[bilibili] 未匹配到所选视频")
                        failed = True
                        continue
                    videos = chosen
                    collection = dict(collection)
                    collection["videos"] = videos
                    log(f"[bilibili] 仅下载所选视频 (数量: {len(videos)})")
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
                if _result_failed(result):
                    failed = True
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
                    if _result_failed(single):
                        failed = True
                    continue

        # 抖音主页: 批量下载该用户的作品
        if _is_douyin(info["final_url"]) and not args.images_only:
            sec_uid = douyin_sec_uid(info["final_url"])
            if sec_uid:
                limit = max(0, int(getattr(args, "douyin_limit", 0) or 0))
                has_cookie = bool(url_opts.cookie_file or url_opts.cookie)
                log(f"       [抖音] 主页批量下载 (数量: {'全部' if not limit else limit})")
                videos = []
                api_meta: dict = {}
                only_ids = []
                seen_only = set()
                for token in re.split(r"[,，\s]+", str(getattr(args, "douyin_ids", "") or "")):
                    token = token.strip()
                    if token and token not in seen_only:
                        seen_only.add(token)
                        only_ids.append(token)
                if only_ids:
                    log(f"[抖音] 仅下载指定作品 (数量: {len(only_ids)})")
                    videos = [
                        {"aweme_id": aweme_id, "title": f"douyin_{aweme_id}"}
                        for aweme_id in only_ids
                    ]
                elif has_cookie:
                    videos = douyin_user_videos(
                        sec_uid,
                        url_session,
                        cookie_file=url_opts.cookie_file,
                        cookie=url_opts.cookie,
                        timeout=args.timeout,
                        limit=limit,
                        _meta=api_meta,
                    )
                partial = bool(
                    not only_ids
                    and has_cookie
                    and videos
                    and api_meta.get("complete") is False
                    and (not limit or len(videos) < limit)
                )
                if partial:
                    log("[抖音] 接口返回的作品不完整, 改用无头 Edge 补充 ...")
                    extra = douyin_user_videos_headless(
                        sec_uid,
                        limit=limit,
                        cookie_file=url_opts.cookie_file,
                        cookie=url_opts.cookie,
                        stealth_js=getattr(args, "stealth_js", False),
                        headless=not getattr(args, "browser_visible", False),
                        profile_dir=getattr(args, "browser_profile", None),
                        fingerprint=getattr(args, "fingerprint", "auto"),
                    )
                    seen_ids = {item["aweme_id"] for item in videos}
                    for item in extra:
                        if item["aweme_id"] in seen_ids:
                            continue
                        seen_ids.add(item["aweme_id"])
                        videos.append(item)
                        if limit and len(videos) >= limit:
                            break
                elif not videos and not only_ids:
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
                    failed = True
                    continue
                log(f"[抖音] 共 {len(videos)} 个作品")
                if args.dry_run:
                    for idx, item in enumerate(videos, 1):
                        title = " ".join(str(item["title"]).split())
                        log(f"       {idx:03d}. {title}  ({item['aweme_id']})")
                    log("       [dry-run] 仅分析, 不下载。")
                    continue
                done, skipped = douyin_download_batch(
                    videos,
                    url_session,
                    url_opts,
                    workers=getattr(args, "douyin_workers", 4),
                    cookie_file=url_opts.cookie_file,
                    cookie=url_opts.cookie,
                    timeout=args.timeout,
                    videos_only=args.videos_only,
                    audio_only=args.audio_only,
                    audio_format=args.audio_format,
                    image_format=douyin_image_format,
                    video_format=video_format,
                )
                log(f"[抖音] 主页下载完成: 成功 {done}/{len(videos)}"
                    + (f", 跳过 {skipped} 个图文" if skipped else ""))
                if len(videos) - done - skipped > 0:
                    failed = True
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
                url_session,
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
                failed = True
                continue
            else:
                log("[提示] 抖音分享页解析失败, 尝试 yt-dlp ...")

        iqiyi_site = (
            not args.images_only
            and kind in ("page", "video", "stream")
            and (is_iqiyi_url(info["final_url"]) or is_iqiyi_url(url))
        )

        recipe_url = None
        recipe_site = False
        if (
            not args.images_only
            and not iqiyi_site
            and kind in ("page", "video", "stream")
        ):
            for candidate in (info["final_url"], url):
                try:
                    if recipes_mod.has_recipe_for_url(candidate):
                        recipe_url = candidate
                        recipe_site = True
                        break
                except Exception:  # noqa: BLE001
                    continue

        # auto: 音乐/视频站优先用 yt-dlp, 其余走 ffmpeg 直链
        method = args.method
        if method == "auto":
            if music_site:
                method = "yt-dlp"
            else:
                method = "yt-dlp" if _is_video_site(info["final_url"]) else "ffmpeg"
        if iqiyi_site:
            # 新版爱奇艺分享页是 SPA, 旧 yt-dlp 提取器已失效, 改走播放接口
            method = "ffmpeg"
        if recipe_site:
            # 扫描器保存的通用配方: 直接用 ffmpeg 下载解析出的媒体地址 / HLS
            method = "ffmpeg"
        if douyin_info:
            pass
        elif iqiyi_site:
            log("       策略: 爱奇艺播放接口解析 (ffmpeg HLS)")
        elif recipe_site:
            log("       策略: 复用站点扫描配方 (ffmpeg 直链/接口)")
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
            result = download(
                "music",
                [normalize_music_url(info["final_url"])],
                url_opts,
                audio_format=args.audio_format,
                audio_quality=args.audio_quality,
                playlist=args.playlist,
                name=args.name,
            )
            if _result_failed(result):
                failed = True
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
                saved = douyin_save_images(
                    images, post_dir, image_opts, image_format=douyin_image_format
                )
                log(f"[抖音] 图文下载完成: {saved}/{len(images)} -> {post_dir}")
                if saved < len(images):
                    failed = True
                continue
            log("       策略: 抖音分享页解析 (play 接口)")
            name = safe_name(args.name or douyin_info["title"], f"douyin_{douyin_info['aweme_id']}")
            video_ok = False
            for play_url in (
                douyin_info["play_url"],
                douyin_info["play_720_url"],
                douyin_info["playwm_url"],
            ):
                if not play_url:
                    continue
                result = video_download_urls(
                    [play_url],
                    replace(url_opts, headers={**url_opts.headers, "Referer": "https://www.douyin.com/"}),
                    method="ffmpeg",
                    name=name,
                    audio_only=args.audio_only,
                    audio_format=args.audio_format,
                    container=video_format,
                )
                if result and not _result_failed(result):
                    video_ok = True
                    break
                log("[提示] 该播放地址失败, 尝试备用地址 ...")
            if not video_ok:
                failed = True
            continue

        try:
            if kind == "image":
                if args.videos_only:
                    log("[跳过] 指定了 --videos-only, 不下载图片。")
                    continue
                result = download(
                    "images",
                    [info["final_url"]],
                    replace(url_opts, workers=1),
                    convert_format=image_format,
                )
                if _result_failed(result):
                    failed = True
            elif kind in ("video", "stream"):
                if args.images_only:
                    log("[跳过] 指定了 --images-only, 不下载视频。")
                    continue
                if method == "yt-dlp" and not ensure_ytdlp():
                    log("[提示] yt-dlp 不可用, 改用 ffmpeg 直链下载。")
                    method = "ffmpeg"
                is_stream = kind == "stream" or info["filename"].lower().endswith((".m3u8", ".mpd"))
                result = video_download_urls(
                    [recipe_url or info["final_url"]],
                    url_opts,
                    method=method,
                    name=args.name,
                    audio_only=args.audio_only,
                    audio_format=args.audio_format,
                    aac_adtstoasc=is_stream,
                    container=video_format,
                )
                if _result_failed(result):
                    failed = True
            elif kind == "page":
                if iqiyi_site:
                    result = video_download_urls(
                        [info["final_url"]],
                        url_opts,
                        method="ffmpeg",
                        name=args.name,
                        audio_only=args.audio_only,
                        audio_format=args.audio_format,
                        container=video_format,
                    )
                    if _result_failed(result):
                        failed = True
                elif recipe_site:
                    result = video_download_urls(
                        [recipe_url or info["final_url"]],
                        url_opts,
                        method="ffmpeg",
                        name=args.name,
                        audio_only=args.audio_only,
                        audio_format=args.audio_format,
                        container=video_format,
                    )
                    if _result_failed(result):
                        failed = True
                elif method == "yt-dlp" and not args.images_only and ensure_ytdlp():
                    result = video_download_urls(
                        [info["final_url"]],
                        url_opts,
                        method="yt-dlp",
                        name=args.name,
                        audio_only=args.audio_only,
                        audio_format=args.audio_format,
                        container=video_format,
                    )
                    if _result_failed(result):
                        failed = True
                else:
                    result = scrape_page_media(info["final_url"], url_session, url_opts, args)
                    if _result_failed(result):
                        failed = True
            else:
                result = download(
                    "file",
                    [info["final_url"]],
                    url_opts,
                    target=out_dir / info["filename"],
                )
                if _result_failed(result):
                    failed = True
        except Exception as exc:  # noqa: BLE001
            log(f"[错误] 处理失败: {exc}")
            failed = True
    for extra in extra_sessions:
        close = getattr(extra, "close", None)
        if callable(close):
            close()
    return 1 if failed else 0


# ============================ 命令: wasm ============================
def _wasm_module(args: argparse.Namespace, session) -> Path | None:
    """把 target 解析成本地 .wasm 路径; URL 会下载并缓存。"""
    target = (getattr(args, "target", "") or "").strip()
    if not target:
        log("[错误] 请指定 .wasm 路径或 URL。")
        return None
    if target.lower().startswith(("http://", "https://")):
        path = wasm_mod.fetch_module(target, session, timeout=float(args.timeout or 30))
        if path is None:
            log(f"[错误] 模块下载失败: {target}")
        return path
    path = Path(target).expanduser()
    if not path.is_file():
        log(f"[错误] 找不到模块: {target}")
        return None
    return path


def _wasm_session(args: argparse.Namespace):
    return DownloadOptions.from_args(args).session()


def _wasm_close(session) -> None:
    close = getattr(session, "close", None)
    if close is not None:
        try:
            close()
        except Exception:  # noqa: BLE001
            pass


def _wasm_signature(function: dict) -> str:
    params = ", ".join(function.get("params") or [])
    results = ", ".join(function.get("results") or [])
    return f"({params}) -> ({results})"


def cmd_wasm_inspect(args: argparse.Namespace) -> None:
    session = _wasm_session(args)
    try:
        path = _wasm_module(args, session)
    finally:
        _wasm_close(session)
    if path is None:
        return
    desc = wasm_mod.describe(path)
    if desc is None:
        log(f"[错误] 不是有效的 WASM 模块: {path}")
        return
    log(f"[模块] {path}")
    log(f"       大小 {desc['size']} 字节, sha256 {desc['sha256'][:16]}...")
    imports = desc["imports"]
    if imports:
        log(f"       导入 {len(imports)} 项 (当前运行器不提供宿主函数, 有导入通常无法直接执行):")
        for item in imports[:20]:
            log(f"         {item['module']}.{item['name']} (kind={item['kind']})")
    for memory in desc["memories"]:
        limit = f"min={memory.get('min')}"
        if "max" in memory:
            limit += f" max={memory['max']}"
        log(f"       内存: {limit}")
    if desc["start"] is not None:
        log(f"       含 start 段 (index={desc['start']})")
    functions = desc["functions"]
    if not functions:
        log("[提示] 该模块没有导出函数。")
        return
    log(f"[导出函数] 共 {len(functions)} 个:")
    for function in functions:
        log(f"       {function['name']}{_wasm_signature(function)}")
    candidates = wasm_mod.candidate_exports(desc)
    if candidates:
        names = ", ".join(item["name"] for item in candidates)
        log(f"[候选] 按名字猜测可能用于签名/加解密: {names}")
        log("       可用 `wasm run <模块> --export <名字> --data <输入>` 试跑。")


def cmd_wasm_run(args: argparse.Namespace) -> None:
    session = _wasm_session(args)
    try:
        path = _wasm_module(args, session)
    finally:
        _wasm_close(session)
    if path is None:
        return
    export = (getattr(args, "export_name", "") or "").strip()
    if not export:
        log("[错误] 需要 --export 指定导出函数名。")
        return
    if args.data_file and args.data_hex:
        log("[错误] --data-file 与 --data-hex 只能选一个。")
        return
    if args.data_file:
        try:
            payload = Path(args.data_file).expanduser().read_bytes()
        except OSError as exc:
            log(f"[错误] 读取输入文件失败: {exc}")
            return
    elif args.data_hex:
        try:
            payload = bytes.fromhex(args.data_hex)
        except ValueError:
            log("[错误] --data-hex 不是合法的十六进制字符串。")
            return
    else:
        payload = (args.data or "").encode("utf-8")

    input_ptr = None
    if args.input_ptr:
        try:
            input_ptr = int(str(args.input_ptr), 0)
        except ValueError:
            log("[错误] --ptr 需要整数, 如 0x1000。")
            return
        if not 0 <= input_ptr <= 0xFFFFFFFF:
            log("[错误] --ptr 超出 32 位地址范围。")
            return
    init = tuple(part.strip() for part in (args.init or "").split(",") if part.strip())

    error: dict = {}
    result = wasm_mod.run(
        path,
        export,
        payload,
        args=args.args,
        ret=args.ret,
        malloc_export=args.malloc_export or "",
        input_ptr=input_ptr,
        init=init,
        timeout=float(args.exec_timeout or 20),
        error=error,
    )
    if result is None:
        rc = error.get("returncode")
        stderr = str(error.get("stderr") or "").strip()
        if error.get("stage") in ("timeout", "exec", "payload"):
            reason = str(error.get("message") or "执行失败")
        elif rc == 2:
            reason = "参数或输入编码错误 (退出码 2)"
        elif rc == 3:
            reason = "模块解析、加载或执行失败 (退出码 3)"
        elif rc == 4:
            reason = "模块导入无法解析 (退出码 4)"
        else:
            reason = "检查导出名/参数模式/返回模式, 或模块依赖的导入/初始化"
        if rc is not None and rc not in (2, 3, 4):
            reason += f" (退出码 {rc})"
        log(f"[错误] 执行失败: {reason}")
        if stderr:
            log(f"       {stderr}")
        return
    if args.ret == "void":
        log("[结果] (无返回值)")
        return
    if args.ret in ("i32", "i64") and 0 < len(result) <= (4 if args.ret == "i32" else 8):
        value = int.from_bytes(result, "little")
        log(f"[结果] {value} (0x{value:x})")
        return
    try:
        text = result.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    if text is not None and all(ch.isprintable() or ch in "\r\n\t" for ch in text):
        log(f"[结果] {text}")
    else:
        log(f"[结果] hex {result.hex()}")


def cmd_wasm_discover(args: argparse.Namespace) -> None:
    target = (getattr(args, "target", "") or "").strip()
    if not target:
        log("[错误] 请指定网页 URL 或本地 HTML 路径。")
        return
    session = _wasm_session(args)
    try:
        if target.lower().startswith(("http://", "https://")):
            resp = None
            try:
                resp = session.get(
                    target,
                    headers=navigation_headers(url=target),
                    timeout=float(args.timeout or 30),
                )
                resp.raise_for_status()
                html = resp.text
                base_url = resp.url or target
            except Exception as exc:  # noqa: BLE001
                log(f"[错误] 页面抓取失败: {exc}")
                return
            finally:
                if resp is not None:
                    _wasm_close(resp)
        else:
            page = Path(target).expanduser()
            try:
                html = page.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                log(f"[错误] 读取页面失败: {exc}")
                return
            base_url = page.resolve().as_uri()

        urls = wasm_mod.discover(html, base_url)
        if not urls:
            log("[提示] 页面里没有发现 .wasm 地址。")
            return
        log(f"[发现] {len(urls)} 个 .wasm 模块:")
        for url in urls:
            log(f"       {url}")
        if not args.describe:
            return
        for url in urls:
            path = wasm_mod.fetch_module(url, session, timeout=float(args.timeout or 30))
            if path is None:
                log(f"[失败] 下载或校验失败: {url}")
                continue
            desc = wasm_mod.describe(path)
            if desc is None:
                log(f"[失败] 不是有效的 WASM 模块: {url}")
                continue
            candidates = wasm_mod.candidate_exports(desc)
            names = ", ".join(item["name"] for item in candidates) or "(未发现明显的签名函数)"
            log(f"       {url}")
            log(
                f"         大小 {desc['size']} 字节, 导出函数 {len(desc['functions'])} 个,"
                f" 导入 {len(desc['imports'])} 项"
            )
            log(f"         候选: {names}")
    finally:
        _wasm_close(session)


def cmd_search(args: argparse.Namespace) -> int:
    keyword = " ".join(getattr(args, "keyword", []) or []).strip()
    if not keyword:
        log("[搜索] 请输入搜索关键词")
        return 1
    opts = DownloadOptions.from_args(args)
    try:
        outcome = search_mod.search_all(
            keyword,
            sources=getattr(args, "source", "all"),
            kind=getattr(args, "kind", "all"),
            page=getattr(args, "page", 1),
            limit=getattr(args, "limit", 20),
            opts=opts,
            token=getattr(args, "token", None),
        )
    except Exception as exc:
        log(f"[搜索] 失败: {exc}")
        return 1
    results = outcome.get("results") or []
    errors = outcome.get("errors") or []
    if getattr(args, "json", False):
        summary = {
            "keyword": keyword,
            "count": len(results),
            "errors": errors,
            "results": results,
        }
        print(
            "[搜索摘要] " + json.dumps(summary, ensure_ascii=False),
            flush=True,
        )
        for item in results:
            print(
                "[搜索结果] " + json.dumps(item, ensure_ascii=False),
                flush=True,
            )
        return 1 if errors and not results else 0
    log(f"[搜索] 关键词: {keyword}")
    labels = outcome.get("label") or {}
    kind_labels = {"video": "视频", "image": "图片", "music": "音乐", "software": "软件"}
    for index, item in enumerate(results, 1):
        source = labels.get(item.get("source"), item.get("source") or "")
        kind = kind_labels.get(item.get("kind"), item.get("kind") or "")
        author = f" - {item['author']}" if item.get("author") else ""
        duration = f" ({item['duration']})" if item.get("duration") else ""
        log(f"{index:03d}. [{source}·{kind}] {item.get('title', '')}{author}{duration}")
        if item.get("url"):
            log(f"     {item['url']}")
    for error in errors:
        label = error.get("label") or error.get("source") or ""
        log(f"[搜索] {label}失败: {error.get('message', '')}")
    log(f"[搜索] 共 {len(results)} 条结果")
    return 1 if errors and not results else 0


# ============================ 命令行解析 ============================
def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-H", "--header", action="append", default=[], help="自定义 HTTP 头, 可多次, 如 -H 'Referer: https://x.com'")
    common.add_argument("--cookie", default=None, help="Cookie 字符串")
    common.add_argument("--cookie-profile", action="append", default=[], metavar="SITE=COOKIE", help="按网站设置 Cookie 字符串, 可多次, 如 douyin=a=1; b=2")
    common.add_argument("--cookie-profile-file", action="append", default=[], metavar="SITE=PATH", help="按网站指定 Cookie 文件, 可多次, 如 bilibili=cookies.txt")
    common.add_argument("--cookie-profile-browser", action="append", default=[], metavar="SITE=BROWSER", help="按网站指定浏览器 Cookie 来源, 可多次, 如 douyin=edge")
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
            "  python CrawlerTool.py releases owner/repo -o D:\\installers  # 下载最新 Release 的安装包\n"
            "  python CrawlerTool.py https://github.com/owner/repo/releases/latest  # auto 自动识别 Release 链接\n"
            "  python CrawlerTool.py \"https://www.douyin.com/video/xxx\" -o D:\\v --cookies-file douyin.json\n"
            "  python CrawlerTool.py \"https://v.douyin.com/xxxx/\" --cookies-file douyin.json  # 抖音视频/图文(按标题建目录)\n"
            "  python CrawlerTool.py \"7.48 复制打开抖音... https://v.douyin.com/xxxx/ ...\" --cookies-file douyin.json\n"
            "  python CrawlerTool.py \"https://www.douyin.com/user/MS4w...\" --cookies-file douyin.json --douyin-limit 20\n"
            "  # 抖音网页需要 Cookie: 用浏览器扩展导出 JSON 或 cookies.txt 传给 --cookies-file\n"
            "  # Spotify/Apple Music/Tidal 等有 DRM, 请用 YouTube Music/SoundCloud/Bandcamp 等来源\n"
            "  python CrawlerTool.py video merge a.mp4 b.mp4 -o D:\\v\\out.mp4 --reencode\n"
            "  python CrawlerTool.py video info D:\\v\\movie.mp4\n"
            "  python CrawlerTool.py scan https://example.com/watch/123  # 扫描接口并保存站点配方\n"
            "  python CrawlerTool.py scan https://example.com/watch/123 --no-save  # 只扫描不保存\n"
            "  python CrawlerTool.py config --autodetect\n"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--wait", action="store_true", help="运行结束后按回车退出 (双击运行时有用)")
    parser.add_argument("--debug", action="store_true", help="显示调试信息")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="cmd")

    # auto
    p_auto = sub.add_parser("auto", parents=[common], help="自动分析网址: 文件/视频/图片/网页媒体/GitHub Release")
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
    p_auto.add_argument(
        "--image-format",
        choices=["jpg", "jpeg", "png", "webp", "bmp"],
        default=None,
        help="图片输出格式 (抖音默认 jpg; 其他来源留空保留原格式)",
    )
    p_auto.add_argument(
        "--video-format",
        choices=["mp4", "mkv", "mov", "webm", "avi", "flv", "ts"],
        default="mp4",
        help="视频输出格式 (抖音默认 mp4, 其他来源也按此转换, 默认 mp4)",
    )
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
        "--bilibili-picks", default="",
        help="B 站合集/多 P 仅下载所选视频 (逗号分隔的网址、BV 号或序号; 跳过未选中的视频)",
    )
    p_auto.add_argument(
        "--douyin-limit", type=int, default=0,
        help="抖音主页批量下载数量 (0 或留空 = 全部; 无头浏览器会自动滚动加载, 需提供 Cookie)",
    )
    p_auto.add_argument(
        "--douyin-workers", type=int, default=4,
        help="抖音主页并行下载线程数 (作品数超过 8 时生效, 默认 4; 0 = 串行)",
    )
    p_auto.add_argument(
        "--douyin-ids", default="",
        help="抖音主页仅下载指定作品 ID (逗号分隔; 跳过主页作品枚举)",
    )
    p_auto.add_argument(
        "--progress", action="store_true",
        help="输出可解析的下载进度日志 (供图形界面实时显示进度)",
    )
    p_auto.add_argument("--images-only", action="store_true", help="网页中只处理图片")
    p_auto.add_argument("--videos-only", action="store_true", help="网页中只处理视频/音频")
    p_auto.add_argument("--dry-run", action="store_true", help="只分析类型, 不下载")
    p_auto.set_defaults(func=cmd_auto)

    # search
    p_search = sub.add_parser(
        "search",
        parents=[common],
        help="搜索 B 站 / 抖音 / 爱奇艺的视频与图片、网易云音乐 / QQ 音乐 / 酷狗音乐的音乐、GitHub Releases 软件版本",
    )
    p_search.add_argument("keyword", nargs="+", help="搜索关键词、owner/repo 或 GitHub 链接")
    p_search.add_argument(
        "--source",
        choices=["all", "bilibili", "douyin", "iqiyi", "netease", "qq", "kugou", "github"],
        default="all",
        help="搜索来源 (默认 all 全部; github 搜索 GitHub Releases 版本)",
    )
    p_search.add_argument(
        "--kind",
        choices=["all", "video", "image", "music", "software"],
        default="all",
        help="结果类型 (默认 all 全部; software 搜索软件版本)",
    )
    p_search.add_argument("--page", type=int, default=1, help="结果页码 (默认 1)")
    p_search.add_argument("--limit", type=int, default=20, help="最多结果数 (默认 20)")
    p_search.add_argument("--cookies-from-browser", help="从浏览器读取 Cookie, 如 chrome / edge / firefox")
    p_search.add_argument(
        "--cookies-file", dest="cookie_file",
        help="Cookie 文件: Netscape cookies.txt 或浏览器扩展导出的 JSON (自动转换)",
    )
    p_search.add_argument("--token", help="GitHub Token (默认读取 GITHUB_TOKEN / GH_TOKEN)")
    p_search.add_argument("--json", action="store_true", help="输出可解析的 JSON 标记行")
    p_search.set_defaults(func=cmd_search)

    p_releases = sub.add_parser(
        "releases", parents=[common],
        help="通过 GitHub Releases 下载软件安装包 (自动筛选本机平台/架构)",
    )
    p_releases.add_argument(
        "targets", nargs="+",
        help="owner/repo、GitHub 仓库 / Release 链接或 Release 安装包直链",
    )
    p_releases.add_argument("-o", "--output", help="输出目录 (默认当前目录)")
    p_releases.add_argument("--tag", help="指定 Release 标签 (默认最新正式版)")
    p_releases.add_argument("--pre", action="store_true", help="允许选择预发布版 (pre-release)")
    p_releases.add_argument(
        "--platform",
        choices=("auto", "windows", "macos", "linux", "android", "ios", "any"),
        default="auto",
        help="目标平台 (默认 auto 本机系统)",
    )
    p_releases.add_argument(
        "--arch",
        choices=("auto", "x64", "arm64", "x86", "any"),
        default="auto",
        help="目标架构 (默认 auto 本机架构)",
    )
    p_releases.add_argument(
        "--asset", help="按正则筛选资产名 (如 '.*\\.exe$' 或 'sha256')",
    )
    p_releases.add_argument(
        "--all-assets", action="store_true",
        help="下载所有匹配的资产 (默认只选择最佳安装包)",
    )
    p_releases.add_argument(
        "--token", help="GitHub Token (默认读取 GITHUB_TOKEN / GH_TOKEN)",
    )
    p_releases.add_argument("--list", action="store_true", help="只列出 Release 资产, 不下载")
    p_releases.add_argument("--dry-run", action="store_true", help="只分析并列出资产, 不下载")
    p_releases.add_argument("-n", "--parts", type=int, default=8, help="最大连接数 (默认 8)")
    p_releases.add_argument(
        "--keep-parts", action="store_true",
        help="完成后保留 .crawler.json 状态文件 (调试用)",
    )
    p_releases.set_defaults(func=cmd_releases)

    # scan
    p_scan = sub.add_parser(
        "scan", parents=[common],
        help="扫描网址中的接口与媒体地址, 验证后保存可复用站点配方",
    )
    p_scan.add_argument("urls", nargs="+", help="一个或多个待扫描网址")
    p_scan.add_argument("--recipe-dir", help="配方保存根目录 (默认程序目录 sites/)")
    p_scan.add_argument("--no-save", action="store_true", help="只扫描验证, 不写入配方文件")
    p_scan.add_argument("--no-scripts", action="store_true", help="不下载页面引用的同站 JS 脚本")
    p_scan.add_argument("--max-scripts", type=int, default=6, help="最多抓取的同站 JS 脚本数 (默认 6)")
    p_scan.add_argument("--max-candidates", type=int, default=40, help="最多探测的候选接口数 (默认 40)")
    p_scan.set_defaults(func=cmd_scan)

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
    p_img.add_argument(
        "--image-format",
        choices=["jpg", "jpeg", "png", "webp", "bmp"],
        default=None,
        help="把下载的图片统一转换为指定格式 (留空保留原格式)",
    )
    p_img.set_defaults(func=cmd_images)

    # video
    p_video = sub.add_parser("video", help="视频/音频下载与处理 (C++ 转码/转格式/合并 + ffmpeg)")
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
    p_vd.add_argument(
        "--container", "--video-format", dest="container", default="mp4",
        help="输出视频格式/容器 (默认 mp4)",
    )
    p_vd.add_argument("--audio-only", action="store_true", help="只下载音频")
    p_vd.add_argument("--audio-format", choices=["mp3", "m4a", "wav", "flac"], default="mp3", help="音频格式")
    p_vd.add_argument("--codec", default="copy", help="视频编码: copy 或 libx264 等 (默认 copy)")
    p_vd.add_argument("--crf", type=int, default=23, help="重编码质量, 越小越好 (默认 23)")
    p_vd.add_argument("--width", type=int, help="缩放宽度")
    p_vd.add_argument("--height", type=int, help="缩放高度")
    p_vd.add_argument("--aac-adtstoasc", action="store_true", help="m3u8 转 mp4 出现音轨问题时启用")

    p_vm = vsub.add_parser("merge", help="合并多个视频 (C++ 原生处理)")
    p_vm.add_argument("files", nargs="+", help="待合并的视频文件 (按顺序)")
    p_vm.add_argument("-o", "--output", required=True, help="输出文件")
    p_vm.add_argument("--reencode", action="store_true", help="先统一转码为 ts 再合并 (编码不一致时用)")
    p_vm.add_argument("--crf", type=int, default=23, help="--reencode 的质量 (默认 23)")
    p_vm.add_argument("--preset", default="veryfast", help="--reencode 的编码预设 (默认 veryfast)")

    def _add_convert_args(parser):
        parser.add_argument("input", help="输入视频")
        parser.add_argument("-o", "--output", required=True, help="输出视频 (扩展名决定格式)")
        parser.add_argument("--codec", default="libx264", help="视频编码 (默认 libx264, copy 为不重编码)")
        parser.add_argument("--crf", type=int, default=23, help="质量 (默认 23)")
        parser.add_argument("--preset", default="veryfast", help="编码预设 (默认 veryfast)")
        parser.add_argument("--width", type=int, help="缩放宽度")
        parser.add_argument("--height", type=int, help="缩放高度")
        parser.add_argument("--fps", type=int, help="帧率")
        parser.add_argument("--no-audio", action="store_true", help="去除音轨")
        parser.add_argument("--audio-bitrate", default="128k", help="音频码率 (默认 128k)")

    p_vc = vsub.add_parser("convert", help="转码 / 转格式 / 缩放 (C++ 原生处理)")
    _add_convert_args(p_vc)

    p_vt = vsub.add_parser("transcode", help="转码 / 转格式 / 缩放 (convert 别名, C++ 原生处理)")
    _add_convert_args(p_vt)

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

    # wasm
    p_wasm = sub.add_parser("wasm", help="通用 WASM: 发现模块 / 查看导出 / 调用导出函数")
    wsub = p_wasm.add_subparsers(dest="wcmd")

    p_wi = wsub.add_parser(
        "inspect", parents=[common], help="解析模块, 列出导出函数与候选签名函数"
    )
    p_wi.add_argument("target", help="本地 .wasm 路径或 http(s) 链接")
    p_wi.set_defaults(func=cmd_wasm_inspect)

    p_wr = wsub.add_parser("run", parents=[common], help="调用模块里的导出函数")
    p_wr.add_argument("target", help="本地 .wasm 路径或 http(s) 链接")
    p_wr.add_argument("--export", dest="export_name", required=True, help="导出函数名")
    p_wr.add_argument("--data", default="", help="UTF-8 文本输入")
    p_wr.add_argument("--data-hex", default="", help="十六进制输入, 如 616263")
    p_wr.add_argument("--data-file", help="二进制输入文件 (与 --data-hex 互斥)")
    p_wr.add_argument(
        "--args", default="bytes",
        help="参数模式: bytes(ptr,len) / none / i32:ptr,len / i64:...",
    )
    p_wr.add_argument(
        "--ret", default="cstr",
        help="返回模式: cstr / i32 / i64 / void / cstr_len:导出名 / fixed:地址:长度",
    )
    p_wr.add_argument("--malloc", dest="malloc_export", default="", help="模块内的 malloc 导出名")
    p_wr.add_argument("--ptr", dest="input_ptr", default="", help="输入写入地址, 如 0x1000; 留空自动")
    p_wr.add_argument("--init", default="", help="初始化导出函数, 逗号分隔, 如 __wasm_call_ctors")
    p_wr.add_argument("--exec-timeout", type=float, default=20, help="执行超时秒数 (默认 20)")
    p_wr.set_defaults(func=cmd_wasm_run)

    p_wd = wsub.add_parser(
        "discover", parents=[common], help="从网页或本地 HTML 里发现 .wasm 地址"
    )
    p_wd.add_argument("target", help="网页 URL 或本地 HTML 路径")
    p_wd.add_argument("--describe", action="store_true", help="下载并解析每个模块")
    p_wd.set_defaults(func=cmd_wasm_discover)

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


def _launch_gui() -> int:
    try:
        from .gui import main as gui_main
    except Exception as exc:
        log(f"[错误] 无法启动图形界面: {exc}")
        return 1
    return int(gui_main() or 0)


def _check_startup_updates() -> None:
    if os.environ.get("CRAWLER_NO_UPDATE_CHECK"):
        return
    try:
        if not sys.stdin.isatty():
            return
    except Exception:
        return
    try:
        updates = updater_mod.check_updates()
    except Exception:
        return
    if not updates:
        return
    for update in updates:
        log(updater_mod.format_update_line(update))
    for update in updates:
        name = str(update.get("name") or "")
        latest = str(update.get("latest") or "")
        try:
            answer = input(f"是否下载 {name} {latest}? [y/N] ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            log("")
            return
        if answer not in ("y", "yes"):
            continue
        log(f"[更新] 正在下载 {name} {latest}...")
        try:
            result = updater_mod.download_update(update)
        except Exception as exc:
            log(f"[更新] 下载 {name} 失败: {exc}")
            continue
        log(updater_mod.format_download_result(result))


def main() -> None:
    global DEBUG
    try:
        core.ensure_data_dir()
    except Exception:
        pass
    if not sys.argv[1:]:
        _launch_gui()
        return
    if not any(arg in ("-h", "--help", "--version") for arg in sys.argv[1:]):
        try:
            _check_startup_updates()
        except Exception:
            pass
    argv = sys.argv[1:]
    wait = "--wait" in argv
    argv = [a for a in argv if a != "--wait"]
    # 直接传网址时自动走 auto 子命令
    commands = {"auto", "releases", "search", "scan", "file", "images", "video", "music", "wasm", "config", "deps"}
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
    DEBUG = bool(getattr(args, "debug", False))
    core.DEBUG = DEBUG
    func = getattr(args, "func", None)
    result = 0
    if func is None:
        parser.print_help()
    else:
        try:
            result = func(args)
        except Exception as exc:  # noqa: BLE001
            log(f"[错误] {exc}")
            if DEBUG:
                import traceback

                traceback.print_exc()
            result = 1
    if wait:
        input("\n按回车退出 ...")
    if result is None:
        return 0
    if isinstance(result, bool):
        return 0 if result else 1
    try:
        return int(result)
    except (TypeError, ValueError):
        return 1


if __name__ == "__main__":
    sys.exit(main())
