"""bilibili 合集 / 多 P 展开与批量下载。

支持:
- 普通视频 https://www.bilibili.com/video/BV1xx411c7mD
- 多 P 视频 (同一 BV 下的分 P)
- UP 主合集 (视频页里的 ugc_season, 或合集页 .../collectiondetail?sid=...)
- b23.tv 短链 (自动跟随跳转)

只读取公开接口, 不需要登录; 下载交给 yt-dlp。
"""
from __future__ import annotations

import re
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

import requests

from . import core
from .core import DownloadOptions, DownloadResult, resolve_bin, run_command, safe_name
from .cookies import load_cookie_dict
from .headers import desktop_headers
from .media import video_download_urls

__all__ = [
    "BilibiliError",
    "download_collection",
    "download_single",
    "expand",
    "is_bilibili",
    "parse_url",
]

_API_VIEW = "https://api.bilibili.com/x/web-interface/view?bvid={bvid}"
_API_SEASON = (
    "https://api.bilibili.com/x/polymer/web-space/seasons_archives_list"
    "?mid={mid}&season_id={sid}&page_num={page}&page_size=100&sort_reverse=false"
)

_BV_RE = re.compile(r"(BV[0-9A-Za-z]{10})")
_SHORT_HOSTS = {"b23.tv", "bili2233.cn"}


class BilibiliError(RuntimeError):
    """bilibili 接口请求或数据解析失败。"""


def is_bilibili(url: str) -> bool:
    """判断是否为 bilibili / b23 短链。"""
    try:
        host = (urlparse(url).hostname or "").lower()
    except ValueError:
        return False
    return host == "bilibili.com" or host.endswith(".bilibili.com") or host in _SHORT_HOSTS


def parse_url(url: str) -> dict[str, Any] | None:
    """从网址中解析出 bvid / 分 P / 合集标识; 不认识返回 None。"""
    try:
        parsed = urlparse(url)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    query = parse_qs(parsed.query)

    if host in _SHORT_HOSTS:
        return {"kind": "short", "url": url}

    if host == "space.bilibili.com" or host.endswith(".space.bilibili.com"):
        parts = [part for part in parsed.path.split("/") if part]
        if "collectiondetail" in parts and query.get("sid"):
            mid = parts[0] if parts and parts[0].isdigit() else ""
            return {
                "kind": "collection",
                "mid": mid,
                "sid": query["sid"][0],
                "url": url,
            }
        return None

    if host == "bilibili.com" or host.endswith(".bilibili.com"):
        match = re.search(r"/video/(BV[0-9A-Za-z]{10})", parsed.path)
        if match:
            page = 0
            raw_page = (query.get("p") or [""])[0]
            if raw_page.isdigit():
                page = int(raw_page)
            return {
                "kind": "video",
                "bvid": match.group(1),
                "page": page,
                "url": url,
            }
        # 合集播放页 /list/... 里一般也带 bvid
        bvid = _BV_RE.search(url)
        if bvid and "/list/" in parsed.path:
            return {"kind": "video", "bvid": bvid.group(1), "page": 0, "url": url}
    return None


def _session_headers() -> dict[str, str]:
    return desktop_headers(referer="https://www.bilibili.com/")


def _get_json(
    url: str,
    session: requests.Session,
    timeout: float,
    stealth: str = "auto",
    *,
    params: dict[str, Any] | None = None,
    cookie: str | None = None,
    proxy: str | None = None,
) -> dict[str, Any]:
    """请求 bilibili 接口, 优先 TLS 指纹后端, 失败回退 requests。"""
    from . import stealth as stealth_bridge

    if params:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}{urlencode(params)}"
    headers = _session_headers()
    if cookie:
        headers["Cookie"] = cookie
    data: Any = None
    if stealth and stealth_bridge.normalize_mode(stealth) != "off":
        resp = stealth_bridge.get(
            url,
            headers=headers,
            cookie=cookie or None,
            timeout=timeout,
            backend=stealth,
            proxy=proxy,
        )
        if resp is not None and resp.status < 400 and resp.body:
            try:
                data = resp.json()
            except ValueError:
                data = None
    if data is None:
        try:
            r = session.get(url, headers=headers, timeout=timeout)
            r.raise_for_status()
            data = r.json()
        except Exception as exc:  # noqa: BLE001
            raise BilibiliError(f"接口请求失败: {exc}") from exc
    if not isinstance(data, dict):
        raise BilibiliError("接口返回的不是 JSON 对象")
    code = data.get("code")
    if code is not None and str(code).strip() not in ("", "0"):
        raise BilibiliError(
            f"接口返回错误 code={code}: {data.get('message') or data.get('msg') or ''}"
        )
    payload = data.get("data")
    return payload if isinstance(payload, dict) else {}


