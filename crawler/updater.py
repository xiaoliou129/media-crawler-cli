from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from . import core
from . import github as github_mod
from . import media as media_mod

__all__ = [
    "UpdateError",
    "STARTUP_TIMEOUT",
    "target_path",
    "parse_ytdlp_version",
    "parse_ffprobe_version",
    "version_key",
    "local_ytdlp_version",
    "local_ffprobe_version",
    "latest_ytdlp_release",
    "latest_ffprobe_release",
    "check_updates",
    "download_update",
    "format_update_line",
    "format_update_prompt",
    "format_download_result",
]

STARTUP_TIMEOUT = 8.0


class UpdateError(RuntimeError):
    pass


def target_path(name: str) -> Path:
    exe = ".exe" if os.name == "nt" else ""
    folder = core.DATA_DIR / "bin"
    if name == "yt-dlp":
        return folder / f"yt-dlp{exe}"
    if name == "ffprobe":
        return folder / f"ffprobe{exe}"
    raise UpdateError(f"未知工具: {name}")


def parse_ytdlp_version(text: str) -> str:
    raw = str(text or "")
    match = re.search(r"\d{4}\.\d{1,2}\.\d{1,2}(?:\.\d+)?", raw)
    if match:
        return match.group(0)
    match = re.search(r"\d+(?:\.\d+)+", raw)
    return match.group(0) if match else ""


def parse_ffprobe_version(text: str) -> str:
    raw = str(text or "").strip()
    match = re.search(r"ffprobe\s+version\s+(\S+)", raw, re.I)
    if not match:
        match = re.search(r"version\s+(\S+)", raw, re.I)
    if not match:
        numeric = re.search(r"\d+(?:\.\d+)+", raw)
        return numeric.group(0) if numeric else ""
    token = match.group(1).strip().strip(",;")
    if token.lower().startswith("n-"):
        return token
    numeric = re.search(r"\d+(?:\.\d+)+", token)
    return numeric.group(0) if numeric else token


def version_key(version: str) -> tuple[int, ...]:
    parts = [int(item) for item in re.findall(r"\d+", str(version or ""))]
    while parts and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _run_version(cmd: list[str], timeout: float = 8.0) -> str:
    kwargs = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": timeout,
    }
    if os.name == "nt":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run(cmd, **kwargs)
    except Exception:
        return ""
    if int(getattr(result, "returncode", 1) or 0) != 0:
        return ""
    stdout = str(getattr(result, "stdout", "") or "")
    stderr = str(getattr(result, "stderr", "") or "")
    return f"{stdout}\n{stderr}"


def local_ytdlp_version() -> str:
    try:
        command = media_mod.ytdlp_command()
    except Exception:
        return ""
    return parse_ytdlp_version(_run_version([*command, "--version"]))


def local_ffprobe_version() -> str:
    try:
        path = core.resolve_bin("ffprobe")
    except Exception:
        return ""
    if not path:
        return ""
    return parse_ffprobe_version(_run_version([path, "-version"]))


def latest_ytdlp_release(session=None, timeout: float = STARTUP_TIMEOUT) -> dict:
    release = github_mod.fetch_release(
        "yt-dlp", "yt-dlp", session=session, timeout=timeout
    )
    tag = str(release.get("tag_name") or "").strip().lstrip("vV")
    if not tag:
        raise UpdateError("yt-dlp 最新版本号为空")
    assets = release.get("assets") or []
    names = ("yt-dlp.exe", "yt-dlp") if os.name == "nt" else ("yt-dlp", "yt-dlp.exe")
    asset = None
    for wanted in names:
        asset = next(
            (
                item
                for item in assets
                if str(item.get("name") or "") == wanted
                and str(item.get("browser_download_url") or "")
            ),
            None,
        )
        if asset is not None:
            break
    if asset is None:
        raise UpdateError("yt-dlp 最新版本缺少可执行文件")
    return {
        "name": "yt-dlp",
        "latest": tag,
        "asset_name": str(asset.get("name") or ""),
        "url": str(asset.get("browser_download_url") or ""),
        "size": int(asset.get("size") or 0),
        "published_at": str(release.get("published_at") or ""),
    }


