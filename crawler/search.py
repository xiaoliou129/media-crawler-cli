from __future__ import annotations

import html
import re
from urllib.parse import urlparse

from . import bilibili as bili_mod
from .cookies import _parse_cookie_string, load_cookie_dict
from .core import DownloadOptions
from .headers import DEFAULT_UA

__all__ = [
    "SearchError",
    "search_bilibili",
    "search_iqiyi",
    "search_douyin",
    "search_netease",
    "search_all",
]

_BILI_SEARCH_URL = "https://api.bilibili.com/x/web-interface/search/type"
_IQIYI_SEARCH_URL = "https://mesh.if.iqiyi.com/portal/lw/search/homePageV3"
_DOUYIN_SEARCH_URL = "https://www.douyin.com/aweme/v1/web/general/search/single/"
_NETEASE_SEARCH_URL = "https://music.163.com/api/cloudsearch/pc"
_SOURCE_ALIASES = {
    "all": "all",
    "bilibili": "bilibili",
    "b站": "bilibili",
    "blbl": "bilibili",
    "douyin": "douyin",
    "抖音": "douyin",
    "iqiyi": "iqiyi",
    "爱奇艺": "iqiyi",
    "netease": "netease",
    "网易云": "netease",
    "网易云音乐": "netease",
    "163": "netease",
}
_SOURCE_LABELS = {
    "bilibili": "B站",
    "douyin": "抖音",
    "iqiyi": "爱奇艺",
    "netease": "网易云音乐",
}


class SearchError(RuntimeError):
    pass


def _clean_text(value) -> str:
    text = html.unescape(str(value or ""))
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _https_url(value) -> str:
    url = str(value or "").strip()
    if url.startswith("//"):
        url = "https:" + url
    elif url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    return url


def _format_duration(value) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, (int, float)):
        seconds = float(value)
        if seconds > 1000:
            seconds /= 1000.0
        total = int(seconds)
        return f"{total // 60:02d}:{total % 60:02d}"
    text = str(value).strip()
    if text.isdigit():
        return _format_duration(int(text))
    return text


def _dedupe(results):
    seen = set()
    out = []
    for item in results:
        key = (item.get("source"), item.get("url") or item.get("title"))
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def _make_result(
    source,
    kind,
    title,
    author="",
    url="",
    cover="",
    duration="",
    description="",
    image_urls=None,
    play_count=None,
    **extra,
):
    item = {
        "source": source,
        "kind": kind,
        "title": _clean_text(title),
        "author": _clean_text(author),
        "url": _https_url(url),
        "cover": _https_url(cover),
        "duration": duration or "",
        "description": _clean_text(description),
        "image_urls": [_https_url(u) for u in (image_urls or []) if str(u or "").strip()],
        "play_count": play_count if play_count is not None else "",
    }
    item.update(extra)
    return item


def _normalize_source(value) -> str:
    key = str(value or "").strip().lower()
    return _SOURCE_ALIASES.get(key, "")


def _source_list(sources) -> list[str]:
    if isinstance(sources, str):
        raw = re.split(r"[,，\s]+", sources.strip())
    else:
        raw = list(sources or [])
    selected = []
    for token in raw:
        source = _normalize_source(token)
        if not source:
            continue
        if source == "all":
            return ["bilibili", "douyin", "iqiyi", "netease"]
        if source not in selected:
            selected.append(source)
    return selected


