from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import re
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from . import bilibili as bili_mod
from . import github as github_mod
from .cookies import _parse_cookie_string, load_cookie_dict
from .core import DownloadOptions
from .headers import DEFAULT_UA

__all__ = [
    "SearchError",
    "search_bilibili",
    "search_iqiyi",
    "search_douyin",
    "search_netease",
    "search_qq",
    "search_kugou",
    "search_github",
    "search_all",
]

_BILI_SEARCH_URL = "https://api.bilibili.com/x/web-interface/search/type"
_IQIYI_SEARCH_URL = "https://mesh.if.iqiyi.com/portal/lw/search/homePageV3"
_DOUYIN_SEARCH_URL = "https://www.douyin.com/aweme/v1/web/general/search/single/"
_NETEASE_SEARCH_URL = "https://music.163.com/api/cloudsearch/pc"
_QQ_SEARCH_URL = "https://u6.y.qq.com/cgi-bin/musics.fcg"
_QQ_VKEY_URL = "https://u.y.qq.com/cgi-bin/musicu.fcg"
_QQ_UA = "QQMusic/73282 CFNetwork/3860.100.1 Darwin/25.0.0"
_KUGOU_SEARCH_URL = "https://songsearch.kugou.com/song_search_v2"
_KUGOU_PLAY_URL = "https://m.kugou.com/app/i/getSongInfo.php"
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
    "qq": "qq",
    "qq音乐": "qq",
    "qqmusic": "qq",
    "qmusic": "qq",
    "kugou": "kugou",
    "酷狗": "kugou",
    "酷狗音乐": "kugou",
    "kg": "kugou",
    "github": "github",
    "gh": "github",
    "github releases": "github",
    "github release": "github",
    "githubreleases": "github",
}
_SOURCE_LABELS = {
    "bilibili": "B站",
    "douyin": "抖音",
    "iqiyi": "爱奇艺",
    "netease": "网易云音乐",
    "qq": "QQ音乐",
    "kugou": "酷狗音乐",
    "github": "GitHub Releases",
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


def _format_seconds(value) -> str:
    if value is None or value == "":
        return ""
    try:
        total = int(float(value))
    except (TypeError, ValueError):
        return str(value)
    if total < 0:
        return ""
    return f"{total // 60:02d}:{total % 60:02d}"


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
            return ["bilibili", "douyin", "iqiyi", "netease", "qq", "kugou"]
        if source not in selected:
            selected.append(source)
    return selected


def _all_requested(sources) -> bool:
    if isinstance(sources, str):
        raw = re.split(r"[,，\s]+", sources.strip())
    else:
        raw = list(sources or [])
    return any(_normalize_source(token) == "all" for token in raw)


def _bilibili_cookie_header(opts: DownloadOptions) -> str:
    cookies = {}
    if opts.cookie_file:
        cookies.update(
            load_cookie_dict(
                opts.cookie_file,
                domains=("bilibili.com", "b23.tv", "bilivideo.com", "hdslb.com", "bili2233.cn"),
            )
        )
    if opts.cookie:
        cookies.update(_parse_cookie_string(opts.cookie))
    return "; ".join(f"{key}={value}" for key, value in cookies.items() if key)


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
    cookie_header = _bilibili_cookie_header(opts) or None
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
                cookie=cookie_header,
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
                cookie=cookie_header,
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


def _tea_encrypt_block(y: int, z: int, k: list[int]) -> tuple[int, int]:
    total = 0
    for _ in range(16):
        total = (total + 0x9E3779B9) & 0xFFFFFFFF
        y = (
            y
            + (
                (((z << 4) + k[0]) & 0xFFFFFFFF)
                ^ ((z + total) & 0xFFFFFFFF)
                ^ (((z >> 5) + k[1]) & 0xFFFFFFFF)
            )
        ) & 0xFFFFFFFF
        z = (
            z
            + (
                (((y << 4) + k[2]) & 0xFFFFFFFF)
                ^ ((y + total) & 0xFFFFFFFF)
                ^ (((y >> 5) + k[3]) & 0xFFFFFFFF)
            )
        ) & 0xFFFFFFFF
    return y, z


def _tea_encrypt(data: bytes, key: bytes) -> bytes:
    words = [
        int.from_bytes(key[index * 4 : index * 4 + 4], "big")
        for index in range(4)
    ]
    pad = (8 - ((len(data) + 10) % 8)) % 8
    noise = secrets.token_bytes(pad + 3)
    plain = bytearray(1 + pad + 2 + len(data) + 7)
    plain[0] = (noise[0] & 0xF8) | pad
    plain[1 : pad + 3] = noise[1 : pad + 3].ljust(pad + 2, b"\x00")
    plain[pad + 3 : pad + 3 + len(data)] = data
    out = bytearray(len(plain))
    prev_plain = (0, 0)
    prev_cipher = (0, 0)
    for offset in range(0, len(plain), 8):
        block = bytes(plain[offset : offset + 8])
        current_plain = (
            int.from_bytes(block[:4], "big") ^ prev_cipher[0],
            int.from_bytes(block[4:], "big") ^ prev_cipher[1],
        )
        encrypted = _tea_encrypt_block(current_plain[0], current_plain[1], words)
        current_cipher = (
            (encrypted[0] ^ prev_plain[0]) & 0xFFFFFFFF,
            (encrypted[1] ^ prev_plain[1]) & 0xFFFFFFFF,
        )
        out[offset : offset + 4] = current_cipher[0].to_bytes(4, "big")
        out[offset + 4 : offset + 8] = current_cipher[1].to_bytes(4, "big")
        prev_plain = current_plain
        prev_cipher = current_cipher
    return bytes(out)


def _qq_sign(body: str, uin: str = "", uid: str = "") -> dict[str, str]:
    reversed_body = base64.b64encode(body.encode("utf-8")).decode("ascii")[::-1]
    digest = hmac.new(
        b"9FF169D646A3", reversed_body.encode("utf-8"), hashlib.sha1
    ).digest()
    nonce = bytes(65 + byte % 26 for byte in secrets.token_bytes(12))
    sign = base64.b64encode(nonce + digest).decode("ascii")
    header = f"6&111000&&{uin}&{int(time.time())}&{uid}&"
    sign_bytes = sign.encode("utf-8")
    key = sign_bytes[:8] + sign_bytes[-8:]
    mask = base64.b64encode(_tea_encrypt(header.encode("utf-8"), key)).decode("ascii")
    return {"Sign": sign, "Mask": mask}


def _qq_audio_urls(mids, opts: DownloadOptions, session) -> dict[str, str]:
    mids = [str(mid) for mid in mids if str(mid or "").strip()]
    if not mids:
        return {}
    payload = {
        "comm": {
            "ct": 24,
            "cv": 0,
            "uin": "0",
            "format": "json",
            "platform": "yqq.json",
        },
        "req_0": {
            "module": "vkey.GetVkeyServer",
            "method": "CgiGetVkey",
            "param": {
                "guid": "10000",
                "songmid": mids,
                "songtype": [0] * len(mids),
                "uin": "0",
                "loginflag": 1,
                "platform": "20",
            },
        },
    }
    headers = {
        "User-Agent": opts.ua or DEFAULT_UA,
        "Referer": "https://y.qq.com/",
    }
    try:
        response = session.get(
            _QQ_VKEY_URL,
            params={
                "format": "json",
                "data": json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            },
            headers=headers,
            timeout=opts.timeout,
        )
        status = int(getattr(response, "status_code", 200) or 200)
        if status >= 400:
            return {}
        body = response.json()
    except Exception:
        return {}
    if not isinstance(body, dict):
        return {}
    req = body.get("req_0")
    data = req.get("data") if isinstance(req, dict) else {}
    if not isinstance(data, dict):
        return {}
    sip = data.get("sip") or []
    base = str(sip[0] if isinstance(sip, list) and sip else "")
    urls = {}
    for info in data.get("midurlinfo") or []:
        if not isinstance(info, dict):
            continue
        mid = str(info.get("songmid") or info.get("mid") or "").strip()
        purl = str(info.get("purl") or "").strip()
        if not mid or not purl:
            continue
        urls[mid] = (
            purl if purl.startswith(("http://", "https://")) else base + purl
        )
    return urls


def search_qq(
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
    payload = {
        "comm": {
            "ct": "6",
            "cv": "111000",
            "uid": "",
            "sid": "",
            "OpenUDID": secrets.token_hex(20),
            "gray": "1",
            "patch": "1",
            "nettype": "2",
            "qq": "0",
            "tmeAppID": "qqmusic",
            "authst": "",
        },
        "req": {
            "module": "music.search.SearchCgiService",
            "method": "DoSearchForQQMusicDesktop",
            "param": {
                "num_per_page": min(limit, 50),
                "page_num": page,
                "query": keyword,
                "search_type": 0,
                "highlight": 0,
                "nqc_flag": 0,
                "page_id": 1,
                "grp": 1,
                "search_id": str(int(time.time() * 1000)),
            },
        },
    }
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    headers = {
        "User-Agent": _QQ_UA,
        "Referer": "http://y.qq.com",
        "Content-Type": "application/json",
    }
    headers.update(_qq_sign(body))
    try:
        response = session.post(
            _QQ_SEARCH_URL, data=body, headers=headers, timeout=opts.timeout
        )
        status = int(getattr(response, "status_code", 200) or 200)
        if status >= 400:
            raise SearchError(f"接口请求失败: HTTP {status}")
        payload = response.json()
    except SearchError:
        raise
    except Exception as exc:
        raise SearchError(f"QQ音乐搜索失败: {exc}") from exc
    if not isinstance(payload, dict):
        raise SearchError("QQ音乐搜索失败: 返回数据格式异常")
    code = payload.get("code")
    if code not in (None, 0, "0"):
        message = payload.get("message") or payload.get("msg") or ""
        raise SearchError(f"QQ音乐搜索失败: code={code} {message}".strip())
    req = payload.get("req")
    if not isinstance(req, dict):
        raise SearchError("QQ音乐搜索失败: 返回数据格式异常")
    req_code = req.get("code")
    if req_code not in (None, 0, "0"):
        message = req.get("message") or req.get("msg") or ""
        raise SearchError(f"QQ音乐搜索失败: code={req_code} {message}".strip())
    data = req.get("data") if isinstance(req.get("data"), dict) else {}
    body_data = data.get("body") if isinstance(data.get("body"), dict) else {}
    song_block = body_data.get("song") if isinstance(body_data.get("song"), dict) else {}
    songs = song_block.get("list") or []
    records = []
    for song in songs:
        if not isinstance(song, dict):
            continue
        mid = str(song.get("mid") or song.get("songmid") or "").strip()
        if not mid:
            continue
        singers = song.get("singer") or song.get("singers") or []
        artist_names = []
        if isinstance(singers, list):
            for singer in singers:
                if not isinstance(singer, dict):
                    continue
                name = _clean_text(singer.get("name") or singer.get("title"))
                if name and name not in artist_names:
                    artist_names.append(name)
        album = song.get("album") if isinstance(song.get("album"), dict) else {}
        album_mid = str(album.get("mid") or song.get("albummid") or "").strip()
        album_name = _clean_text(
            album.get("name") or album.get("title") or song.get("albumname")
        )
        cover = (
            f"https://y.gtimg.cn/music/photo_new/T002R300x300M000{album_mid}.jpg"
            if album_mid
            else str(album.get("pic") or "")
        )
        records.append(
            (
                mid,
                song.get("name") or song.get("title") or song.get("songname"),
                " / ".join(artist_names),
                album_name,
                cover,
                song,
            )
        )
    audio_urls = _qq_audio_urls([record[0] for record in records], opts, session)
    results = []
    for mid, title, author, album_name, cover, song in records:
        song_id = song.get("id") or song.get("songid")
        page_url = f"https://y.qq.com/n/ryqq/songDetail/{mid}"
        results.append(
            _make_result(
                "qq",
                "music",
                title,
                author=author,
                url=page_url,
                cover=cover,
                duration=_format_seconds(song.get("interval") or song.get("duration")),
                description=f"专辑：{album_name}" if album_name else "",
                album=album_name,
                song_mid=mid,
                song_id=str(song_id) if song_id else "",
                audio_url=audio_urls.get(mid, ""),
                page_url=page_url,
            )
        )
    return _dedupe(results)[:limit]


def _kugou_audio_url(file_hash: str, opts: DownloadOptions, session) -> str:
    file_hash = str(file_hash or "").strip()
    if not file_hash:
        return ""
    headers = {
        "User-Agent": opts.ua or DEFAULT_UA,
        "Referer": "https://m.kugou.com/",
        "Accept": "application/json, text/plain, */*",
    }
    try:
        response = session.get(
            _KUGOU_PLAY_URL,
            params={"cmd": "playInfo", "hash": file_hash},
            headers=headers,
            timeout=opts.timeout,
        )
        status = int(getattr(response, "status_code", 200) or 200)
        if status >= 400:
            return ""
        payload = response.json()
    except Exception:
        return ""
    if not isinstance(payload, dict):
        return ""
    url = payload.get("url") or ""
    return url.strip() if isinstance(url, str) else ""


def _kugou_audio_urls(records, opts: DownloadOptions, session) -> dict[str, str]:
    hashes = list(
        dict.fromkeys(record[0] for record in records if str(record[0] or "").strip())
    )
    if not hashes:
        return {}
    if len(hashes) == 1:
        return {hashes[0]: _kugou_audio_url(hashes[0], opts, session)}
    urls = {}
    with ThreadPoolExecutor(max_workers=min(4, len(hashes))) as pool:
        futures = {
            file_hash: pool.submit(_kugou_audio_url, file_hash, opts, session)
            for file_hash in hashes
        }
        for file_hash, future in futures.items():
            try:
                urls[file_hash] = future.result()
            except Exception:
                urls[file_hash] = ""
    return urls


def search_kugou(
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
        "platform": "WebFilter",
        "keyword": keyword,
        "page": page,
        "pagesize": min(limit, 50),
    }
    headers = {
        "User-Agent": opts.ua or DEFAULT_UA,
        "Referer": "https://www.kugou.com/",
        "Accept": "application/json, text/plain, */*",
    }
    try:
        response = session.get(
            _KUGOU_SEARCH_URL, params=params, headers=headers, timeout=opts.timeout
        )
        status = int(getattr(response, "status_code", 200) or 200)
        if status >= 400:
            raise SearchError(f"接口请求失败: HTTP {status}")
        payload = response.json()
    except SearchError:
        raise
    except Exception as exc:
        raise SearchError(f"酷狗音乐搜索失败: {exc}") from exc
    if not isinstance(payload, dict):
        raise SearchError("酷狗音乐搜索失败: 返回数据格式异常")
    state = payload.get("status")
    err_code = payload.get("error_code")
    if state not in (None, 1, "1") or err_code not in (None, 0, "0"):
        message = payload.get("error_msg") or payload.get("err_msg") or ""
        code = err_code if err_code not in (None, 0, "0") else state
        raise SearchError(f"酷狗音乐搜索失败: code={code} {message}".strip())
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    items = data.get("lists") or []
    records = []
    for item in items:
        if not isinstance(item, dict):
            continue
        file_hash = str(item.get("FileHash") or item.get("HQFileHash") or "").strip()
        title = item.get("SongName") or item.get("FileName")
        if not file_hash or not title:
            continue
        mix_id = item.get("MixSongID") or item.get("Audioid") or item.get("SongID") or ""
        page_url = (
            f"https://www.kugou.com/mixsong/{mix_id}.html"
            if mix_id
            else f"https://www.kugou.com/song/#hash={file_hash}"
        )
        image = str(item.get("Image") or item.get("AlbumImage") or "").replace(
            "{size}", "400"
        )
        if not image:
            trans = item.get("trans_param")
            if isinstance(trans, dict):
                image = str(trans.get("union_cover") or "").replace("{size}", "400")
        records.append(
            (
                file_hash,
                title,
                _clean_text(item.get("SingerName")),
                _clean_text(item.get("AlbumName")),
                image,
                page_url,
                item,
            )
        )
    audio_urls = _kugou_audio_urls(records, opts, session)
    results = []
    for file_hash, title, author, album_name, image, page_url, item in records:
        results.append(
            _make_result(
                "kugou",
                "music",
                title,
                author=author,
                url=page_url,
                cover=image,
                duration=_format_seconds(item.get("Duration")),
                description=f"专辑：{album_name}" if album_name else "",
                album=album_name,
                file_hash=file_hash,
                mix_song_id=str(item.get("MixSongID") or ""),
                audio_url=audio_urls.get(file_hash, ""),
                page_url=page_url,
            )
        )
    return _dedupe(results)[:limit]


def search_github(
    keyword: str,
    page: int = 1,
    limit: int = 20,
    *,
    kind: str = "all",
    opts: DownloadOptions | None = None,
    session=None,
    token: str | None = None,
) -> list[dict]:
    if (kind or "all").lower() not in ("all", "software"):
        return []
    opts = opts or DownloadOptions()
    own_session = session is None
    if own_session:
        session = opts.session()
    try:
        results = github_mod.search_release_results(
            keyword,
            page=page,
            limit=limit,
            token=github_mod.resolve_token(token),
            session=session,
            timeout=opts.timeout,
        )
    except github_mod.GitHubReleaseError as exc:
        raise SearchError(str(exc)) from exc
    finally:
        if own_session:
            close = getattr(session, "close", None)
            if callable(close):
                close()
    return results


def search_all(
    keyword: str,
    sources="all",
    kind: str = "all",
    page: int = 1,
    limit: int = 20,
    *,
    opts: DownloadOptions | None = None,
    token: str | None = None,
) -> dict:
    keyword = str(keyword or "").strip()
    if not keyword:
        raise SearchError("请输入搜索关键词")
    opts = opts or DownloadOptions()
    selected = _source_list(sources)
    if not selected:
        raise SearchError("不支持的搜索来源")
    kind = (kind or "all").lower()
    if kind not in ("all", "video", "image", "music", "software"):
        raise SearchError("不支持的搜索类型")
    if kind == "software":
        if _all_requested(sources) or "github" in selected:
            selected = ["github"]
        else:
            selected = [source for source in selected if source == "github"]
    elif _all_requested(sources):
        selected = [source for source in selected if source != "github"]
    handlers = {
        "bilibili": search_bilibili,
        "douyin": search_douyin,
        "iqiyi": search_iqiyi,
        "netease": search_netease,
        "qq": search_qq,
        "kugou": search_kugou,
    }
    results = []
    errors = []
    for source in selected:
        try:
            if source == "github":
                found = search_github(
                    keyword,
                    page=page,
                    limit=limit,
                    kind=kind,
                    opts=opts,
                    token=token,
                )
            else:
                found = handlers[source](
                    keyword,
                    page=page,
                    limit=limit,
                    kind=kind,
                    opts=opts.for_site(source),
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
