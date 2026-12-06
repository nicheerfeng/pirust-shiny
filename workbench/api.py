"""Pi Rust 工作台同源只读附件路由：受限读取 ATTACHMENTS 目录内的图片，供消息流与排队条展示缩略图。"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import quote

from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from .data import IMAGE_TYPES
from .kernel import ATTACHMENTS

ATTACHMENT_ROUTE = "/pirust-api/attachment"


def attachment_url(raw_path: str) -> str:
    """将 ATTACHMENTS 目录内的已落盘图片路径转为同源安全访问 URL。"""
    text = str(raw_path or "").strip()
    if not text:
        return ""
    try:
        root = ATTACHMENTS.resolve()
        resolved = Path(text).resolve()
        if not resolved.is_relative_to(root):
            return ""
        if resolved.suffix.lower() not in IMAGE_TYPES:
            return ""
        rel = resolved.relative_to(root).as_posix()
        return f"{ATTACHMENT_ROUTE}?path={quote(rel, safe='/')}"
    except (ValueError, OSError):
        return ""


async def serve_attachment(request) -> Response:
    """只读返回 ATTACHMENTS 目录下的已校验图片字节。"""
    raw = str(request.query_params.get("path") or "").strip()
    if not raw:
        return Response("missing path", status_code=400)
    try:
        root = ATTACHMENTS.resolve()
        target = (root / raw).resolve()
    except (ValueError, OSError):
        return Response("invalid path", status_code=400)
    if not target.is_relative_to(root):
        return Response("forbidden", status_code=403)
    mime = IMAGE_TYPES.get(target.suffix.lower())
    if not mime:
        return Response("forbidden", status_code=403)
    if not target.is_file():
        return Response("not found", status_code=404)
    data = await run_in_threadpool(target.read_bytes)
    return Response(
        content=data,
        media_type=mime,
        headers={"Cache-Control": "private, max-age=3600"},
    )


def register(starlette_app) -> None:
    """挂载到宿主 Starlette 路由表前置位，避免被静态挂载遮蔽。"""
    starlette_app.add_route(ATTACHMENT_ROUTE, serve_attachment, methods=["GET"])
    starlette_app.routes.insert(0, starlette_app.routes.pop())
