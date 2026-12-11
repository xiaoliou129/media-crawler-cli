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
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import requests

from . import core
from .core import DownloadOptions, DownloadResult, safe_name
from .media import video_download_urls

__all__ = [
    "BilibiliError",
    "download_collection",
    "expand",
    "is_bilibili",
    "parse_url",
]

_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
)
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
    return {
        "User-Agent": _BROWSER_UA,
        "Referer": "https://www.bilibili.com/",
    }


def _get_json(
    url: str,
    session: requests.Session,
    timeout: float,
    stealth: str = "auto",
) -> dict[str, Any]:
    """请求 bilibili 接口, 优先 TLS 指纹后端, 失败回退 requests。"""
    from . import stealth as stealth_bridge

    headers = _session_headers()
    data: Any = None
    if stealth and stealth_bridge.normalize_mode(stealth) != "off":
        resp = stealth_bridge.get(url, headers=headers, timeout=timeout, backend=stealth)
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
    if data.get("code") not in (0, None):
        raise BilibiliError(
            f"接口返回错误 code={data.get('code')}: {data.get('message') or data.get('msg') or ''}"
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
) -> dict[str, Any] | None:
    videos: list[dict[str, Any]] = []
    title = ""
    page = 1
    while True:
        url = _API_SEASON.format(mid=mid, sid=sid, page=page)
        payload = _get_json(url, session, timeout, stealth)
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
        return _load_season(mid, sid, session, timeout, stealth, limit=limit)

    bvid = str(parsed.get("bvid") or "")
    if not bvid:
        return None
    payload = _get_json(_API_VIEW.format(bvid=bvid), session, timeout, stealth)
    info = _videos_from_view(payload, bvid)
    if info is None:
        return None

    page = int(parsed.get("page") or 0)
    if info["kind"] in ("collection", "multi") and page > 1:
        # 用户指定了分 P: 只下这一 P
        chosen = next((item for item in info["videos"] if item["page"] == page), None)
        if chosen is not None and info["kind"] == "multi":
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
            sub = video_download_urls(
                [str(item["url"])],
                replace(opts, out_dir=root),
                method="yt-dlp",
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