def search_bilibili(
    keyword: str,
    page: int = 1,
    limit: int = 20,
    *,
    kind: str = "all",
    opts: DownloadOptions | None = None,
    session=None,
) -> list[dict]:
    keyword = str(keyword or "").strip()
    if not keyword:
        raise SearchError("请输入搜索关键词")
    kind = (kind or "all").lower()
    if kind == "music":
        return []
    opts = opts or DownloadOptions()
    session = session or opts.session()
    page = max(1, int(page or 1))
    limit = max(1, int(limit or 20))
    headers = {"User-Agent": opts.ua or DEFAULT_UA, "Referer": "https://www.bilibili.com/"}
    try:
        session.get("https://www.bilibili.com/", headers=headers, timeout=opts.timeout)
    except Exception:
        pass
    results = []
    if kind in ("all", "video"):
        params = {
            "search_type": "video",
            "keyword": keyword,
            "page": page,
            "page_size": min(limit, 50),
            "order": "totalrank",
            "from_source": "webtop_search",
            "spm_id_from": "333.1007",
            "search_source": 5,
        }
        try:
            data = bili_mod._get_json(
                _BILI_SEARCH_URL,
                session,
                opts.timeout,
                opts.stealth,
                params=params,
                cookie=opts.cookie or None,
                proxy=opts.proxy or None,
            )
        except Exception as exc:
            raise SearchError(f"B站搜索失败: {exc}") from exc
        for raw in data.get("result") or []:
            if not isinstance(raw, dict):
                continue
            bvid = str(raw.get("bvid") or "").strip()
            url = f"https://www.bilibili.com/video/{bvid}" if bvid else raw.get("arcurl")
            if not url:
                continue
            results.append(
                _make_result(
                    "bilibili",
                    "video",
                    raw.get("title"),
                    author=raw.get("author"),
                    url=url,
                    cover=raw.get("pic"),
                    duration=_format_duration(raw.get("duration")),
                    description=raw.get("description"),
                    play_count=raw.get("play"),
                    bvid=bvid,
                    typename=raw.get("typename") or "",
                )
            )
    if kind in ("all", "image"):
        params = {
            "search_type": "article",
            "keyword": keyword,
            "page": page,
            "page_size": min(limit, 50),
            "order": "totalrank",
            "from_source": "webtop_search",
            "spm_id_from": "333.1007",
            "search_source": 5,
        }
        try:
            data = bili_mod._get_json(
                _BILI_SEARCH_URL,
                session,
                opts.timeout,
                opts.stealth,
                params=params,
                cookie=opts.cookie or None,
                proxy=opts.proxy or None,
            )
        except Exception as exc:
            raise SearchError(f"B站图片搜索失败: {exc}") from exc
        for raw in data.get("result") or []:
            if not isinstance(raw, dict):
                continue
            article_id = raw.get("id")
            if not article_id:
                continue
            image_urls = raw.get("image_urls") or []
            if isinstance(image_urls, str):
                image_urls = [u for u in re.split(r"[,\s]+", image_urls) if u]
            images = [_https_url(u) for u in image_urls if str(u or "").strip()]
            results.append(
                _make_result(
                    "bilibili",
                    "image",
                    raw.get("title"),
                    author=raw.get("author"),
                    url=f"https://www.bilibili.com/read/cv{article_id}",
                    cover=images[0] if images else raw.get("banner_url"),
                    description=raw.get("desc"),
                    image_urls=images,
                    play_count=raw.get("view"),
                    article_id=str(article_id),
                )
            )
    return _dedupe(results)[:limit]


def _collect_iqiyi_entries(node, out):
    if isinstance(node, dict):
        title = node.get("title")
        page_url = node.get("pageUrl") or node.get("page_url")
        if title and page_url:
            out.append(node)
        for value in node.values():
            if isinstance(value, (dict, list)):
                _collect_iqiyi_entries(value, out)
    elif isinstance(node, list):
        for value in node:
            if isinstance(value, (dict, list)):
                _collect_iqiyi_entries(value, out)


