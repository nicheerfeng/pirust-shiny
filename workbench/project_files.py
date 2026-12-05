"""Bounded, read-only access to files inside mounted projects."""

from __future__ import annotations

import base64
import os
import subprocess
import zipfile
from itertools import islice
from pathlib import Path
from xml.etree import ElementTree

from .kernel import BIN_ROOT, DATA, WORKSPACE

_IMAGES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}


_AUDIO = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
}


_HIDDEN_NAMES = {
    "credentials.json",
    "auth.json",
    "id_rsa",
    "id_ed25519",
    "models.json",
    "settings.json",
    "threads.sqlite3",
}


def _visible(name: str) -> bool:
    return (
        not name.startswith(".")
        and name not in {"node_modules", "__pycache__", "runtime-data"}
        and name.lower() not in _HIDDEN_NAMES
        and Path(name).suffix.lower() not in {".pem", ".key", ".pfx", ".p12"}
    )


def _is_blocked_path(candidate: Path) -> bool:
    data_resolved = DATA.resolve()
    ws_resolved = WORKSPACE.resolve()
    bin_resolved = BIN_ROOT.resolve()
    if candidate == bin_resolved or candidate.is_relative_to(bin_resolved):
        return True
    if candidate == data_resolved or (
        candidate.is_relative_to(data_resolved)
        and not candidate.is_relative_to(ws_resolved)
    ):
        return True
    return False


def project_path(root: Path, relative: str = "") -> Path:
    root = root.resolve(strict=True)
    request = Path(relative)
    if request.is_absolute() or request.drive or ".." in request.parts:
        raise ValueError("请选择项目内的路径")
    candidate = root.joinpath(request).resolve(strict=True)
    if not candidate.is_relative_to(root) or _is_blocked_path(candidate):
        raise ValueError("该路径不在可浏览范围内")
    if any(
        not _visible(part) for part in candidate.relative_to(root).parts + request.parts
    ):
        raise ValueError("该文件不在可浏览范围内")
    return candidate


def children(
    root: Path, relative: str = "", prefix: str = ""
) -> list[tuple[str, bool]]:
    directory = project_path(root, relative)
    items: list[tuple[str, bool]] = []
    with os.scandir(directory) as entries:
        for entry in islice(entries, 5000):
            if not _visible(entry.name) or entry.is_symlink():
                continue
            if not entry.name.casefold().startswith(prefix.casefold()):
                continue
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
                is_file = entry.is_file(follow_symlinks=False)
            except OSError:
                continue
            if not (is_dir or is_file):
                continue
            if _is_blocked_path((directory / entry.name).resolve()):
                continue
            items.append((entry.name, is_dir))
    return sorted(items, key=lambda item: (not item[1], item[0].casefold()))[:300]


def completions(root: Path, fragment: str) -> list[dict[str, str]]:
    folder, _, prefix = fragment.replace("\\", "/").rpartition("/")
    paths = children(root, folder, prefix)
    return [
        {
            "label": name + ("/" if is_dir else ""),
            "value": "@"
            + (folder + "/" if folder else "")
            + name
            + ("/" if is_dir else ""),
        }
        for name, is_dir in paths[:12]
    ]


def _word_text(path: Path) -> str:
    try:
        with (
            zipfile.ZipFile(path) as archive,
            archive.open("word/document.xml") as document,
        ):
            content = document.read(512 * 1024 + 1)
        if len(content) > 512 * 1024 or b"<!DOCTYPE" in content.upper():
            raise ValueError("文档无法在预览大小限制内读取")
        root = ElementTree.fromstring(content)
    except (KeyError, zipfile.BadZipFile, ElementTree.ParseError) as error:
        raise ValueError("无法解析文档") from error
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    return "\n".join(
        "".join(part.text or "" for part in paragraph.iter(ns + "t"))
        for paragraph in root.iter(ns + "p")
    )


def preview(root: Path, relative: str) -> tuple[str, str]:
    path = project_path(root, relative)
    if not path.is_file():
        raise ValueError("请选择普通文件")
    suffix = path.suffix.lower()
    if suffix == ".docx":
        return "text", _word_text(path)
    mime = (
        _IMAGES.get(suffix)
        or _AUDIO.get(suffix)
        or ("application/pdf" if suffix == ".pdf" else None)
    )
    with path.open("rb") as stream:
        raw = stream.read((4 * 1024 * 1024 if mime else 256 * 1024) + 1)
    if mime:
        if len(raw) > 4 * 1024 * 1024:
            return "binary", "文件超过 4 MiB，可下载后打开"
        if suffix == ".pdf" and not raw.startswith(b"%PDF-"):
            return "binary", "文件头与格式不符"
        kind = "pdf" if suffix == ".pdf" else mime.split("/", 1)[0]
        return kind, f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
    if b"\0" in raw:
        return "binary", "此文件可下载后打开"
    text = raw[: 256 * 1024].decode("utf-8-sig", errors="replace")
    mode = "markdown" if suffix in {".md", ".markdown"} else "text"
    return mode, text + ("\n\n… 已截断" if len(raw) > 256 * 1024 else "")


def git_view(root: Path, relative: str = "") -> str:
    args = ["status", "--short", "--untracked-files=normal"]
    if relative:
        path = project_path(root, relative)
        args = ["diff", "--no-ext-diff", "--no-textconv", "HEAD", "--", str(path)]
    result = subprocess.run(
        [
            "git",
            "--no-pager",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.quotePath=false",
            "-C",
            str(root),
            *args,
        ],
        capture_output=True,
        check=False,
        timeout=5,
    )
    if result.returncode:
        raise ValueError("当前项目没有可读取的版本状态")
    return result.stdout[:128_000].decode("utf-8", errors="replace") or "没有变更"