def _videos_from_view(payload: dict[str, Any], fallback_bvid: str = "") -> dict[str, Any] | None:
    """把 view 接口数据转成统一的 {kind, title, videos}。"""
    bvid = str(payload.get("bvid") or fallback_bvid)
    title = str(payload.get("title") or bvid or "bilibili")
    season = payload.get("ugc_season") or {}
    episodes = []
    for section in season.get("sections") or []:
        episodes.extend(section.get("episodes") or [])
    if episodes:
        videos = []
        for index, episode in enumerate(episodes, 1):
            ep_bvid = str(episode.get("bvid") or "")
            if not ep_bvid:
                continue
            videos.append(
                {
                    "index": index,
                    "bvid": ep_bvid,
                    "page": 1,
                    "title": str(episode.get("title") or ep_bvid),
                    "url": f"https://www.bilibili.com/video/{ep_bvid}",
                }
            )
        if videos:
            return {
                "kind": "collection",
                "title": str(season.get("title") or title),
                "season_id": season.get("id") or season.get("season_id"),
                "videos": videos,
            }

    pages = payload.get("pages") or []
    if len(pages) > 1:
        videos = []
        for index, page in enumerate(pages, 1):
            number = int(page.get("page") or index)
            videos.append(
                {
                    "index": index,
                    "bvid": bvid,
                    "page": number,
                    "title": str(page.get("part") or f"P{number}"),
                    "url": f"https://www.bilibili.com/video/{bvid}?p={number}",
                }
            )
        return {"kind": "multi", "title": title, "videos": videos}

    if not bvid:
        return None
    page = 1
    if pages:
        page = int(pages[0].get("page") or 1)
    return {
        "kind": "single",
        "title": title,
        "videos": [
            {
                "index": 1,
                "bvid": bvid,
                "page": page,
                "title": title,
                "url": f"https://www.bilibili.com/video/{bvid}",
            }
        ],
    }


def _videos_from_season(payload: dict[str, Any], fallback_sid: str = "") -> dict[str, Any] | None:
    """把 seasons_archives_list 数据转成统一的 {kind, title, videos}。"""
    meta = payload.get("meta") or {}
    archives = payload.get("archives") or []
    if not archives:
        return None
    videos = []
    for index, item in enumerate(archives, 1):
        bvid = str(item.get("bvid") or "")
        if not bvid:
            continue
        videos.append(
            {
                "index": index,
                "bvid": bvid,
                "page": 1,
                "title": str(item.get("title") or bvid),
                "url": f"https://www.bilibili.com/video/{bvid}",
            }
        )
    if not videos:
        return None
    return {
        "kind": "collection",
        "title": str(meta.get("name") or meta.get("title") or f"合集 {fallback_sid}"),
        "season_id": meta.get("season_id") or fallback_sid,
        "videos": videos,
    }


def _resolve_short(url: str, session: requests.Session, timeout: float) -> str:
    """跟随 b23.tv 短链, 返回最终网址。"""
    headers = _session_headers()
    try:
        r = session.get(url, headers=headers, timeout=timeout, allow_redirects=True, stream=True)
        final = r.url or url
        r.close()
        return final
    except Exception:  # noqa: BLE001
        return url


