"""爱奇艺 / qy.net 分享页解析。

爱奇艺分享页已改为 SPA, 新版页面不再输出旧版 yt-dlp 提取器依赖的
``data-player-tvid`` / ``data-player-videoid`` 属性。这里直接调用爱奇艺
播放器接口获取 tvid 对应的 HLS 播放列表 (与 yt-dlp 上游 PR #13955 思路一致),
返回给 media.py 用 ffmpeg 下载。
"""
from __future__ import annotations

import json
import re
import time
from urllib.parse import urlsplit

import requests

from .headers import DEFAULT_UA

__all__ = [
    "IqiyiError",
    "is_iqiyi_url",
    "decode_path_tvid",
    "extract_tvid",
    "decode_ev",
    "select_variant",
    "resolve_iqiyi",
]

_VIDEO_INFO_URL = "https://pcw-api.iqiyi.com/video/video/playervideoinfo"
_ACCELERATOR_URL = "https://mesh.if.iqiyi.com/player/lw/lwplay/accelerator.js"

_IQIYI_HOSTS = ("iqiyi.com", "qy.net")
_CDN_PREFIXES = ("pcw-api.", "mesh.", "pcw-data.", "cache.", "static.")
_ASSET_SUFFIXES = (
    ".m3u8", ".m3u", ".mp4", ".ts", ".flv", ".mkv", ".webm", ".mp3", ".m4a",
    ".aac", ".wav", ".flac", ".ogg", ".mpd", ".xml", ".js", ".css", ".jpg",
    ".jpeg", ".png", ".webp", ".gif",
)

_TVID_PATTERNS = (
    re.compile(r"[?&](?:tvid|tvId|tv_id)=(\d+)", re.IGNORECASE),
    re.compile(
        r"data-(?:player|shareplattrigger)-tvid\s*=\s*['\"]?(\d+)",
        re.IGNORECASE,
    ),
    re.compile(
        r"['\"](?:tvid|tvId|tv_id|tvID)['\"]\s*:\s*['\"]?(\d+)",
        re.IGNORECASE,
    ),
)

# 规范页 /v_<slug>.html (以及 /w_ /p_) 的 tvid 编码, 来自页面 qysdk:
# encodeQipuId: (tvid ^ 0x75706971676c).toString(36)
# decodeTvId: parseInt(slug, 36) ^ 0x75706971676c; 小于 900000 时再还原为
# (id + 900000) * 100。
_SLUG_XOR_KEY = 0x75706971676C
_SLUG_PATTERN = re.compile(
    r"(?:^|/)(?:adv/)?[vwp]_([0-9a-z]+)\.html(?:[?#]|$)", re.IGNORECASE
)


class IqiyiError(RuntimeError):
    """爱奇艺解析失败。"""


def is_iqiyi_url(url: str | None) -> bool:
    """是否是爱奇艺/qy.net 的页面 URL (排除 CDN 媒体与接口地址)。"""
    if not url:
        return False
    try:
        parts = urlsplit(str(url).strip())
    except ValueError:
        return False
    scheme = (parts.scheme or "").lower()
    host = (parts.hostname or "").lower()
    if scheme not in ("http", "https") or not host:
        return False
    if not any(host == suffix or host.endswith("." + suffix) for suffix in _IQIYI_HOSTS):
        return False
    if host.startswith(_CDN_PREFIXES):
        return False
    path = (parts.path or "").lower()
    if path.endswith(_ASSET_SUFFIXES):
        return False
    return True


def decode_path_tvid(slug: str | None) -> str | None:
    """把规范页路径里的 ``/v_<slug>.html`` slug 解码为 tvid。"""
    if not slug:
        return None
    value = str(slug).strip().lower()
    if not value or not value.isascii() or not value.isalnum():
        return None
    try:
        decoded = int(value, 36) ^ _SLUG_XOR_KEY
    except ValueError:
        return None
    if decoded < 900000:
        decoded = (decoded + 900000) * 100
    return str(decoded) if decoded > 0 else None


