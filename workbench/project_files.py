"""服务根目录与项目文件的只读浏览、索引、预览与受控文本编辑。"""

from __future__ import annotations

import base64
import codecs
import hashlib
import re
import stat
import tempfile
import threading
import json
import os
import subprocess
import zipfile
from itertools import islice
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from .kernel import BIN_ROOT, DATA, WORKSPACE

_PREVIEW_MAX_BYTES = 1_500_000
_MEDIA_MAX_BYTES = 4 * 1024 * 1024
_EDITOR_WRITE_LOCK = threading.Lock()

_IMAGES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".svg": "image/svg+xml",
}

_AUDIO = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
}

_IGNORE_NAMES = {
    ".git",
    "__pycache__",
    "node_modules",
    ".ipynb_checkpoints",
    ".idea",
    ".vscode",
    ".local",
    "runtime-data",
    ".ruff_cache",
    ".pytest_cache",
    ".mypy_cache",
}

_BLOCKED_NAMES = {
    "credentials.json",
    "auth.json",
    "id_rsa",
    "id_ed25519",
    "models.json",
    "settings.json",
    "threads.sqlite3",
}

_BLOCKED_SUFFIXES = {".pem", ".key", ".pfx", ".p12"}

EDITABLE_EXT = {
    ".md",
    ".markdown",
    ".txt",
    ".jsonl",
    ".json",
    ".yaml",
    ".yml",
    ".csv",
    ".tsv",
    ".log",
    ".ini",
    ".cfg",
    ".toml",
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".jsx",
    ".css",
    ".html",
    ".htm",
    ".sql",
    ".sh",
    ".bat",
    ".ps1",
    ".xml",
}


def _is_env_file(name: str) -> bool:
    low = name.lower()
    return low == ".env" or low.startswith(".env.") or low.endswith(".env")