def search_iqiyi(
    keyword: str,
    page: int = 1,
    limit: int = 20,
    *,
    kind: str = "all",
    opts: DownloadOptions | None = None,
    session=None,
) -> list[dict]:
    keyword = str(keyword or "").strip()
    if not keyword:
        raise SearchError("请输入搜索关键词")
    kind = (kind or "all").lower()
    if kind in ("image", "music"):
        return []
    opts = opts or DownloadOptions()
    session = session or opts.session()
    page = max(1, int(page or 1))
    limit = max(1, int(limit or 20))
    params = {
        "key": keyword,
        "page": page,
        "pageNum": page,
        "pageSize": min(max(limit, 20), 50),
    }
    headers = {
        "User-Agent": opts.ua or DEFAULT_UA,
        "Referer": "https://www.iqiyi.com/",
    }
    try:
        response = session.get(
            _IQIYI_SEARCH_URL, params=params, headers=headers, timeout=opts.timeout
        )
        status = int(getattr(response, "status_code", 200) or 200)
        if status >= 400:
            raise SearchError(f"接口请求失败: HTTP {status}")
        payload = response.json()
    except SearchError:
        raise
    except Exception as exc:
        raise SearchError(f"爱奇艺搜索失败: {exc}") from exc
    if not isinstance(payload, dict):
        raise SearchError("爱奇艺搜索失败: 返回数据格式异常")
    data = payload.get("data") or {}
    raw_entries = []
    _collect_iqiyi_entries(data.get("templates") if isinstance(data, dict) else data, raw_entries)
    results = []
    for raw in raw_entries:
        page_url = _https_url(raw.get("pageUrl") or raw.get("page_url"))
        if not page_url.startswith(("http://", "https://")):
            continue
        qipu_id = str(raw.get("qipuId") or raw.get("qipu_id") or raw.get("docId") or "")
        results.append(
            _make_result(
                "iqiyi",
                "video",
                raw.get("title"),
                author=raw.get("uploader") or raw.get("siteName") or "",
                url=page_url,
                cover=raw.get("img") or raw.get("image") or raw.get("poster") or "",
                duration=_format_duration(
                    raw.get("subscriptContent")
                    or raw.get("duration")
                    or raw.get("promptDesc")
                ),
                description=raw.get("brief") or raw.get("subtitle") or raw.get("promptDesc") or "",
                play_count=raw.get("playCount") or raw.get("play_count") or "",
                qipu_id=qipu_id,
                channel=raw.get("channel") or "",
            )
        )
    return _dedupe(results)[:limit]


def _douyin_cookie_header(opts: DownloadOptions) -> str:
    cookies = {}
    if opts.cookie_file:
        cookies.update(
            load_cookie_dict(
                opts.cookie_file, domains=("douyin", "snssdk", "bytedance")
            )
        )
    if opts.cookie:
        cookies.update(_parse_cookie_string(opts.cookie))
    return "; ".join(f"{key}={value}" for key, value in cookies.items() if key)


def _douyin_image_urls(raw: dict) -> list[str]:
    images = raw.get("images")
    if not images:
        image_post = raw.get("image_post_info") or {}
        if isinstance(image_post, dict):
            images = image_post.get("images") or []
    urls = []
    for image in images or []:
        if not isinstance(image, dict):
            continue
        candidates = (
            image.get("url_list")
            or image.get("download_url_list")
            or image.get("urlList")
            or []
        )
        url = ""
        for candidate in candidates:
            text = _https_url(candidate)
            if text.startswith(("http://", "https://")):
                url = text
                break
        if url:
            urls.append(url)
    return urls


def _douyin_aweme_results(aweme: dict) -> dict | None:
    if not isinstance(aweme, dict):
        return None
    aweme_id = str(aweme.get("aweme_id") or aweme.get("awemeId") or "").strip()
    if not aweme_id and not aweme.get("desc"):
        return None
    image_urls = _douyin_image_urls(aweme)
    kind = "image" if image_urls else "video"
    video = aweme.get("video") if isinstance(aweme.get("video"), dict) else {}
    cover_list = []
    if isinstance(video.get("cover"), dict):
        cover_list = video["cover"].get("url_list") or []
    if not cover_list:
        cover_list = aweme.get("cover_url_list") or []
    cover = ""
    for candidate in cover_list:
        url = _https_url(candidate)
        if url:
            cover = url
            break
    if not cover and image_urls:
        cover = image_urls[0]
    author = aweme.get("author") if isinstance(aweme.get("author"), dict) else {}
    stats = aweme.get("statistics") if isinstance(aweme.get("statistics"), dict) else {}
    url = ""
    if aweme_id:
        section = "note" if kind == "image" else "video"
        url = f"https://www.douyin.com/{section}/{aweme_id}"
    if not url:
        url = _https_url(aweme.get("share_url"))
    title = aweme.get("desc") or aweme.get("preview_title") or aweme_id
    return _make_result(
        "douyin",
        kind,
        title,
        author=author.get("nickname") or author.get("unique_id") or "",
        url=url,
        cover=cover,
        duration=_format_duration(video.get("duration")),
        description=aweme.get("desc") or "",
        image_urls=image_urls,
        play_count=stats.get("play_count") or stats.get("digg_count") or "",
        like_count=stats.get("digg_count") or "",
        aweme_id=aweme_id,
    )


