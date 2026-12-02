"""附件类型与内容校验（供 app.py 保存上传文件时使用）。"""

from __future__ import annotations

from pathlib import Path

from pirust_config import MAX_FILE, MAX_IMAGE

IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

FILE_TYPES = {
    ".txt", ".md", ".csv", ".tsv", ".json", ".jsonl", ".xml", ".yaml", ".yml",
    ".toml", ".pdf", ".xlsx", ".docx", ".py", ".r", ".sql", ".log",
}


def image_matches(path: Path, kind: str) -> bool:
    """按文件头判断图片内容与扩展名是否一致。"""
    with path.open("rb") as handle:
        header = handle.read(16)
    if kind == "image/png":
        return header.startswith(b"\x89PNG\r\n\x1a\n")
    if kind == "image/jpeg":
        return header.startswith(b"\xff\xd8\xff")
    if kind == "image/gif":
        return header.startswith((b"GIF87a", b"GIF89a"))
    return header[:4] == b"RIFF" and header[8:12] == b"WEBP"


def validate(path: Path, suffix: str) -> bool:
    """返回是否是图片；不合法时抛 ValueError。"""
    image_kind = IMAGE_TYPES.get(suffix)
    if not image_kind and suffix not in FILE_TYPES:
        raise ValueError(f"不支持的附件格式 {suffix or '（无扩展名）'}")
    size = path.stat().st_size
    limit = MAX_IMAGE if image_kind else MAX_FILE
    if size > limit:
        raise ValueError(f"附件超过 {limit // (1024 * 1024)} MiB 上限")
    if image_kind and not image_matches(path, image_kind):
        raise ValueError("图片内容与扩展名不符")
    return bool(image_kind)