def _visible(name: str) -> bool:
    return (
        bool(name)
        and name not in _IGNORE_NAMES
        and name.lower() not in _BLOCKED_NAMES
        and not _is_env_file(name)
        and Path(name).suffix.lower() not in _BLOCKED_SUFFIXES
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


def format_size(size: int) -> str:
    """格式化字节大小为紧凑易读字符串。"""
    try:
        value = float(size)
    except (TypeError, ValueError):
        return "0B"
    for unit in ("B", "K", "M", "G"):
        if value < 1024:
            return f"{value:.0f}{unit}" if unit == "B" else f"{value:.1f}{unit}"
        value /= 1024
    return f"{value:.1f}T"


def _safe_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def project_path(root: Path, relative: str = "") -> Path:
    root = root.resolve(strict=True)
    request = Path(relative)
    if request.is_absolute() or request.drive or ".." in request.parts:
        raise ValueError("请选择目录内的路径")
    candidate = root.joinpath(request).resolve(strict=True)
    if not candidate.is_relative_to(root) or _is_blocked_path(candidate):
        raise ValueError("该路径不在可浏览范围内")
    if any(
        not _visible(part) for part in candidate.relative_to(root).parts + request.parts
    ):
        raise ValueError("该文件不在可浏览范围内")
    return candidate


def safe_tree_path(root: Path, relative: str = "") -> Path | None:
    """不抛异常版本：把相对路径解析为 root 内合法可见路径。"""
    clean = str(relative or "").strip().replace("\\", "/").lstrip("/")
    if not clean:
        try:
            resolved = root.resolve(strict=True)
        except OSError:
            return None
        return None if _is_blocked_path(resolved) else resolved
    try:
        return project_path(root, clean)
    except (OSError, ValueError):
        return None


def _list_visible_children(directory: Path) -> list[tuple[Path, bool]]:
    items: list[tuple[Path, bool]] = []
    try:
        with os.scandir(directory) as entries:
            for entry in islice(entries, 5000):
                if not _visible(entry.name) or entry.is_symlink():
                    continue
                try:
                    is_dir = entry.is_dir(follow_symlinks=False)
                    is_file = entry.is_file(follow_symlinks=False)
                except OSError:
                    continue
                if not (is_dir or is_file):
                    continue
                child = directory / entry.name
                try:
                    resolved = child.resolve()
                except OSError:
                    continue
                if _is_blocked_path(resolved):
                    continue
                items.append((child, is_dir))
    except OSError:
        return []
    return sorted(items, key=lambda item: (not item[1], item[0].name.casefold()))


def _tree_node(root: Path, path: Path, depth: int, is_dir: bool, *, expanded: bool) -> dict[str, Any]:
    rel = path.relative_to(root).as_posix()
    parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
    return {
        "rel": rel,
        "abs": str(path),
        "name": path.name,
        "depth": depth,
        "is_dir": is_dir,
        "parent": parent,
        "size": "" if is_dir else format_size(_safe_size(path)),
        "ext": "" if is_dir else path.suffix.lower(),
        "expanded": expanded,
    }


def tree_nodes(
    root: Path,
    expanded: set[str],
    keyword: str = "",
    *,
    max_nodes: int = 800,
    max_scan: int = 6000,
) -> list[dict[str, Any]]:
    """生成文件树节点列表；无过滤词时仅展开已打开目录，有过滤词时按需扫描树索引。"""
    resolved_root = root.resolve(strict=True)
    kw = keyword.strip().lower()
    if not kw:
        out: list[dict[str, Any]] = []

        def visit(folder: Path, depth: int) -> None:
            for child, is_dir in _list_visible_children(folder):
                if len(out) >= max_nodes:
                    return
                rel = child.relative_to(resolved_root).as_posix()
                opened = is_dir and rel in expanded
                out.append(_tree_node(resolved_root, child, depth, is_dir, expanded=opened))
                if opened:
                    visit(child, depth + 1)

        visit(resolved_root, 0)
        return out

    all_nodes: list[dict[str, Any]] = []
    by_rel: dict[str, dict[str, Any]] = {}
    children_map: dict[str, list[str]] = {}

    def walk(folder: Path, depth: int) -> None:
        for child, is_dir in _list_visible_children(folder):
            if len(all_nodes) >= max_scan:
                return
            node = _tree_node(resolved_root, child, depth, is_dir, expanded=False)
            all_nodes.append(node)
            by_rel[node["rel"]] = node
            children_map.setdefault(node["parent"], []).append(node["rel"])
            if is_dir:
                walk(child, depth + 1)

    walk(resolved_root, 0)
    matched = {
        node["rel"]
        for node in all_nodes
        if kw in node["name"].lower() or kw in node["rel"].lower()
    }
    visible_rels = set(matched)
    auto_expanded: set[str] = set()
    for rel in list(matched):
        parent = by_rel.get(rel, {}).get("parent", "")
        while parent:
            visible_rels.add(parent)
            auto_expanded.add(parent)
            parent = by_rel.get(parent, {}).get("parent", "")
    for rel in expanded:
        if rel in visible_rels:
            auto_expanded.add(rel)
            visible_rels.update(children_map.get(rel, []))

    result: list[dict[str, Any]] = []
    for node in all_nodes:
        if node["rel"] not in visible_rels:
            continue
        item = dict(node)
        item["expanded"] = node["is_dir"] and (node["rel"] in auto_expanded or node["rel"] in expanded)
        result.append(item)
        if len(result) >= max_nodes:
            break
    return result


def children(
    root: Path, relative: str = "", prefix: str = ""
) -> list[tuple[str, bool]]:
    directory = project_path(root, relative)
    items: list[tuple[str, bool]] = []
    prefix_cf = prefix.casefold()
    for child, is_dir in _list_visible_children(directory):
        if prefix_cf and not child.name.casefold().startswith(prefix_cf):
            continue
        items.append((child.name, is_dir))
    return items[:300]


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


def is_editable_file(root: Path, relative: str, max_bytes: int = _PREVIEW_MAX_BYTES) -> bool:
    """判断相对路径对应文件是否允许在线编辑。"""
    target = safe_tree_path(root, relative)
    return bool(
        target
        and target.is_file()
        and target.suffix.lower() in EDITABLE_EXT
        and _safe_size(target) <= max_bytes
    )


def _editor_bytes(path: Path, max_bytes: int = _PREVIEW_MAX_BYTES) -> bytes:
    """读取可编辑文本原文。"""
    if not path.is_file():
        raise ValueError("请选择普通文件")
    with path.open("rb") as handle:
        raw = handle.read(max_bytes + 1)
    if b"\0" in raw:
        raise ValueError("二进制文件不支持文本编辑")
    if len(raw) > max_bytes:
        raise ValueError(f"文件超过 {format_size(max_bytes)}，暂不支持在线编辑")
    return raw


def read_raw_text(root: Path, relative: str) -> tuple[str, str]:
    raw = _editor_bytes(project_path(root, relative))
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError("文件不是有效 UTF-8，仅支持预览") from exc
    if len(set(re.findall(r"\r\n|\r|\n", text))) > 1:
        raise ValueError("文件使用混合换行符，仅支持预览")
    return text, hashlib.sha256(raw).hexdigest()


def write_raw_text(root: Path, relative: str, content: str, version: str) -> None:
    """把在线编辑内容写回磁盘文件。"""
    path = project_path(root, relative)
    if not path.is_file():
        raise ValueError("文件不存在或不是普通文件")
    if path.suffix.lower() not in EDITABLE_EXT:
        raise ValueError("该文件类型暂不支持在线编辑")
    with _EDITOR_WRITE_LOCK:
        raw = _editor_bytes(path)
        if hashlib.sha256(raw).hexdigest() != version:
            raise ValueError("磁盘文件已改变，未覆盖。请保留草稿并重新打开文件。")
        original = raw.decode("utf-8-sig")
        endings = set(re.findall(r"\r\n|\r|\n", original))
        if len(endings) > 1:
            raise ValueError("不支持编辑混合换行符文件")
        newline = next(iter(endings), os.linesep)
        normalized = content.replace("\r\n", "\n").replace("\r", "\n")
        data = normalized.replace("\n", newline).encode("utf-8-sig" if raw.startswith(codecs.BOM_UTF8) else "utf-8")
        if len(data) > _PREVIEW_MAX_BYTES:
            raise ValueError("保存内容超过在线编辑大小限制")
        if data == raw:
            return
        temporary = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
        temp_path = Path(temporary.name)
        try:
            with temporary:
                temporary.write(data)
                temporary.flush()
                os.fsync(temporary.fileno())
            os.chmod(temp_path, stat.S_IMODE(path.stat().st_mode))
            if _editor_bytes(path) != raw:
                raise ValueError("磁盘文件已改变，未覆盖")
            os.replace(temp_path, path)
        finally:
            temp_path.unlink(missing_ok=True)


def read_preview_payload(root: Path, relative: str) -> dict[str, Any]:
    """读取统一文件预览结构（兼容 Markdown / 代码 / JSON / JSONL / DOCX / 图片 / PDF / 音频）。"""
    path = project_path(root, relative)
    if not path.is_file():
        raise ValueError("请选择普通文件")
    suffix = path.suffix.lower()
    size = _safe_size(path)
    base_payload = {
        "name": path.name,
        "abs_path": str(path),
        "ext": suffix,
        "truncated": False,
        "editable": suffix in EDITABLE_EXT and size <= _PREVIEW_MAX_BYTES,
    }
    if suffix == ".docx":
        return {
            **base_payload,
            "kind": "text",
            "text": _word_text(path),
            "info": f"DOCX · {format_size(size)}",
            "editable": False,
        }
    mime = (
        _IMAGES.get(suffix)
        or _AUDIO.get(suffix)
        or ("application/pdf" if suffix == ".pdf" else None)
    )
    if mime:
        with path.open("rb") as stream:
            raw = stream.read(_MEDIA_MAX_BYTES + 1)
        if len(raw) > _MEDIA_MAX_BYTES:
            return {
                **base_payload,
                "kind": "binary",
                "text": f"文件超过 {format_size(_MEDIA_MAX_BYTES)}，请点击右上角下载查看（{format_size(size)}）",
                "info": f"{suffix[1:].upper() if suffix else 'FILE'} · {format_size(size)}",
                "editable": False,
            }
        if suffix == ".pdf" and not raw.startswith(b"%PDF-"):
            return {
                **base_payload,
                "kind": "binary",
                "text": "PDF 文件头与格式不符",
                "info": f"PDF · {format_size(size)}",
                "editable": False,
            }
        kind = "pdf" if suffix == ".pdf" else mime.split("/", 1)[0]
        return {
            **base_payload,
            "kind": kind,
            "url": f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}",
            "info": f"{suffix[1:].upper() if suffix else kind.upper()} · {format_size(size)}",
            "editable": False,
        }

    with path.open("rb") as stream:
        raw = stream.read(_PREVIEW_MAX_BYTES + 1)
    if b"\0" in raw:
        return {
            **base_payload,
            "kind": "binary",
            "text": f"二进制文件（{format_size(size)}），可点击下载后在本地打开",
            "info": f"{suffix[1:].upper() if suffix else 'BIN'} · {format_size(size)}",
            "editable": False,
        }

    truncated = len(raw) > _PREVIEW_MAX_BYTES
    text = raw[:_PREVIEW_MAX_BYTES].decode("utf-8-sig", errors="replace")
    if suffix == ".jsonl":
        lines = [line for line in text.splitlines() if line.strip()]
        pretty: list[str] = []
        for line in lines:
            try:
                pretty.append(json.dumps(json.loads(line), ensure_ascii=False, indent=2))
            except (json.JSONDecodeError, TypeError, ValueError):
                pretty.append(line)
        return {
            **base_payload,
            "kind": "text",
            "text": "\n\n".join(pretty),
            "info": f"JSONL · {len(lines)} 行 · {format_size(size)}",
            "truncated": truncated,
            "editable": size <= _PREVIEW_MAX_BYTES,
        }
    if suffix == ".json":
        try:
            text = json.dumps(json.loads(text), ensure_ascii=False, indent=2)
        except (json.JSONDecodeError, TypeError, ValueError):
            pass
    kind = "markdown" if suffix in {".md", ".markdown"} else "text"
    ext_label = suffix[1:].upper() if suffix else "TEXT"
    return {
        **base_payload,
        "kind": kind,
        "text": text,
        "info": f"{ext_label} · {format_size(size)}",
        "truncated": truncated,
    }


def preview(root: Path, relative: str) -> tuple[str, str]:
    payload = read_preview_payload(root, relative)
    if payload["kind"] in {"image", "pdf", "audio"}:
        return str(payload["kind"]), str(payload.get("url") or "")
    text = str(payload.get("text") or "")
    if payload.get("truncated"):
        text += "\n\n… 已截断"
    return str(payload["kind"]), text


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
        raise ValueError("当前目录不是 Git 仓库或无版本状态")
    return result.stdout[:128_000].decode("utf-8", errors="replace") or "没有变更"