def search_douyin(
    keyword: str,
    page: int = 1,
    limit: int = 20,
    *,
    kind: str = "all",
    opts: DownloadOptions | None = None,
    session=None,
) -> list[dict]:
    keyword = str(keyword or "").strip()
    if not keyword:
        raise SearchError("请输入搜索关键词")
    kind = (kind or "all").lower()
    if kind == "music":
        return []
    opts = opts or DownloadOptions()
    cookie_header = _douyin_cookie_header(opts)
    if not cookie_header:
        raise SearchError(
            "抖音搜索需要登录 Cookie，请在设置中填写抖音 Cookie 或 Cookie 文件"
        )
    page = max(1, int(page or 1))
    limit = max(1, int(limit or 20))
    offset = (page - 1) * limit
    params = {
        "keyword": keyword,
        "count": min(max(limit, 10), 50),
        "offset": offset,
        "source": "channel_search",
        "search_channel": "aweme_general",
        "search_source": "normal_search",
        "query_correct_type": 1,
        "is_filter_search": 0,
        "device_platform": "webapp",
        "aid": 6383,
        "channel": "channel_pc_web",
        "pc_client_type": 1,
        "version_code": 170400,
        "version_name": "17.4.0",
        "cookie_enabled": "true",
        "browser_language": "zh-CN",
        "browser_platform": "Win32",
        "browser_name": "Edge",
        "browser_version": "17.4.0",
    }
    headers = {
        "User-Agent": opts.ua or DEFAULT_UA,
        "Referer": "https://www.douyin.com/",
        "Cookie": cookie_header,
        "Accept": "application/json, text/plain, */*",
    }
    session = session or opts.session()
    try:
        response = session.get(
            _DOUYIN_SEARCH_URL, params=params, headers=headers, timeout=opts.timeout
        )
        status = int(getattr(response, "status_code", 200) or 200)
        if status >= 400:
            raise SearchError(f"接口请求失败: HTTP {status}")
        payload = response.json()
    except SearchError:
        raise
    except Exception as exc:
        raise SearchError(f"抖音搜索失败: {exc}") from exc
    if not isinstance(payload, dict):
        raise SearchError("抖音搜索失败: 返回数据格式异常")
    status_code = payload.get("status_code")
    if str(status_code) == "2483" or (
        isinstance(payload.get("status_msg"), str)
        and "登录" in payload.get("status_msg")
        and not payload.get("data")
    ):
        raise SearchError(
            "抖音搜索需要登录 Cookie，请在设置中填写有效的抖音 Cookie 或 Cookie 文件"
        )
    if status_code not in (None, 0, "0"):
        message = payload.get("status_msg") or payload.get("message") or ""
        raise SearchError(f"抖音搜索失败: code={status_code} {message}".strip())
    data = payload.get("data")
    entries = []
    if isinstance(data, list):
        entries = data
    elif isinstance(data, dict):
        entries = data.get("data") or data.get("aweme_list") or []
    elif isinstance(payload.get("aweme_list"), list):
        entries = payload.get("aweme_list") or []
    awemes = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        nested = entry.get("aweme_info") or entry.get("aweme")
        if isinstance(nested, dict):
            awemes.append(nested)
            continue
        nested_list = entry.get("aweme_list")
        if isinstance(nested_list, list):
            awemes.extend(item for item in nested_list if isinstance(item, dict))
            continue
        awemes.append(entry)
    results = []
    for aweme in awemes:
        item = _douyin_aweme_results(aweme)
        if item is None:
            continue
        if kind in ("video", "image") and item["kind"] != kind:
            continue
        results.append(item)
    return _dedupe(results)[:limit]