def latest_ffprobe_release(session=None, timeout: float = STARTUP_TIMEOUT) -> dict:
    release = github_mod.fetch_release(
        "GyanD", "codexffmpeg", session=session, timeout=timeout
    )
    tag = str(release.get("tag_name") or "").strip().lstrip("vV")
    if not tag:
        raise UpdateError("ffprobe 最新版本号为空")
    assets = release.get("assets") or []
    candidates = [
        item
        for item in assets
        if str(item.get("name") or "").lower().endswith(".zip")
        and "essentials" in str(item.get("name") or "").lower()
        and str(item.get("browser_download_url") or "")
    ]
    if not candidates:
        raise UpdateError("FFmpeg 最新版本缺少 essentials 压缩包")
    expected = f"ffmpeg-{tag.lower()}-essentials_build.zip"

    def score(item: dict) -> tuple[int, int]:
        name = str(item.get("name") or "").lower()
        if name == expected:
            return (0, 0)
        if "essentials_build.zip" in name:
            return (1, 0)
        return (2, 0)

    asset = min(enumerate(candidates), key=lambda pair: (score(pair[1]), pair[0]))[1]
    return {
        "name": "ffprobe",
        "latest": tag,
        "asset_name": str(asset.get("name") or ""),
        "url": str(asset.get("browser_download_url") or ""),
        "size": int(asset.get("size") or 0),
        "published_at": str(release.get("published_at") or ""),
    }


def _snapshot_date(version: str) -> str:
    match = re.search(r"-(20\d{6})$", str(version or ""))
    return match.group(1) if match else ""


def _release_date(value: str) -> str:
    match = re.search(r"(20\d{2})-(\d{2})-(\d{2})", str(value or ""))
    return "".join(match.groups()) if match else ""


def _ytdlp_needs_update(current: str, latest: str) -> bool:
    if not latest:
        return False
    if not current:
        return True
    return version_key(current) < version_key(latest)


def _ffprobe_needs_update(current: str, latest: str, published_at: str) -> bool:
    if not latest:
        return False
    if not current:
        return True
    if current.lower().startswith("n-"):
        current_date = _snapshot_date(current)
        release_date = _release_date(published_at)
        if current_date and release_date:
            return current_date < release_date
        return False
    return version_key(current) < version_key(latest)


def check_updates(session=None, timeout: float = STARTUP_TIMEOUT) -> list[dict]:
    own_session = session is None
    if own_session:
        try:
            session = core.make_session(retries=0, timeout=timeout)
        except Exception:
            session = None
    updates: list[dict] = []
    try:
        if session is not None:
            try:
                local = local_ytdlp_version()
                info = latest_ytdlp_release(session, timeout)
                if _ytdlp_needs_update(local, str(info.get("latest") or "")):
                    updates.append(
                        {
                            "name": "yt-dlp",
                            "current": local,
                            "latest": str(info.get("latest") or ""),
                            "asset_name": str(info.get("asset_name") or ""),
                            "url": str(info.get("url") or ""),
                            "size": int(info.get("size") or 0),
                            "published_at": str(info.get("published_at") or ""),
                            "target": str(target_path("yt-dlp")),
                        }
                    )
            except Exception:
                pass
            try:
                local = local_ffprobe_version()
                info = latest_ffprobe_release(session, timeout)
                if _ffprobe_needs_update(
                    local,
                    str(info.get("latest") or ""),
                    str(info.get("published_at") or ""),
                ):
                    updates.append(
                        {
                            "name": "ffprobe",
                            "current": local,
                            "latest": str(info.get("latest") or ""),
                            "asset_name": str(info.get("asset_name") or ""),
                            "url": str(info.get("url") or ""),
                            "size": int(info.get("size") or 0),
                            "published_at": str(info.get("published_at") or ""),
                            "target": str(target_path("ffprobe")),
                        }
                    )
            except Exception:
                pass
    finally:
        if own_session and session is not None:
            close = getattr(session, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
    return updates


def _download_to_temp(
    url: str,
    target: Path,
    session,
    timeout: float,
    progress,
    size: int,
) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".part", dir=str(target.parent)
    )
    os.close(handle)
    temp = Path(temp_name)
    response = None
    try:
        response = session.get(url, stream=True, timeout=timeout)
        status = int(getattr(response, "status_code", 200) or 200)
        if status >= 400:
            raise UpdateError(f"HTTP {status}")
        headers = getattr(response, "headers", {}) or {}
        raw_total = headers.get("Content-Length") or headers.get("content-length")
        try:
            total = int(raw_total) if raw_total is not None else 0
        except (TypeError, ValueError):
            total = 0
        if total <= 0:
            total = int(size or 0)
        done = 0
        with open(temp, "wb") as output:
            for chunk in response.iter_content(256 * 1024):
                if not chunk:
                    continue
                output.write(chunk)
                done += len(chunk)
                if progress is not None:
                    try:
                        progress(done, total)
                    except Exception:
                        pass
        if temp.stat().st_size <= 0:
            raise UpdateError("下载内容为空")
        return temp
    except Exception:
        try:
            temp.unlink(missing_ok=True)
        except Exception:
            pass
        raise
    finally:
        if response is not None:
            close = getattr(response, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass


def _activate_ffprobe(target: Path) -> None:
    try:
        cfg = core.load_config()
    except Exception:
        return
    explicit = str(cfg.get("ffprobe") or "").strip()
    if not explicit or explicit == str(target):
        return
    cfg["ffprobe"] = str(target)
    try:
        core.save_config(cfg)
    except Exception:
        pass


def _extract_ffprobe(archive: Path, target: Path) -> Path:
    handle, temp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".part", dir=str(target.parent)
    )
    os.close(handle)
    temp = Path(temp_name)
    try:
        with zipfile.ZipFile(archive) as package:
            members = [
                item
                for item in package.infolist()
                if not item.is_dir()
                and item.filename.replace("\\", "/").rsplit("/", 1)[-1].lower()
                in ("ffprobe.exe", "ffprobe")
            ]
            if not members:
                raise UpdateError("FFmpeg 压缩包中未找到 ffprobe.exe")
            preferred = [
                item
                for item in members
                if "/bin/" in "/" + item.filename.replace("\\", "/").lower()
            ]
            member = (preferred or members)[0]
            with package.open(member) as source, open(temp, "wb") as output:
                shutil.copyfileobj(source, output)
        if temp.stat().st_size <= 0:
            raise UpdateError("ffprobe.exe 内容为空")
        return temp
    except Exception:
        try:
            temp.unlink(missing_ok=True)
        except Exception:
            pass
        raise