def extract_tvid(text: str | None) -> str | None:
    """从 URL / HTML / JSON 文本中提取爱奇艺 tvid (纯数字)。

    支持 ``?tvid=123``、旧版 data 属性 / JSON 字段, 以及新版规范页
    ``/v_<slug>.html`` (``/w_``、``/p_`` 同样按 decodeTvId 解码)。
    """
    if not text:
        return None
    value = str(text)
    for pattern in _TVID_PATTERNS:
        match = pattern.search(value)
        if match:
            return match.group(1)
    match = _SLUG_PATTERN.search(value)
    if match:
        return decode_path_tvid(match.group(1))
    return None


def decode_ev(ev: object) -> dict:
    """解码播放接口返回的 ``ev`` 字段 (逐字符 XOR 90 后为 JSON)。"""
    if isinstance(ev, dict):
        return ev
    if not isinstance(ev, str) or not ev.strip():
        raise IqiyiError("播放接口未返回 ev 数据")
    try:
        plain = "".join(chr(ord(char) ^ 90) for char in ev)
        data = json.loads(plain)
    except (TypeError, ValueError) as exc:
        raise IqiyiError(f"播放数据解码失败: {exc}") from exc
    if not isinstance(data, dict):
        raise IqiyiError("播放数据格式异常")
    return data


def _to_int(value: object) -> int:
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return 0


