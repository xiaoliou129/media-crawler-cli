from __future__ import annotations

import platform as platform_mod
import re
import sys
from dataclasses import replace
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from .core import (
    DownloadOptions,
    DownloadResult,
    download,
    human_size,
    log,
    name_from_url,
    safe_name,
)

__all__ = [
    "GitHubReleaseError",
    "parse_release_url",
    "parse_target",
    "resolve_token",
    "fetch_release",
    "fetch_releases",
    "search_repositories",
    "search_release_results",
    "asset_platform",
    "asset_arch",
    "select_release_assets",
    "download_release_assets",
    "current_platform",
    "current_arch",
]


class GitHubReleaseError(RuntimeError):
    pass


_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_REPO_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")

_METADATA_EXT = (
    ".sha256",
    ".sha1",
    ".sha512",
    ".md5",
    ".sig",
    ".asc",
    ".minisig",
    ".txt",
    ".json",
    ".yml",
    ".yaml",
    ".blockmap",
    ".sbom",
    ".spdx",
    ".pem",
    ".crt",
    ".csr",
    ".zsync",
    ".torrent",
)

_INSTALLER_EXT = (
    ".exe",
    ".msi",
    ".msix",
    ".msixbundle",
    ".appx",
    ".appxbundle",
    ".dmg",
    ".pkg",
    ".mpkg",
    ".deb",
    ".rpm",
    ".appimage",
    ".snap",
    ".flatpak",
    ".run",
    ".apk",
    ".aab",
    ".ipa",
)

_ARCHIVE_EXT = (
    ".zip",
    ".7z",
    ".rar",
    ".tar.gz",
    ".tgz",
    ".tar.xz",
    ".tar.zst",
    ".tar.bz2",
)

_METADATA_NAME_RE = re.compile(
    r"^(?:checksums?|sha\d*sums?|sha\d*256sums?|md5sums?|source[_-]?code)(?:[._-]|$)",
    re.I,
)


def current_platform() -> str:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("linux"):
        return "linux"
    if sys.platform.startswith("android"):
        return "android"
    if sys.platform == "ios":
        return "ios"
    return "any"


def current_arch() -> str:
    machine = (platform_mod.machine() or "").lower()
    if machine in ("amd64", "x86_64", "x64", "win64"):
        return "x64"
    if machine in ("arm64", "aarch64", "armv8", "armv8l", "arm64e"):
        return "arm64"
    if machine in ("x86", "i386", "i486", "i586", "i686"):
        return "x86"
    return "any"


def _canonical(
    owner: str,
    repo: str,
    kind: str,
    tag: str | None = None,
    asset: str | None = None,
) -> str:
    base = f"https://github.com/{owner}/{repo}"
    if kind == "repo":
        return base
    if kind == "releases":
        return base + "/releases"
    if kind == "release":
        if tag:
            return base + "/releases/tag/" + quote(tag, safe="")
        return base + "/releases/latest"
    if kind == "asset":
        return (
            base
            + "/releases/download/"
            + quote(tag or "", safe="")
            + "/"
            + quote(asset or "", safe="")
        )
    return base


def _valid_repo(owner: str, repo: str) -> bool:
    return bool(_OWNER_RE.fullmatch(owner) and _REPO_RE.fullmatch(repo))