def search_netease(
    keyword: str,
    page: int = 1,
    limit: int = 20,
    *,
    kind: str = "all",
    opts: DownloadOptions | None = None,
    session=None,
) -> list[dict]:
    keyword = str(keyword or "").strip()
    if not keyword:
        raise SearchError("请输入搜索关键词")
    kind = (kind or "all").lower()
    if kind not in ("all", "music"):
        return []
    opts = opts or DownloadOptions()
    session = session or opts.session()
    page = max(1, int(page or 1))
    limit = max(1, int(limit or 20))
    params = {
        "s": keyword,
        "type": 1,
        "limit": min(limit, 50),
        "offset": (page - 1) * limit,
    }
    headers = {
        "User-Agent": opts.ua or DEFAULT_UA,
        "Referer": "https://music.163.com/",
        "Accept": "application/json, text/plain, */*",
    }
    try:
        response = session.get(
            _NETEASE_SEARCH_URL, params=params, headers=headers, timeout=opts.timeout
        )
        status = int(getattr(response, "status_code", 200) or 200)
        if status >= 400:
            raise SearchError(f"接口请求失败: HTTP {status}")
        payload = response.json()
    except SearchError:
        raise
    except Exception as exc:
        raise SearchError(f"网易云音乐搜索失败: {exc}") from exc
    if not isinstance(payload, dict):
        raise SearchError("网易云音乐搜索失败: 返回数据格式异常")
    code = payload.get("code")
    if code not in (None, 200, "200"):
        message = payload.get("message") or payload.get("msg") or ""
        raise SearchError(f"网易云音乐搜索失败: code={code} {message}".strip())
    result = payload.get("result")
    songs = result.get("songs") if isinstance(result, dict) else payload.get("songs")
    results = []
    for song in songs or []:
        if not isinstance(song, dict):
            continue
        song_id = song.get("id") or song.get("song_id")
        if not song_id:
            continue
        artists = song.get("ar") or song.get("artists") or []
        artist_names = []
        for artist in artists:
            if isinstance(artist, dict):
                name = str(artist.get("name") or "").strip()
                if name and name not in artist_names:
                    artist_names.append(name)
        album = song.get("al") or song.get("album") or {}
        if not isinstance(album, dict):
            album = {}
        album_name = str(album.get("name") or song.get("album_name") or "").strip()
        cover = album.get("picUrl") or album.get("pic_url") or ""
        if not cover:
            for artist in artists:
                if not isinstance(artist, dict):
                    continue
                cover = artist.get("img1v1Url") or artist.get("avatar") or ""
                if cover:
                    break
        results.append(
            _make_result(
                "netease",
                "music",
                song.get("name"),
                author=" / ".join(artist_names),
                url=f"https://music.163.com/song?id={song_id}",
                cover=cover,
                duration=_format_duration(song.get("dt") or song.get("duration")),
                description=f"专辑：{album_name}" if album_name else "",
                play_count=song.get("pop") if song.get("pop") is not None else "",
                album=album_name,
                song_id=str(song_id),
            )
        )
    return _dedupe(results)[:limit]


def search_all(
    keyword: str,
    sources="all",
    kind: str = "all",
    page: int = 1,
    limit: int = 20,
    *,
    opts: DownloadOptions | None = None,
) -> dict:
    keyword = str(keyword or "").strip()
    if not keyword:
        raise SearchError("请输入搜索关键词")
    opts = opts or DownloadOptions()
    selected = _source_list(sources)
    if not selected:
        raise SearchError("不支持的搜索来源")
    kind = (kind or "all").lower()
    if kind not in ("all", "video", "image", "music"):
        raise SearchError("不支持的搜索类型")
    handlers = {
        "bilibili": search_bilibili,
        "douyin": search_douyin,
        "iqiyi": search_iqiyi,
        "netease": search_netease,
    }
    results = []
    errors = []
    for source in selected:
        try:
            found = handlers[source](
                keyword, page=page, limit=limit, kind=kind, opts=opts
            )
            results.extend(found)
        except Exception as exc:
            errors.append(
                {
                    "source": source,
                    "label": _SOURCE_LABELS.get(source, source),
                    "message": str(exc),
                }
            )
    results.sort(key=lambda item: selected.index(item.get("source")))
    return {
        "keyword": keyword,
        "sources": selected,
        "kind": kind,
        "page": max(1, int(page or 1)),
        "limit": max(1, int(limit or 20)),
        "results": results,
        "errors": errors,
        "label": _SOURCE_LABELS,
    }