def _is_selected(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("true", "1", "yes")


def select_variant(videos: object) -> dict | None:
    """从 ``data.program.video`` 选择带可用播放列表的最佳码流。"""
    if not isinstance(videos, list):
        return None
    best: dict | None = None
    best_score: tuple[int, int, int, int, int] | None = None
    for item in videos:
        if not isinstance(item, dict):
            continue
        raw_inline = str(item.get("m3u8") or "").strip()
        m3u8_url = str(item.get("m3u8Url") or "").strip()
        inline: str | None = None
        if raw_inline:
            if raw_inline.startswith(("http://", "https://")) and "\n" not in raw_inline:
                if not m3u8_url:
                    m3u8_url = raw_inline
            else:
                inline = raw_inline
        if not inline and not m3u8_url:
            continue
        score = (
            1 if _is_selected(item.get("_selected")) else 0,
            _to_int(item.get("br")),
            _to_int(item.get("bid")),
            _to_int(item.get("tvs")),
            _to_int(item.get("vsize")),
        )
        if best_score is None or score > best_score:
            best_score = score
            best = {
                "m3u8": inline,
                "m3u8_url": m3u8_url,
                "vid": str(item.get("vid") or ""),
                "br": score[1],
                "bid": score[2],
                "raw": item,
            }
    return best


def _http_get(
    session: requests.Session,
    url: str,
    *,
    params: dict[str, object] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
):
    try:
        return session.get(
            url,
            params=params,
            headers=headers,
            timeout=timeout,
            allow_redirects=True,
        )
    except requests.RequestException as exc:
        raise IqiyiError(f"请求失败: {exc}") from exc


def _response_status(resp) -> int:
    status = getattr(resp, "status_code", 200)
    try:
        return int(status)
    except (TypeError, ValueError):
        return 0


def _fetch_video_info(
    session: requests.Session, tvid: str, ua: str, timeout: float
) -> tuple[str | None, str | None]:
    """查询视频标题与规范页地址 (失败不阻塞播放解析)。"""
    try:
        resp = session.get(
            _VIDEO_INFO_URL,
            params={"tvid": tvid},
            headers={"User-Agent": ua},
            timeout=timeout,
            allow_redirects=True,
        )
        if _response_status(resp) >= 400:
            return None, None
        payload = resp.json()
        if not isinstance(payload, dict):
            return None, None
        code = payload.get("code")
        if code is not None and str(code).strip() not in ("0", "A00000"):
            return None, None
        data = payload.get("data")
        if not isinstance(data, dict):
            return None, None
        title = data.get("vn") or data.get("name") or data.get("title")
        vu = data.get("vu")
        title_text = str(title).strip() if title else None
        vu_text = str(vu).strip() if vu else None
        if vu_text and vu_text.startswith("http://www.iqiyi.com/"):
            vu_text = "https://" + vu_text[len("http://"):]
        return title_text, vu_text
    except Exception:  # noqa: BLE001 - 仅用于补充标题/规范地址
        return None, None


def resolve_iqiyi(
    url: str,
    session: requests.Session | None = None,
    *,
    timeout: float = 30.0,
    user_agent: str | None = None,
) -> dict:
    """解析爱奇艺/qy.net 页面, 返回标题与 HLS 播放列表。

    返回 dict: ``provider`` / ``tvid`` / ``title`` / ``vid`` / ``m3u8``
    (内联播放列表文本) / ``m3u8_url`` / ``page_url`` / ``canonical_url``。
    调用方传入的 session 不会被关闭; 接口请求会临时清空 Cookie (带 Cookie
    时接口可能不返回内联 m3u8)。
    """
    own_session = session is None
    if session is None:
        session = requests.Session()
    try:
        ua = (
            (user_agent or "").strip()
            or str(getattr(session, "headers", {}).get("User-Agent") or "").strip()
            or DEFAULT_UA
        )
        page_url = str(url).strip()
        tvid = extract_tvid(page_url)
        if not tvid:
            resp = _http_get(session, page_url, timeout=timeout)
            if _response_status(resp) >= 400:
                raise IqiyiError(f"页面请求失败 (HTTP {_response_status(resp)})")
            tvid = extract_tvid(str(getattr(resp, "url", "") or "")) or extract_tvid(
                getattr(resp, "text", "")
            )
            if not tvid:
                raise IqiyiError("未能从页面中提取 tvid")

        info_title, canonical_url = _fetch_video_info(session, tvid, ua, timeout)
        referer = canonical_url or str(getattr(session, "headers", {}).get("Referer") or page_url)
        params = {
            "tvid": tvid,
            "ad_cid": "",
            "disableDRM": "false",
            "cpt": 0,
            "apiVer": 3,
            "format": "json",
            "timestamp": int(time.time() * 1000),
        }
        api_headers = {
            "User-Agent": ua,
            "Accept": "application/json, text/plain, */*",
            "Referer": referer,
            # 带 Cookie 时接口可能只返回加密/受限结果, 这里显式清空
            "Cookie": "",
        }
        jar = getattr(session, "cookies", None)
        saved_cookies = None
        cleared = False
        # 只有在成功备份后才清空, 否则宁可带着 Cookie 请求也不能永久清掉调用方的 Cookie
        if (
            jar is not None
            and hasattr(jar, "clear")
            and hasattr(jar, "copy")
            and hasattr(jar, "update")
        ):
            try:
                saved_cookies = jar.copy()
                if saved_cookies is None:
                    raise ValueError("cookie jar copy returned None")
                jar.clear()
                cleared = True
            except Exception:  # noqa: BLE001
                saved_cookies = None
                cleared = False
        try:
            resp = _http_get(
                session,
                _ACCELERATOR_URL,
                params=params,
                headers=api_headers,
                timeout=timeout,
            )
        finally:
            if cleared and jar is not None and hasattr(jar, "update"):
                try:
                    jar.update(saved_cookies)
                except Exception:  # noqa: BLE001
                    pass
        if _response_status(resp) >= 400:
            raise IqiyiError(f"播放接口请求失败 (HTTP {_response_status(resp)})")
        try:
            payload = resp.json()
        except ValueError as exc:
            raise IqiyiError(f"播放接口返回非 JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise IqiyiError("播放接口返回格式异常")
        ev = payload.get("ev")
        if not ev:
            code = payload.get("code")
            hint = f" (code={code})" if code else ""
            raise IqiyiError(f"播放接口未返回视频数据{hint}, 可能需要登录 Cookie、VIP 或存在地区/版权限制")
        decoded = decode_ev(ev)
        data = decoded.get("data")
        program = data.get("program") if isinstance(data, dict) else None
        videos = program.get("video") if isinstance(program, dict) else None
        variant = select_variant(videos)
        if variant is None:
            raise IqiyiError("未找到可用的播放列表 (可能需要登录 Cookie、VIP 或存在地区/版权限制)")
        video_info = payload.get("videoInfo")
        api_title = None
        if isinstance(video_info, dict):
            api_title = video_info.get("title") or video_info.get("name")
        title = str(api_title or info_title or f"iqiyi_{tvid}").strip() or f"iqiyi_{tvid}"
        return {
            "provider": "iqiyi",
            "tvid": tvid,
            "title": title,
            "vid": variant["vid"],
            "m3u8": variant["m3u8"],
            "m3u8_url": variant["m3u8_url"],
            "page_url": page_url,
            "canonical_url": canonical_url,
        }
    finally:
        if own_session:
            session.close()