def _load_season(
    mid: str,
    sid: str,
    session: requests.Session,
    timeout: float,
    stealth: str,
    *,
    limit: int = 0,
    proxy: str | None = None,
) -> dict[str, Any] | None:
    videos: list[dict[str, Any]] = []
    title = ""
    page = 1
    while True:
        url = _API_SEASON.format(mid=mid, sid=sid, page=page)
        payload = _get_json(url, session, timeout, stealth, proxy=proxy)
        meta = payload.get("meta") or {}
        if not title:
            title = str(meta.get("name") or meta.get("title") or f"合集 {sid}")
        archives = payload.get("archives") or []
        for item in archives:
            bvid = str(item.get("bvid") or "")
            if not bvid:
                continue
            videos.append(
                {
                    "index": len(videos) + 1,
                    "bvid": bvid,
                    "page": 1,
                    "title": str(item.get("title") or bvid),
                    "url": f"https://www.bilibili.com/video/{bvid}",
                }
            )
            if limit and len(videos) >= limit:
                break
        info = payload.get("page") or {}
        total = int(info.get("total") or len(videos))
        if (limit and len(videos) >= limit) or len(videos) >= total or not archives:
            break
        page += 1
    if not videos:
        return None
    return {"kind": "collection", "title": title, "season_id": sid, "videos": videos}


def expand(
    url: str,
    session: requests.Session,
    timeout: float = 30.0,
    *,
    stealth: str = "auto",
    limit: int = 0,
    expand_season: bool = True,
    proxy: str | None = None,
) -> dict[str, Any] | None:
    """展开 bilibili 链接; 返回 {kind, title, videos}, 不认识/失败返回 None。

    kind: collection(合集) / multi(多 P) / single(单视频)
    expand_season 为 False 时, 单个视频链接即使属于合集/多 P, 也只返回该视频。
    """
    parsed = parse_url(url)
    if parsed is None:
        return None
    if parsed["kind"] == "short":
        url = _resolve_short(url, session, timeout)
        parsed = parse_url(url)
        if parsed is None:
            return None

    if parsed["kind"] == "collection":
        mid = str(parsed.get("mid") or "")
        sid = str(parsed.get("sid") or "")
        if not sid:
            return None
        if not mid:
            # 合集页 URL 不带 mid 时, 先走一次重定向拿最终地址
            final = _resolve_short(url, session, timeout)
            reparsed = parse_url(final)
            if reparsed and reparsed.get("mid"):
                mid = str(reparsed["mid"])
        if not mid:
            return None
        return _load_season(mid, sid, session, timeout, stealth, limit=limit, proxy=proxy)

    bvid = str(parsed.get("bvid") or "")
    if not bvid:
        return None
    payload = _get_json(_API_VIEW.format(bvid=bvid), session, timeout, stealth, proxy=proxy)
    info = _videos_from_view(payload, bvid)
    if info is None:
        return None

    page = int(parsed.get("page") or 0)
    if info["kind"] in ("collection", "multi") and page > 1:
        # 用户指定了分 P: 只下这一 P; 合集按第 N 集对应 ?p=N
        if info["kind"] == "multi":
            chosen = next((item for item in info["videos"] if item["page"] == page), None)
        else:
            chosen = next((item for item in info["videos"] if item["index"] == page), None)
        if chosen is not None:
            return {"kind": "single", "title": chosen["title"], "videos": [chosen]}
    if not expand_season and info["kind"] in ("collection", "multi"):
        # 默认只下载用户点开的那一个视频, 而不是整个合集/全部分 P
        chosen = None
        current = str(parsed.get("bvid") or bvid or "")
        if current:
            chosen = next((item for item in info["videos"] if item.get("bvid") == current), None)
        if chosen is None and page:
            chosen = next((item for item in info["videos"] if item["page"] == page), None)
        if chosen is None:
            chosen = info["videos"][0]
        return {"kind": "single", "title": chosen["title"], "videos": [chosen]}
    if limit and len(info["videos"]) > limit:
        info = dict(info)
        info["videos"] = info["videos"][:limit]
    return info


_API_PLAYURL = "https://api.bilibili.com/x/player/playurl"


def _opts_cookie(opts: DownloadOptions) -> str:
    """拼出 opts 里的 Cookie 头。"""
    parts = []
    if opts.cookie:
        parts.append(opts.cookie.strip().rstrip(";"))
    if opts.cookie_file:
        try:
            cookies = load_cookie_dict(opts.cookie_file, domains=("bilibili",))
        except Exception:  # noqa: BLE001
            cookies = {}
        if cookies:
            parts.append("; ".join(f"{key}={value}" for key, value in cookies.items()))
    return "; ".join(part for part in parts if part)