def parse_release_url(url: str) -> dict | None:
    text = str(url or "").strip()
    if not text:
        return None
    try:
        parsed = urlparse(text)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower()
    if host not in ("github.com", "www.github.com"):
        return None
    segments = [unquote(part) for part in parsed.path.split("/") if part]
    if len(segments) < 2:
        return None
    owner, repo = segments[0], segments[1]
    if repo.lower().endswith(".git"):
        repo = repo[:-4]
    if not _valid_repo(owner, repo):
        return None
    rest = segments[2:]
    if not rest:
        return {
            "owner": owner,
            "repo": repo,
            "kind": "repo",
            "tag": None,
            "asset": None,
            "url": _canonical(owner, repo, "repo"),
        }
    if rest[0].lower() != "releases":
        return None
    if len(rest) == 1:
        return {
            "owner": owner,
            "repo": repo,
            "kind": "releases",
            "tag": None,
            "asset": None,
            "url": _canonical(owner, repo, "releases"),
        }
    action = rest[1].lower()
    if action == "latest" and len(rest) == 2:
        return {
            "owner": owner,
            "repo": repo,
            "kind": "release",
            "tag": None,
            "asset": None,
            "url": _canonical(owner, repo, "release"),
        }
    if action == "tag" and len(rest) >= 3:
        tag = "/".join(rest[2:])
        return {
            "owner": owner,
            "repo": repo,
            "kind": "release",
            "tag": tag,
            "asset": None,
            "url": _canonical(owner, repo, "release", tag=tag),
        }
    if action == "download" and len(rest) >= 4:
        tag = rest[2]
        asset = "/".join(rest[3:])
        return {
            "owner": owner,
            "repo": repo,
            "kind": "asset",
            "tag": tag,
            "asset": asset,
            "url": f"https://github.com/{owner}/{repo}/releases/download/{quote(tag, safe='')}/{quote(asset, safe='')}",
        }
    return None


def parse_target(value: str) -> dict | None:
    text = str(value or "").strip()
    if not text:
        return None
    if re.match(r"^https?://", text, re.I):
        return parse_release_url(text)
    if re.match(r"^(?:www\.)?github\.com/", text, re.I):
        return parse_release_url("https://" + text)
    cleaned = text.strip().rstrip("/")
    if cleaned.lower().endswith(".git"):
        cleaned = cleaned[:-4]
    parts = cleaned.split("/")
    if len(parts) != 2:
        return None
    owner, repo = parts
    if not _valid_repo(owner, repo):
        return None
    return {
        "owner": owner,
        "repo": repo,
        "kind": "repo",
        "tag": None,
        "asset": None,
        "url": _canonical(owner, repo, "repo"),
    }


def resolve_token(explicit: str | None = None) -> str | None:
    if explicit:
        return str(explicit).strip() or None
    import os

    for key in ("GITHUB_TOKEN", "GH_TOKEN"):
        value = (os.environ.get(key) or "").strip()
        if value:
            return value
    return None


def _api_headers(token: str | None = None) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _json_data(resp) -> object:
    try:
        return resp.json()
    except Exception:
        return None


def _api_error_message(data: object) -> str:
    if isinstance(data, dict):
        return str(data.get("message") or "")
    return ""


def fetch_release(
    owner: str,
    repo: str,
    *,
    tag: str | None = None,
    include_prerelease: bool = False,
    token: str | None = None,
    session=None,
    timeout: float = 30.0,
) -> dict:
    if session is None:
        from .core import make_session

        session = make_session()
    headers = _api_headers(token)
    base = f"https://api.github.com/repos/{owner}/{repo}/releases"
    if tag:
        url = f"{base}/tags/{quote(str(tag), safe='')}"
    elif include_prerelease:
        url = f"{base}?per_page=30"
    else:
        url = f"{base}/latest"
    try:
        resp = session.get(url, headers=headers, timeout=timeout)
    except Exception as exc:
        raise GitHubReleaseError(f"请求 GitHub API 失败: {exc}") from exc
    status = int(getattr(resp, "status_code", 0) or 0)
    data = _json_data(resp)
    if status == 404:
        hint = "若仓库仅发布预发布版可加 --pre" if not tag else "请检查 tag 是否正确"
        raise GitHubReleaseError(
            f"仓库或 Release 不存在: {owner}/{repo} ({hint})"
        )
    if status in (403, 429):
        message = _api_error_message(data)
        if "rate limit" in message.lower() or status == 429:
            raise GitHubReleaseError(
                "GitHub API 速率限制，请传 --token 或设置 GITHUB_TOKEN / GH_TOKEN"
            )
        raise GitHubReleaseError(
            f"GitHub API 拒绝访问: HTTP {status} {message}".strip()
        )
    if status >= 400:
        message = _api_error_message(data)
        raise GitHubReleaseError(
            f"GitHub API 请求失败: HTTP {status} {message}".strip()
        )
    if include_prerelease and not tag:
        if not isinstance(data, list):
            raise GitHubReleaseError("GitHub API 返回数据格式异常")
        release = next(
            (
                item
                for item in data
                if isinstance(item, dict) and not item.get("draft")
            ),
            None,
        )
        if release is None:
            raise GitHubReleaseError(f"仓库没有可用的 Release: {owner}/{repo}")
    else:
        if not isinstance(data, dict):
            raise GitHubReleaseError("GitHub API 返回数据格式异常")
        if data.get("draft"):
            raise GitHubReleaseError("目标是草稿 Release，尚未发布")
        release = data
    return _normalize_release(owner, repo, release, tag or "")


