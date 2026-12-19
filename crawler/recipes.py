"""通用站点配方: 保存扫描得到的爬取方法, 并在后续 URL 上自动复用。

配方目录默认位于程序目录的 ``sites/`` 下, 每个站点一个文件夹, 内含
``recipe.json``。配方只保存接口模板、解析路径和媒体类型, 不保存 Cookie /
Authorization 等登录凭据; 复用时使用调用方自己的会话与请求头。
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import parse_qsl, quote, unquote, urljoin, urlsplit, urlunsplit

import requests

from . import core
from .headers import DEFAULT_UA

__all__ = [
    "RECIPE_VERSION",
    "RECIPE_FILENAME",
    "RecipeError",
    "default_recipes_dir",
    "site_folder",
    "recipe_path",
    "build_url_pattern",
    "url_matches",
    "save_recipe",
    "load_recipe_for_url",
    "has_recipe_for_url",
    "list_recipes",
    "make_endpoint_template",
    "render_template",
    "find_json_title",
    "resolve_recipe",
]

RECIPE_VERSION = 1
RECIPE_FILENAME = "recipe.json"
_FORBIDDEN_KEYS = {
    "cookie",
    "cookies",
    "authorization",
    "proxy-authorization",
    "set-cookie",
}


class RecipeError(RuntimeError):
    """配方读取 / 模板渲染 / 接口解析失败。"""


def default_recipes_dir() -> Path:
    """配方根目录: 可用环境变量 CRAWLER_RECIPES_DIR 覆盖。"""
    env = os.environ.get("CRAWLER_RECIPES_DIR")
    if env:
        return Path(env).expanduser()
    return Path(core.APP_DIR) / "sites"


def _normalize_host(host: str) -> str:
    value = str(host or "").strip().lower()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    return value


def _url_parts(url: str):
    try:
        return urlsplit(str(url).strip())
    except ValueError:
        return None


def _host_key(url: str) -> str:
    parts = _url_parts(url)
    if parts is None:
        return ""
    return _normalize_host(parts.hostname or "")


def site_folder(host: str, recipes_dir: str | Path | None = None) -> Path:
    root = Path(recipes_dir).expanduser() if recipes_dir else default_recipes_dir()
    name = core.safe_name(_normalize_host(host), "site")
    return root / name


def recipe_path(host_or_url: str, recipes_dir: str | Path | None = None) -> Path:
    value = str(host_or_url or "").strip()
    if "://" in value:
        host = _host_key(value)
    else:
        host = _normalize_host(value)
    return site_folder(host, recipes_dir) / RECIPE_FILENAME


def _is_dynamic_segment(segment: str) -> bool:
    seg = str(segment or "")
    if not seg:
        return False
    if seg.isdigit():
        return True
    if re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F-]{20,}", seg):
        return True
    if re.fullmatch(r"[0-9a-fA-F]{8,}", seg) and any(ch.isdigit() for ch in seg):
        return True
    if (
        re.fullmatch(r"[A-Za-z][A-Za-z0-9]*_[A-Za-z0-9._-]+", seg)
        and any(ch.isdigit() for ch in seg)
    ):
        return True
    # 无分隔符的随机混合 ID (如 a1b2c3d4 / abc123): 至少含两个数字才视为动态,
    # 避免把 html5 / mp4 / video1 这类静态段误判成变量。
    if (
        re.fullmatch(r"[A-Za-z0-9]+", seg)
        and any(ch.isdigit() for ch in seg)
        and any(ch.isalpha() for ch in seg)
        and sum(ch.isdigit() for ch in seg) >= 2
    ):
        return True
    return False


def build_url_pattern(url: str) -> str:
    """生成匹配同站点同路径形态 URL 的正则 (动态路径段用命名组捕获)。"""
    parts = _url_parts(url)
    if parts is None or not parts.hostname:
        raise RecipeError(f"无效 URL: {url!r}")
    host = _normalize_host(parts.hostname)
    try:
        port = parts.port
    except ValueError as exc:
        raise RecipeError(f"无效端口: {url!r}") from exc
    # 显式写出的端口即使 80/443 也必须保留在 pattern 中, 否则会跨端口误匹配
    netloc = host if port is None else f"{host}:{port}"
    raw_segments = (parts.path or "/").split("/")
    regex_parts: list[str] = []
    for index, seg in enumerate(raw_segments):
        if index == 0:
            regex_parts.append("")
        elif _is_dynamic_segment(seg):
            regex_parts.append(f"(?P<seg_{index}>[^/?#]+)")
        else:
            regex_parts.append(re.escape(seg))
    path_regex = "/".join(regex_parts) or "/"
    return rf"^https?://{re.escape(netloc)}{path_regex}(?:[?#].*)?$"


def url_matches(recipe: Mapping[str, Any], url: str) -> bool:
    if not isinstance(recipe, Mapping):
        return False
    parts = _url_parts(url)
    if parts is None or not parts.hostname:
        return False
    host = _normalize_host(parts.hostname)
    recipe_host = _normalize_host(str(recipe.get("host") or ""))
    if recipe_host and host != recipe_host:
        return False
    # 旧配方可能把显式 80/443 端口从 pattern 中丢掉, 这里按 sample_url 再校验一次
    sample_raw = recipe.get("sample_url") or recipe.get("sample_final_url")
    if isinstance(sample_raw, str) and sample_raw:
        sample = _url_parts(sample_raw)
        if sample is not None and sample.hostname:
            try:
                expected_port = sample.port
                actual_port = parts.port
            except ValueError:
                return False
            if expected_port != actual_port:
                return False
    pattern = str(recipe.get("url_pattern") or "")
    if not pattern:
        return False
    try:
        return re.fullmatch(pattern, str(url), re.IGNORECASE) is not None
    except re.error:
        return False


def _sanitize(value: Any) -> Any:
    if isinstance(value, Mapping):
        cleaned = {}
        for key, item in value.items():
            if str(key).strip().lower() in _FORBIDDEN_KEYS:
                continue
            cleaned[key] = _sanitize(item)
        return cleaned
    if isinstance(value, list):
        return [_sanitize(item) for item in value]
    return value


def save_recipe(recipe: Mapping[str, Any], recipes_dir: str | Path | None = None) -> Path:
    """保存站点配方到 ``<recipes_dir>/<host>/recipe.json``。"""
    data = _sanitize(dict(recipe))
    host = _normalize_host(str(data.get("host") or ""))
    if not host:
        raise RecipeError("配方缺少 host")
    if not data.get("url_pattern"):
        raise RecipeError("配方缺少 url_pattern")
    data.setdefault("version", RECIPE_VERSION)
    data.setdefault("created_at", datetime.now(timezone.utc).isoformat())
    path = recipe_path(host, recipes_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


def _read_recipe(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def load_recipe_for_url(
    url: str, recipes_dir: str | Path | None = None
) -> dict | None:
    host = _host_key(url)
    if not host:
        return None
    recipe = _read_recipe(recipe_path(host, recipes_dir))
    if recipe and url_matches(recipe, url):
        return recipe
    return None


def has_recipe_for_url(url: str, recipes_dir: str | Path | None = None) -> bool:
    return load_recipe_for_url(url, recipes_dir=recipes_dir) is not None


def list_recipes(recipes_dir: str | Path | None = None) -> list[dict]:
    root = Path(recipes_dir).expanduser() if recipes_dir else default_recipes_dir()
    if not root.is_dir():
        return []
    result: list[dict] = []
    for path in sorted(root.glob(f"*/{RECIPE_FILENAME}")):
        recipe = _read_recipe(path)
        if recipe:
            result.append(recipe)
    return result


_TEMPLATE_RE = re.compile(r"\{(query|seg):([^}]+)\}")


def _quote_with_placeholders(text: str) -> str:
    """对模板中的字面量做 URL 编码, 但保留 ``{query:...}``/``{seg:...}`` 占位符。"""
    parts: list[str] = []
    pos = 0
    for match in _TEMPLATE_RE.finditer(text):
        parts.append(quote(text[pos:match.start()], safe=""))
        parts.append(match.group(0))
        pos = match.end()
    parts.append(quote(text[pos:], safe=""))
    return "".join(parts)


def _collect_tokens(sample_urls: list[str]) -> tuple[list[tuple[str, str]], dict[str, str], list[str]]:
    """收集样例 URL 的查询参数与路径段, 生成模板占位符映射。"""
    tokens: list[tuple[str, str]] = []
    query_map: dict[str, str] = {}
    segment_map: dict[int, str] = {}
    for raw in sample_urls:
        parts = _url_parts(raw)
        if parts is None:
            continue
        for key, value in parse_qsl(parts.query, keep_blank_values=True):
            if key not in query_map and value:
                query_map[key] = value
                tokens.append((f"{{query:{key}}}", value))
        segments = [unquote(seg) for seg in (parts.path or "/").split("/")]
        for index, seg in enumerate(segments):
            if index > 0 and seg and index not in segment_map:
                segment_map[index] = seg
                tokens.append((f"{{seg:{index}}}", seg))
    # 长值优先, 避免短值抢先替换子串
    tokens.sort(key=lambda item: len(item[1]), reverse=True)
    return tokens, query_map, list(segment_map.values())


def make_endpoint_template(endpoint_url: str, sample_urls: list[str] | str) -> str:
    """把接口 URL 中来自样例 URL 的参数/路径值替换为 ``{query:key}`` 等占位符。"""
    if isinstance(sample_urls, str):
        sample_urls = [sample_urls]
    if not endpoint_url:
        return ""
    parts = _url_parts(endpoint_url)
    if parts is None:
        return endpoint_url
    tokens, _, _ = _collect_tokens(list(sample_urls))
    if not tokens:
        return endpoint_url
    path = parts.path or "/"
    query = parts.query or ""
    # 路径: 整段精确匹配优先, 再做子串替换
    segments = [unquote(seg) for seg in path.split("/")]
    query_values = {
        key: value
        for key, value in parse_qsl(query, keep_blank_values=True)
    }
    new_segments: list[str] = []
    seen_path_placeholders: dict[str, str] = {}
    for index, seg in enumerate(segments):
        replaced_seg = seg
        if seg:
            for placeholder, value in tokens:
                if seg == value:
                    replaced_seg = placeholder
                    break
            else:
                for placeholder, value in tokens:
                    if len(value) >= 2 and value in replaced_seg:
                        replaced_seg = replaced_seg.replace(value, placeholder)
        new_segments.append(_quote_with_placeholders(replaced_seg))
        if replaced_seg != seg:
            seen_path_placeholders[str(index)] = replaced_seg
    new_path = "/".join(new_segments)
    # 查询串: 保持原有参数名与顺序, 仅替换值或值中的子串
    new_query = query
    if query:
        pairs = parse_qsl(query, keep_blank_values=True)
        encoded_parts: list[str] = []
        for key, value in pairs:
            new_value = value
            if value:
                for placeholder, token_value in tokens:
                    if value == token_value:
                        new_value = placeholder
                        break
                else:
                    for placeholder, token_value in tokens:
                        if len(token_value) >= 2 and token_value in new_value:
                            new_value = new_value.replace(token_value, placeholder)
            encoded_parts.append(
                f"{quote(key, safe='')}={_quote_with_placeholders(new_value)}"
            )
        new_query = "&".join(encoded_parts)
    return urlunsplit((parts.scheme, parts.netloc, new_path, new_query, parts.fragment))


def render_template(template: str, page_url: str) -> str:
    """用新页面 URL 的参数/路径段填充配方模板。"""
    parts = _url_parts(page_url)
    if parts is None:
        raise RecipeError(f"无效 URL: {page_url!r}")
    query_map: dict[str, str] = {}
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        query_map.setdefault(key, value)
    segments = [unquote(seg) for seg in (parts.path or "/").split("/")]

    def replace(match: re.Match) -> str:
        kind, name = match.group(1), match.group(2)
        if kind == "query":
            if name not in query_map or query_map[name] == "":
                raise RecipeError(f"URL 缺少参数: {name}")
            value = query_map[name]
        else:
            try:
                index = int(name)
                value = segments[index]
            except (ValueError, IndexError) as exc:
                raise RecipeError(f"URL 缺少路径段: {name}") from exc
            if not value:
                raise RecipeError(f"URL 路径段为空: {name}")
        return quote(str(value), safe="")

    rendered = str(template).replace("{page_url}", str(page_url))
    rendered = _TEMPLATE_RE.sub(replace, rendered)
    if re.search(r"\{(?:query|seg|page_url)[^}]*\}", rendered):
        raise RecipeError(f"配方模板存在未解析占位符: {rendered}")
    return rendered


def _json_path_get(data: Any, path: list) -> Any:
    current = data
    for key in path or []:
        if isinstance(current, dict):
            if key not in current:
                raise RecipeError(f"接口响应缺少字段: {key}")
            current = current[key]
        elif isinstance(current, list):
            try:
                index = int(key)
            except (TypeError, ValueError) as exc:
                raise RecipeError(f"接口响应列表索引无效: {key}") from exc
            try:
                current = current[index]
            except IndexError as exc:
                raise RecipeError(f"接口响应列表越界: {key}") from exc
        else:
            raise RecipeError(f"接口响应路径无法继续: {key}")
    return current


def find_json_title(
    data: Any, path: list | None = None, depth: int = 0
) -> tuple[str, list] | None:
    path = list(path or [])
    if depth > 5:
        return None
    if isinstance(data, dict):
        for key in ("title", "name", "vn", "caption", "subject", "videoName"):
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()[:200], path + [key]
        for key, value in data.items():
            found = find_json_title(value, path + [key], depth + 1)
            if found:
                return found
    elif isinstance(data, list):
        for index, value in enumerate(data):
            found = find_json_title(value, path + [index], depth + 1)
            if found:
                return found
    return None


def resolve_recipe(
    url: str,
    session: requests.Session | None = None,
    *,
    recipe: Mapping[str, Any] | None = None,
    recipes_dir: str | Path | None = None,
    timeout: float = 30.0,
    user_agent: str | None = None,
    headers: Mapping[str, str] | None = None,
) -> dict:
    """按站点配方解析出可下载的媒体地址 / 内联 m3u8。"""
    if recipe is None:
        recipe = load_recipe_for_url(url, recipes_dir=recipes_dir)
    if not recipe:
        raise RecipeError("未找到匹配的站点配方")
    source = str(recipe.get("source") or "api")
    kind = str(recipe.get("media_kind") or "video")
    title = str(recipe.get("title") or "").strip()
    if source == "direct":
        return {
            "provider": "recipe",
            "kind": kind,
            "title": title,
            "media_url": url,
            "m3u8": None,
            "m3u8_url": None,
            "page_url": url,
        }
    api_template = str(recipe.get("api_url_template") or "")
    if not api_template:
        raise RecipeError("配方缺少接口模板")
    api_url = render_template(api_template, url)
    extract = recipe.get("extract") or {}
    extract_type = str(extract.get("type") or "json_url")
    extract_path = list(extract.get("path") or [])
    title_path = list(recipe.get("title_path") or [])

    own_session = session is None
    if session is None:
        session = core.make_session(ua=user_agent or DEFAULT_UA)
    request_headers = dict(headers or {})
    if user_agent and "User-Agent" not in {k.title() for k in request_headers}:
        request_headers.setdefault("User-Agent", user_agent)
    request_headers.setdefault("Accept", "application/json, text/plain, */*")
    request_headers.setdefault("Referer", url)
    resp = None
    try:
        resp = session.get(
            api_url,
            headers=request_headers,
            timeout=timeout,
            allow_redirects=True,
        )
        status = int(getattr(resp, "status_code", 0) or 0)
        if status >= 400:
            raise RecipeError(f"接口返回 HTTP {status}: {api_url}")
        if extract_type == "direct":
            media_url = getattr(resp, "url", None) or api_url
            return {
                "provider": "recipe",
                "kind": kind,
                "title": title,
                "media_url": media_url,
                "m3u8": None,
                "m3u8_url": None,
                "page_url": url,
                "api_url": api_url,
            }
        try:
            data = resp.json()
        except Exception:  # noqa: BLE001
            try:
                data = json.loads(getattr(resp, "text", "") or "")
            except ValueError as exc:
                raise RecipeError("接口响应不是有效 JSON") from exc
        value = _json_path_get(data, extract_path)
        if title_path:
            try:
                found_title = _json_path_get(data, title_path)
                if isinstance(found_title, str) and found_title.strip():
                    title = found_title.strip()
            except RecipeError:
                pass
        elif not title:
            found = find_json_title(data)
            if found:
                title = found[0]
        if extract_type == "json_m3u8":
            text_value = str(value or "")
            if text_value.lstrip().startswith("#EXTM3U"):
                return {
                    "provider": "recipe",
                    "kind": kind,
                    "title": title,
                    "media_url": None,
                    "m3u8": text_value,
                    "m3u8_url": None,
                    "page_url": url,
                    "api_url": api_url,
                }
            resolved_url = urljoin(api_url, text_value)
            return {
                "provider": "recipe",
                "kind": kind,
                "title": title,
                "media_url": resolved_url,
                "m3u8": None,
                "m3u8_url": resolved_url,
                "page_url": url,
                "api_url": api_url,
            }
        if not isinstance(value, str) or not value.strip():
            raise RecipeError("接口响应中的媒体地址为空")
        media_url = urljoin(api_url, value.strip())
        return {
            "provider": "recipe",
            "kind": kind,
            "title": title,
            "media_url": media_url,
            "m3u8": None,
            "m3u8_url": media_url,
            "page_url": url,
            "api_url": api_url,
        }
    finally:
        if resp is not None:
            try:
                resp.close()
            except Exception:  # noqa: BLE001
                pass
        if own_session:
            try:
                session.close()
            except Exception:  # noqa: BLE001
                pass