def _pick_video_stream(dash: dict[str, Any]) -> dict[str, Any] | None:
    """挑一个视频流: 优先 AVC (兼容性好), 再按清晰度。"""
    streams = [item for item in (dash.get("video") or []) if item.get("baseUrl") or item.get("base_url")]
    if not streams:
        return None

    def score(item: dict[str, Any]) -> tuple[int, int, int]:
        codec = str(item.get("codecs") or "")
        return (
            1 if codec.startswith("avc1") else 0,
            int(item.get("id") or 0),
            int(item.get("bandwidth") or 0),
        )

    return max(streams, key=score)


def _pick_audio_stream(dash: dict[str, Any]) -> dict[str, Any] | None:
    """挑音质最高的音频流。"""
    streams = [item for item in (dash.get("audio") or []) if item.get("baseUrl") or item.get("base_url")]
    if not streams:
        return None
    return max(streams, key=lambda item: int(item.get("bandwidth") or 0))


def _stream_urls(stream: dict[str, Any] | None) -> list[str]:
    """返回主地址 + 备用地址 (去重保序)。"""
    if not stream:
        return []
    raw = [stream.get("baseUrl") or stream.get("base_url") or ""]
    raw += list(stream.get("backupUrl") or stream.get("backup_url") or [])
    result: list[str] = []
    for url in raw:
        text = str(url or "")
        if text and text not in result:
            result.append(text)
    return result


def _download_stream(
    urls: list[str],
    dest: Path,
    opts: DownloadOptions,
    headers: dict[str, str],
    cookie: str,
) -> bool:
    """依次尝试多个 CDN 地址下载到 dest; 成功返回 True。"""
    from . import stealth as stealth_bridge

    for url in urls:
        resp = stealth_bridge.download(
            url,
            dest,
            headers=headers,
            cookie=cookie or None,
            timeout=opts.timeout,
            backend=opts.stealth,
            proxy=opts.proxy,
        )
        if resp is not None and resp.status < 400 and dest.is_file() and dest.stat().st_size > 0:
            return True
    session = opts.session()
    fallback_headers = dict(headers)
    if cookie:
        fallback_headers["Cookie"] = cookie
    try:
        for url in urls:
            try:
                with session.get(url, headers=fallback_headers, stream=True, timeout=opts.timeout) as r:
                    if r.status_code >= 400:
                        continue
                    with open(dest, "wb") as fh:
                        for chunk in r.iter_content(256 * 1024):
                            if chunk:
                                fh.write(chunk)
                if dest.is_file() and dest.stat().st_size > 0:
                    return True
            except Exception:  # noqa: BLE001
                continue
    finally:
        close = getattr(session, "close", None)
        if close is not None:
            close()
    return False


def _mux_av(
    video_path: Path,
    audio_path: Path | None,
    output: Path,
    opts: DownloadOptions,
) -> bool:
    """用 ffmpeg 把分离的音视频合并成 mp4。"""
    ffmpeg = resolve_bin("ffmpeg")
    if not ffmpeg:
        return False
    cmd = [ffmpeg, "-y"]
    if opts.ffmpeg_quiet:
        cmd += ["-loglevel", "error"]
    cmd += ["-i", str(video_path)]
    if audio_path is not None:
        cmd += ["-i", str(audio_path), "-map", "0:v:0", "-map", "1:a:0"]
    cmd += ["-c", "copy", "-movflags", "+faststart", str(output)]
    return run_command(cmd).returncode == 0 and output.is_file() and output.stat().st_size > 0


def _durl_urls(item: dict[str, Any]) -> list[str]:
    raw = [item.get("url") or ""]
    raw += list(item.get("backup_url") or item.get("backupUrl") or [])
    result: list[str] = []
    for url in raw:
        text = str(url or "")
        if text and text not in result:
            result.append(text)
    return result