def _normalize_asset(item: dict) -> dict | None:
    if not isinstance(item, dict):
        return None
    name = str(item.get("name") or "").strip()
    url = str(item.get("browser_download_url") or "").strip()
    if not name and url:
        name = name_from_url(url, "")
    if not name or not url:
        return None
    try:
        size = int(item.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    return {
        "name": name,
        "size": size,
        "browser_download_url": url,
        "url": str(item.get("url") or ""),
        "content_type": str(item.get("content_type") or ""),
        "id": item.get("id"),
    }


def _normalize_release(
    owner: str,
    repo: str,
    release: dict,
    fallback_tag: str = "",
) -> dict:
    assets = []
    for item in release.get("assets") or []:
        asset = _normalize_asset(item)
        if asset is not None:
            assets.append(asset)
    tag_name = str(release.get("tag_name") or fallback_tag or "")
    return {
        "owner": owner,
        "repo": repo,
        "tag_name": tag_name,
        "name": str(release.get("name") or tag_name),
        "html_url": str(release.get("html_url") or ""),
        "published_at": str(release.get("published_at") or ""),
        "prerelease": bool(release.get("prerelease")),
        "draft": bool(release.get("draft")),
        "body": str(release.get("body") or ""),
        "assets": assets,
    }


def _request_json(
    session,
    url: str,
    *,
    token: str | None,
    timeout: float,
    params: dict | None = None,
    not_found: str = "GitHub 资源不存在",
) -> object:
    headers = _api_headers(token)
    kwargs = {"headers": headers, "timeout": timeout}
    if params:
        kwargs["params"] = params
    try:
        resp = session.get(url, **kwargs)
    except Exception as exc:
        raise GitHubReleaseError(f"请求 GitHub API 失败: {exc}") from exc
    status = int(getattr(resp, "status_code", 0) or 0)
    data = _json_data(resp)
    if status == 404:
        raise GitHubReleaseError(not_found)
    if status in (403, 429):
        message = _api_error_message(data)
        if "rate limit" in message.lower() or status == 429:
            raise GitHubReleaseError(
                "GitHub API 速率限制，请传 --token 或设置 GITHUB_TOKEN / GH_TOKEN"
            )
        raise GitHubReleaseError(
            f"GitHub API 拒绝访问: HTTP {status} {message}".strip()
        )
    if status >= 400:
        message = _api_error_message(data)
        raise GitHubReleaseError(
            f"GitHub API 请求失败: HTTP {status} {message}".strip()
        )
    return data


def fetch_releases(
    owner: str,
    repo: str,
    *,
    page: int = 1,
    limit: int = 20,
    token: str | None = None,
    session=None,
    timeout: float = 30.0,
) -> list[dict]:
    own_session = session is None
    if own_session:
        from .core import make_session

        session = make_session()
    try:
        data = _request_json(
            session,
            f"https://api.github.com/repos/{owner}/{repo}/releases",
            token=token,
            timeout=timeout,
            params={
                "per_page": max(1, min(int(limit or 20), 100)),
                "page": max(1, int(page or 1)),
            },
            not_found=f"仓库不存在或无法访问: {owner}/{repo}",
        )
    finally:
        if own_session:
            close = getattr(session, "close", None)
            if callable(close):
                close()
    if not isinstance(data, list):
        raise GitHubReleaseError("GitHub API 返回数据格式异常")
    releases = []
    for item in data:
        if not isinstance(item, dict) or item.get("draft"):
            continue
        releases.append(_normalize_release(owner, repo, item))
    return releases


def search_repositories(
    keyword: str,
    *,
    page: int = 1,
    limit: int = 8,
    token: str | None = None,
    session=None,
    timeout: float = 30.0,
) -> list[dict]:
    text = str(keyword or "").strip()
    if not text:
        raise GitHubReleaseError("请输入要搜索的关键词、owner/repo 或 GitHub 链接")
    own_session = session is None
    if own_session:
        from .core import make_session

        session = make_session()
    try:
        data = _request_json(
            session,
            "https://api.github.com/search/repositories",
            token=token,
            timeout=timeout,
            params={
                "q": text,
                "per_page": max(1, min(int(limit or 8), 50)),
                "page": max(1, int(page or 1)),
            },
            not_found="GitHub 仓库搜索接口不存在",
        )
    finally:
        if own_session:
            close = getattr(session, "close", None)
            if callable(close):
                close()
    if not isinstance(data, dict):
        raise GitHubReleaseError("GitHub API 返回数据格式异常")
    items = data.get("items")
    if not isinstance(items, list):
        raise GitHubReleaseError("GitHub API 返回数据格式异常")
    repositories = []
    for item in items:
        if not isinstance(item, dict):
            continue
        owner_info = item.get("owner") if isinstance(item.get("owner"), dict) else {}
        full_name = str(item.get("full_name") or "").strip()
        if not full_name:
            owner_name = str(owner_info.get("login") or "").strip()
            repo_name = str(item.get("name") or "").strip()
            if owner_name and repo_name:
                full_name = f"{owner_name}/{repo_name}"
        parts = full_name.split("/")
        if len(parts) != 2 or not _valid_repo(parts[0], parts[1]):
            continue
        owner, repo = parts
        try:
            stars = int(item.get("stargazers_count") or 0)
        except (TypeError, ValueError):
            stars = 0
        repositories.append(
            {
                "owner": owner,
                "repo": repo,
                "full_name": full_name,
                "html_url": str(item.get("html_url") or _canonical(owner, repo, "repo")),
                "description": str(item.get("description") or ""),
                "stars": stars,
                "avatar_url": str(
                    owner_info.get("avatar_url")
                    or f"https://github.com/{owner}.png?size=128"
                ),
            }
        )
    return repositories


def _short_text(value: object, limit: int = 120) -> str:
    text = re.sub(r"<[^>]+>", " ", str(value or ""))
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > limit:
        return text[: limit - 1].rstrip() + "…"
    return text


def _release_search_result(release: dict, *, asset_url: str = "") -> dict:
    owner = str(release.get("owner") or "")
    repo = str(release.get("repo") or "")
    tag = str(release.get("tag_name") or "")
    assets = list(release.get("assets") or [])
    best = None
    try:
        chosen = select_release_assets(assets, platform="auto", arch="auto")
        if chosen:
            best = chosen[0]
    except GitHubReleaseError:
        best = None
    full_name = f"{owner}/{repo}"
    title = f"{full_name} {tag}".strip()
    if release.get("prerelease"):
        title = f"{title} (预发布)"
    release_name = str(release.get("name") or "").strip()
    author = release_name if release_name and release_name not in (tag, title) else full_name
    release_url = (
        str(release.get("html_url") or "").strip()
        or _canonical(owner, repo, "release", tag=tag)
    )
    url = asset_url or release_url
    published = str(release.get("published_at") or "").strip()
    description_parts = []
    if release.get("prerelease"):
        description_parts.append("预发布版本")
    if published:
        description_parts.append(f"发布：{published[:10]}")
    if best is not None:
        size = human_size(best.get("size") or 0) if best.get("size") else "大小未知"
        description_parts.append(f"当前系统推荐：{best.get('name')} ({size})")
    if assets:
        description_parts.append(f"资产 {len(assets)} 个：{_format_asset_list(assets, 4)}")
    else:
        description_parts.append("该版本没有可下载资产")
    body = _short_text(release.get("body"))
    if body:
        description_parts.append(body)
    return {
        "source": "github",
        "kind": "software",
        "title": title,
        "author": author,
        "url": url,
        "page_url": release_url,
        "cover": f"https://github.com/{owner}.png?size=128",
        "duration": "",
        "description": "；".join(description_parts),
        "owner": owner,
        "repo": repo,
        "tag": tag,
        "release_name": release_name,
        "prerelease": bool(release.get("prerelease")),
        "published_at": published,
        "assets": assets,
        "asset_name": str(best.get("name") or "") if best is not None else "",
        "recommended_asset": best,
        "asset_url": asset_url,
        "body": str(release.get("body") or ""),
    }


def search_release_results(
    keyword: str,
    *,
    page: int = 1,
    limit: int = 20,
    token: str | None = None,
    session=None,
    timeout: float = 30.0,
) -> list[dict]:
    text = str(keyword or "").strip()
    if not text:
        raise GitHubReleaseError("请输入要搜索的关键词、owner/repo 或 GitHub 链接")
    page = max(1, int(page or 1))
    limit = max(1, min(int(limit or 20), 100))
    own_session = session is None
    if own_session:
        from .core import make_session

        session = make_session()
    try:
        target = parse_target(text)
        if target is not None:
            owner = str(target.get("owner") or "")
            repo = str(target.get("repo") or "")
            tag = target.get("tag")
            if target.get("kind") in ("asset", "release") and tag:
                release = fetch_release(
                    owner,
                    repo,
                    tag=tag,
                    token=token,
                    session=session,
                    timeout=timeout,
                )
                asset_url = str(target.get("url") or "") if target.get("kind") == "asset" else ""
                return [_release_search_result(release, asset_url=asset_url)]
            releases = fetch_releases(
                owner,
                repo,
                page=page,
                limit=limit,
                token=token,
                session=session,
                timeout=timeout,
            )
            if not releases:
                raise GitHubReleaseError(f"仓库暂无已发布的 Release: {owner}/{repo}")
            return [_release_search_result(item) for item in releases]
        repositories = search_repositories(
            text,
            page=page,
            limit=min(8, max(3, limit)),
            token=token,
            session=session,
            timeout=timeout,
        )
        results = []
        first_error = None
        for repo_item in repositories:
            if len(results) >= limit:
                break
            owner = str(repo_item.get("owner") or "")
            repo = str(repo_item.get("repo") or "")
            remaining = limit - len(results)
            try:
                releases = fetch_releases(
                    owner,
                    repo,
                    page=1,
                    limit=min(5, remaining),
                    token=token,
                    session=session,
                    timeout=timeout,
                )
            except GitHubReleaseError as exc:
                message = str(exc)
                if "速率限制" in message or "拒绝访问" in message:
                    raise
                if first_error is None:
                    first_error = exc
                continue
            for release in releases:
                results.append(_release_search_result(release))
                if len(results) >= limit:
                    break
        if not results and first_error is not None:
            raise first_error
        return results
    finally:
        if own_session:
            close = getattr(session, "close", None)
            if callable(close):
                close()


def asset_platform(name: str) -> str | None:
    low = str(name or "").lower()
    if re.search(r"\.(?:exe|msi|msix|msixbundle|appx|appxbundle)$", low):
        return "windows"
    if re.search(r"\.(?:dmg|pkg|mpkg)$", low):
        return "macos"
    if re.search(r"\.(?:deb|rpm|appimage|snap|flatpak)$", low):
        return "linux"
    if re.search(r"\.(?:apk|aab)$", low):
        return "android"
    if low.endswith(".ipa"):
        return "ios"
    if re.search(
        r"(?:^|[^a-z])(?:windows|win64|win32|win|win[-_ ]?(?:x64|x86|arm64))(?:[^a-z]|$)",
        low,
    ):
        return "windows"
    if re.search(
        r"(?:^|[^a-z])(?:macos|mac[-_ ]?os|macosx|osx|darwin|mac[-_ ]?(?:x64|arm64|amd64))(?![a-z])",
        low,
    ):
        return "macos"
    if re.search(
        r"(?:^|[^a-z])mac(?:[^a-z]|$)",
        low,
    ):
        return "macos"
    if re.search(
        r"(?:^|[^a-z])(?:linux|ubuntu|debian|fedora|appimage|gnome|glibc|musl)(?:[^a-z]|$)",
        low,
    ):
        return "linux"
    if re.search(r"(?:^|[^a-z])android(?:[^a-z]|$)", low):
        return "android"
    if re.search(r"(?:^|[^a-z])(?:ios|iphone|ipad)(?:[^a-z]|$)", low):
        return "ios"
    return None


def asset_arch(name: str) -> str | None:
    low = str(name or "").lower()
    if re.search(r"(?:^|[^a-z0-9])(?:universal2?|all[-_ ]?arch)(?:[^a-z0-9]|$)", low):
        return "universal"
    if re.search(
        r"(?:^|[^a-z0-9])(?:arm64|aarch64|apple[-_ ]?silicon|armv8|arm64e)(?:[^a-z0-9]|$)",
        low,
    ):
        return "arm64"
    if re.search(
        r"(?:^|[^a-z0-9])(?:x64|amd64|x86[_-]?64|win64|64[-_ ]?bit)(?:[^a-z0-9]|$)",
        low,
    ):
        return "x64"
    if re.search(
        r"(?:^|[^a-z0-9])(?:x86(?!_?64)|i[3-6]86|win32|32[-_ ]?bit)(?:[^a-z0-9]|$)",
        low,
    ):
        return "x86"
    if re.search(
        r"(?:^|[^a-z0-9])(?:armv[5-7]|armhf|arm32|armeabi)(?:[^a-z0-9]|$)",
        low,
    ):
        return "arm32"
    return None


def _asset_ext(name: str) -> str:
    low = name.lower()
    for suffix in sorted(
        _METADATA_EXT + _INSTALLER_EXT + _ARCHIVE_EXT,
        key=len,
        reverse=True,
    ):
        if low.endswith(suffix):
            return suffix
    return ""


def _is_metadata_asset(name: str) -> bool:
    low = str(name or "").strip().lower()
    if not low:
        return True
    if _METADATA_NAME_RE.search(low):
        return True
    if any(low.endswith(ext) for ext in _METADATA_EXT):
        return True
    return False


def _asset_score(asset: dict, platform: str, arch: str) -> int:
    name = str(asset.get("name") or "")
    low = name.lower()
    score = 0
    ext = _asset_ext(low)
    if ext in _INSTALLER_EXT:
        score += 30
    elif re.search(r"(?:^|[._-])(?:setup|installer|install)(?:[._-]|$)", low):
        score += 20
    elif ext in _ARCHIVE_EXT:
        score += 10
    else:
        score += 5
    if platform != "any" and asset_platform(low) == platform:
        score += 20
    asset_a = asset_arch(low)
    if asset_a == arch:
        score += 15
    elif asset_a == "universal":
        score += 10
    if re.search(r"(?:^|[._-])(?:portable|standalone|static)(?:[._-]|$)", low):
        score -= 3
    if re.search(r"(?:^|[._-])(?:debug|symbols?|pdb|source)(?:[._-]|$)", low):
        score -= 15
    return score


def _format_asset_list(assets: list[dict], limit: int = 12) -> str:
    names = [str(item.get("name") or "") for item in assets[:limit]]
    text = ", ".join(name for name in names if name)
    if len(assets) > limit:
        text += f" 等 {len(assets)} 个"
    return text


def select_release_assets(
    assets: list[dict],
    *,
    platform: str = "auto",
    arch: str = "auto",
    pattern: str | None = None,
    all_assets: bool = False,
) -> list[dict]:
    target_platform = current_platform() if platform == "auto" else platform
    target_arch = current_arch() if arch == "auto" else arch
    items = [item for item in assets if isinstance(item, dict) and item.get("name")]
    if not items:
        raise GitHubReleaseError("该 Release 没有可下载的资产")
    if pattern:
        try:
            regex = re.compile(pattern, re.I)
        except re.error as exc:
            raise GitHubReleaseError(f"资产筛选正则无效: {exc}") from exc
        matches = [item for item in items if regex.search(str(item.get("name") or ""))]
        if not matches:
            raise GitHubReleaseError(
                f"没有匹配 {pattern} 的资产; 可用资产: {_format_asset_list(items)}"
            )
        if all_assets:
            return matches
        ranked = sorted(
            enumerate(matches),
            key=lambda pair: (
                -_asset_score(pair[1], target_platform, target_arch),
                pair[0],
            ),
        )
        return [ranked[0][1]]
    candidates = [item for item in items if not _is_metadata_asset(str(item.get("name") or ""))]
    if not candidates:
        raise GitHubReleaseError(
            f"未找到安装包资产; 可用资产: {_format_asset_list(items)}"
        )
    if target_platform != "any":
        matched = [
            item
            for item in candidates
            if asset_platform(str(item.get("name") or "")) == target_platform
        ]
        if matched:
            candidates = matched
        else:
            unknown = [
                item
                for item in candidates
                if asset_platform(str(item.get("name") or "")) is None
            ]
            if unknown:
                candidates = unknown
            else:
                raise GitHubReleaseError(
                    f"没有适用于 {target_platform} 的安装包; 可用资产: {_format_asset_list(items)}"
                )
    if target_arch != "any":
        compatible = [
            item
            for item in candidates
            if asset_arch(str(item.get("name") or ""))
            in (target_arch, "universal", None)
        ]
        if not compatible:
            raise GitHubReleaseError(
                f"没有适用于 {target_platform}/{target_arch} 的安装包; 可用资产: {_format_asset_list(items)}"
            )
        exact = [
            item
            for item in compatible
            if asset_arch(str(item.get("name") or "")) in (target_arch, "universal")
        ]
        candidates = exact or compatible
    if all_assets:
        return candidates
    ranked = sorted(
        enumerate(candidates),
        key=lambda pair: (
            -_asset_score(pair[1], target_platform, target_arch),
            pair[0],
        ),
    )
    return [ranked[0][1]]


def download_release_assets(
    assets: list[dict],
    opts: DownloadOptions,
    *,
    out_dir: str | Path | None = None,
    token: str | None = None,
) -> DownloadResult:
    target_dir = Path(out_dir or opts.out_dir).expanduser()
    target_dir.mkdir(parents=True, exist_ok=True)
    succeeded = 0
    failed = 0
    for asset in assets:
        name = str(asset.get("name") or "").strip()
        browser_url = str(asset.get("browser_download_url") or "").strip()
        api_url = str(asset.get("url") or "").strip()
        url = api_url if token and api_url else browser_url
        if not url:
            failed += 1
            continue
        download_opts = opts
        if token and api_url and api_url == url:
            headers = dict(opts.headers or {})
            if not any(key.lower() == "authorization" for key in headers):
                headers["Authorization"] = f"Bearer {token}"
            if not any(key.lower() == "accept" for key in headers):
                headers["Accept"] = "application/octet-stream"
            download_opts = replace(opts, headers=headers)
        filename = safe_name(name or name_from_url(url), "download")
        dest = target_dir / filename
        log(
            f"[GitHub] 下载 {filename}"
            + (f" ({human_size(asset.get('size') or 0)})" if asset.get("size") else "")
        )
        result = download(
            "file",
            [url],
            download_opts,
            target=dest,
        )
        if getattr(result, "ok", bool(result)):
            succeeded += 1
        else:
            failed += 1
    return DownloadResult(failed == 0 and succeeded > 0, succeeded, failed)