def download_update(
    update: dict,
    session=None,
    timeout: float = 60.0,
    progress=None,
) -> dict:
    name = str(update.get("name") or "")
    url = str(update.get("url") or "")
    result = {"ok": False, "name": name, "path": "", "message": ""}
    try:
        target = target_path(name)
        result["path"] = str(target)
    except Exception as exc:
        result["message"] = f"下载 {name or '更新'} 失败: {exc}"
        return result
    if not url:
        result["message"] = f"下载 {name} 更新失败: 缺少下载地址"
        return result
    own_session = session is None
    if own_session:
        try:
            session = core.make_session(retries=1, timeout=timeout)
        except Exception as exc:
            result["message"] = f"下载 {name} 更新失败: {exc}"
            return result
    downloaded = None
    extracted = None
    try:
        downloaded = _download_to_temp(
            url,
            target,
            session,
            timeout,
            progress,
            int(update.get("size") or 0),
        )
        if name == "ffprobe":
            extracted = _extract_ffprobe(downloaded, target)
            os.replace(extracted, target)
            extracted = None
        else:
            os.replace(downloaded, target)
            downloaded = None
        if os.name != "nt":
            try:
                os.chmod(target, 0o755)
            except Exception:
                pass
        if name == "ffprobe":
            _activate_ffprobe(target)
        latest = str(update.get("latest") or "")
        result["ok"] = True
        result["message"] = (
            f"已更新 {name} 到 {latest}: {target}" if latest else f"已更新 {name}: {target}"
        )
    except Exception as exc:
        result["message"] = f"下载 {name} 更新失败: {exc}"
    finally:
        for path in (downloaded, extracted):
            if path is not None:
                try:
                    path.unlink(missing_ok=True)
                except Exception:
                    pass
        if own_session and session is not None:
            close = getattr(session, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
    return result


def format_update_line(update: dict) -> str:
    current = str(update.get("current") or "未安装")
    return (
        f"[更新] {update.get('name') or ''}: 当前 {current} -> "
        f"最新 {update.get('latest') or ''}"
    )


def format_update_prompt(updates: list[dict]) -> str:
    lines = ["发现新版本："]
    for update in updates:
        current = str(update.get("current") or "未安装")
        lines.append(
            f"  {update.get('name') or ''}: {current} → {update.get('latest') or ''}"
        )
    return "\n".join(lines)


def format_download_result(result: dict) -> str:
    message = str(result.get("message") or "更新失败")
    return f"[更新] {message}"