def _mux_durl(segments: list[Path], output: Path, opts: DownloadOptions) -> bool:
    """把 durl 多个分段用 ffmpeg concat 合并输出。"""
    ffmpeg = resolve_bin("ffmpeg")
    if not ffmpeg:
        return False
    list_path = segments[0].parent / "durl.txt"
    with open(list_path, "w", encoding="utf-8") as fh:
        for segment in segments:
            path = str(segment).replace("\\", "/").replace("'", "'\\''")
            fh.write(f"file '{path}'\n")
    cmd = [ffmpeg, "-y"]
    if opts.ffmpeg_quiet:
        cmd += ["-loglevel", "error"]
    cmd += [
        "-f", "concat", "-safe", "0", "-i", str(list_path),
        "-c", "copy", str(output),
    ]
    return run_command(cmd).returncode == 0 and output.is_file() and output.stat().st_size > 0


def _download_durl(
    durl: list[Any],
    tmpdir: Path,
    output: Path,
    opts: DownloadOptions,
    headers: dict[str, str],
    cookie: str,
) -> bool:
    """下载 durl 渐进流 (单个或多个分段), 合并为 mp4。"""
    entries = [item for item in durl if isinstance(item, dict) and _durl_urls(item)]
    if not entries:
        return False
    segments: list[Path] = []
    for index, item in enumerate(entries):
        dest = tmpdir / f"durl_{index}.bin"
        if not _download_stream(_durl_urls(item), dest, opts, headers, cookie):
            return False
        segments.append(dest)
    if len(segments) == 1:
        return _mux_av(segments[0], None, output, opts)
    return _mux_durl(segments, output, opts)


def _download_via_api(
    bvid: str,
    page: int,
    opts: DownloadOptions,
    *,
    name: str | None = None,
    audio_only: bool = False,
    audio_format: str = "mp3",
    **kwargs: Any,
) -> bool:
    """yt-dlp 失败时, 直接用 playurl 接口的 CDN 地址下载并合并。

    B 站会给每个流多个 CDN 地址, 其中 PCDN (mcdn.bilivideo.cn) 在部分网络下
    会被拒绝连接; yt-dlp 只用 baseUrl, 这里会依次尝试 baseUrl 与 backupUrl。
    """
    session = opts.session()
    try:
        cookie = _opts_cookie(opts)
        stealth = str(getattr(opts, "stealth", "auto") or "auto")
        view = _get_json(
            _API_VIEW.format(bvid=bvid),
            session,
            opts.timeout,
            stealth,
            cookie=cookie or None,
            proxy=opts.proxy,
        )
        pages = view.get("pages") or []
        target_page = int(page or 1)
        chosen = next(
            (item for item in pages if int(item.get("page") or 0) == target_page),
            None,
        )
        if chosen is not None:
            cid = str(chosen.get("cid") or "")
        elif target_page == 1 and len(pages) <= 1:
            cid = str((pages[0] if pages else {}).get("cid") or view.get("cid") or "")
        else:
            core.log(f"[bilibili] 未找到第 {target_page} P 的 cid")
            return False
        title = str(view.get("title") or bvid)
        if not cid:
            return False
        data = _get_json(
            _API_PLAYURL,
            session,
            opts.timeout,
            stealth,
            params={"bvid": bvid, "cid": cid, "fnval": 4048, "fourk": 1},
            cookie=cookie or None,
            proxy=opts.proxy,
        )
        dash = data.get("dash") if isinstance(data.get("dash"), dict) else {}
        out_dir = Path(opts.out_dir).expanduser()
        out_dir.mkdir(parents=True, exist_ok=True)
        stem = safe_name(name or title, bvid)
        headers = desktop_headers(
            referer=f"https://www.bilibili.com/video/{bvid}/",
            extra=getattr(opts, "headers", None),
        )
        with tempfile.TemporaryDirectory(prefix=".bili_", dir=str(out_dir)) as tmp:
            tmpdir = Path(tmp)
            durl = data.get("durl") if isinstance(data.get("durl"), list) else []
            audio_stream = _pick_audio_stream(dash)
            if audio_only:
                if audio_stream is None:
                    return False
                audio_path = tmpdir / "audio.m4s"
                if not _download_stream(
                    _stream_urls(audio_stream), audio_path, opts, headers, cookie
                ):
                    return False
                return bool(
                    video_download_urls(
                        [str(audio_path)],
                        opts,
                        method="ffmpeg",
                        name=stem,
                        audio_only=True,
                        audio_format=audio_format,
                    )
                )
            video_stream = _pick_video_stream(dash)
            if video_stream is None:
                if not durl:
                    return False
                return _download_durl(
                    durl, tmpdir, out_dir / f"{stem}.mp4", opts, headers, cookie
                )
            video_path = tmpdir / "video.m4s"
            if not _download_stream(
                _stream_urls(video_stream), video_path, opts, headers, cookie
            ):
                return False
            audio_path: Path | None = None
            if audio_stream is not None:
                candidate = tmpdir / "audio.m4s"
                if not _download_stream(
                    _stream_urls(audio_stream), candidate, opts, headers, cookie
                ):
                    # 音频流失败时不能静默 mux 成无声 mp4 并报成功
                    core.log("[错误] 音频流下载失败，放弃本次下载。")
                    return False
                audio_path = candidate
            return _mux_av(video_path, audio_path, out_dir / f"{stem}.mp4", opts)
    finally:
        close = getattr(session, "close", None)
        if close is not None:
            close()


