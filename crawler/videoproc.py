from __future__ import annotations

from pathlib import Path

from . import core

__all__ = [
    "exe_path",
    "available",
    "build_convert_command",
    "build_merge_command",
    "run_convert",
    "run_merge",
]

_EXE_NAME = "videoproc.exe"
_MISSING = object()
_exe_cache: object = _MISSING


def _candidates() -> list[Path]:
    roots = (
        core.BUNDLE_DIR,
        core.APP_DIR,
        Path(__file__).resolve().parent.parent,
        Path(__file__).resolve().parent,
    )
    return [root / "native" / _EXE_NAME for root in roots]


def exe_path() -> Path | None:
    global _exe_cache
    if _exe_cache is not _MISSING:
        return _exe_cache
    found: Path | None = None
    seen: set[Path] = set()
    for path in _candidates():
        try:
            key = path.resolve()
        except OSError:
            key = path
        if key in seen:
            continue
        seen.add(key)
        if path.is_file():
            found = path
            break
    _exe_cache = found
    return found


def available() -> bool:
    return exe_path() is not None


def _resolve_exe() -> str:
    exe = exe_path()
    if exe is None:
        raise RuntimeError("native/videoproc.exe 不存在，请先运行 native/build.bat")
    return str(exe)


def build_convert_command(
    input_path,
    output_path,
    *,
    codec: str = "libx264",
    crf: int = 23,
    preset: str = "veryfast",
    width: int = 0,
    height: int = 0,
    fps: int = 0,
    no_audio: bool = False,
    audio_bitrate: str = "128k",
    ffmpeg: str = "",
) -> list[str]:
    cmd = [
        _resolve_exe(),
        "convert",
        str(input_path),
        "-o",
        str(output_path),
        "--codec",
        str(codec),
        "--crf",
        str(int(crf)),
        "--preset",
        str(preset),
        "--audio-bitrate",
        str(audio_bitrate),
    ]
    if width:
        cmd += ["--width", str(int(width))]
    if height:
        cmd += ["--height", str(int(height))]
    if fps:
        cmd += ["--fps", str(int(fps))]
    if no_audio:
        cmd.append("--no-audio")
    if ffmpeg:
        cmd += ["--ffmpeg", str(ffmpeg)]
    return cmd


def build_merge_command(
    files,
    output_path,
    *,
    reencode: bool = False,
    crf: int = 23,
    preset: str = "veryfast",
    ffmpeg: str = "",
) -> list[str]:
    inputs = [str(item) for item in files]
    cmd = [_resolve_exe(), "merge", *inputs, "-o", str(output_path)]
    if reencode:
        cmd.append("--reencode")
    cmd += ["--crf", str(int(crf)), "--preset", str(preset)]
    if ffmpeg:
        cmd += ["--ffmpeg", str(ffmpeg)]
    return cmd


def run_convert(
    input_path,
    output_path,
    *,
    codec: str = "libx264",
    crf: int = 23,
    preset: str = "veryfast",
    width: int = 0,
    height: int = 0,
    fps: int = 0,
    no_audio: bool = False,
    audio_bitrate: str = "128k",
    ffmpeg: str = "",
):
    cmd = build_convert_command(
        input_path,
        output_path,
        codec=codec,
        crf=crf,
        preset=preset,
        width=width,
        height=height,
        fps=fps,
        no_audio=no_audio,
        audio_bitrate=audio_bitrate,
        ffmpeg=ffmpeg,
    )
    return core.run_command(cmd)


def run_merge(
    files,
    output_path,
    *,
    reencode: bool = False,
    crf: int = 23,
    preset: str = "veryfast",
    ffmpeg: str = "",
):
    cmd = build_merge_command(
        files,
        output_path,
        reencode=reencode,
        crf=crf,
        preset=preset,
        ffmpeg=ffmpeg,
    )
    return core.run_command(cmd)