def _download_one(
    item: dict[str, Any],
    opts: DownloadOptions,
    *,
    name: str | None = None,
    **kwargs: Any,
) -> DownloadResult:
    """先走 yt-dlp; 失败且能拿到 bvid 时改用接口直链。"""
    result = video_download_urls([str(item["url"])], opts, method="yt-dlp", name=name, **kwargs)
    if result:
        return result
    bvid = str(item.get("bvid") or "")
    if not bvid:
        return result
    core.log(f"[bilibili] yt-dlp 失败, 改用接口 CDN 直链重试: {bvid}")
    ok = _download_via_api(
        bvid,
        int(item.get("page") or 1),
        opts,
        name=name or str(item.get("title") or ""),
        **kwargs,
    )
    return DownloadResult(ok=ok, succeeded=1 if ok else 0, failed=0 if ok else 1)


def download_single(
    info: dict[str, Any],
    opts: DownloadOptions,
    *,
    name: str | None = None,
    **kwargs: Any,
) -> DownloadResult:
    """下载单个视频 (含 yt-dlp 失败后的接口直链回退)。"""
    videos = info.get("videos") or []
    if not videos:
        return DownloadResult(ok=False, succeeded=0, failed=0)
    return _download_one(videos[0], opts, name=name, **kwargs)


def download_collection(
    info: dict[str, Any],
    opts: DownloadOptions,
    *,
    workers: int = 1,
    **kwargs: Any,
) -> DownloadResult:
    """逐个下载合集/多 P 里的视频, 输出到 <output>/<合集名>/NN - <标题>。"""
    videos = info.get("videos") or []
    if not videos:
        return DownloadResult(ok=False, succeeded=0, failed=0)
    root = Path(opts.out_dir).expanduser() / safe_name(str(info.get("title") or "bilibili"), "bilibili")
    root.mkdir(parents=True, exist_ok=True)
    total = len(videos)
    result = DownloadResult(ok=False, succeeded=0, failed=0)

    def run(item: dict[str, Any]) -> bool:
        index = int(item.get("index") or 0)
        name = f"{index:02d} - {safe_name(str(item.get('title') or item.get('bvid') or 'video'), 'video')}"
        try:
            sub = _download_one(
                item,
                replace(opts, out_dir=root),
                name=name,
                **kwargs,
            )
        except Exception as exc:  # noqa: BLE001
            core.log(f"[bilibili] {index:02d}/{total} 下载失败: {exc}")
            return False
        if sub:
            core.log(f"[bilibili] {index:02d}/{total} 完成: {name}")
            return True
        core.log(f"[bilibili] {index:02d}/{total} 失败: {name}")
        return False

    if workers > 1 and total > 1:
        with ThreadPoolExecutor(max_workers=min(workers, total)) as pool:
            for ok in pool.map(run, videos):
                if ok:
                    result.succeeded += 1
                else:
                    result.failed += 1
    else:
        for item in videos:
            if run(item):
                result.succeeded += 1
            else:
                result.failed += 1

    result.ok = result.failed == 0 and result.succeeded > 0
    return result
