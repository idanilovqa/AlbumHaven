from __future__ import annotations

import mimetypes
from pathlib import Path

from fastapi import Request

from music_app.services.foobar_integrations import resolve_foobar_reference_asset


def build_foobar_asset_url(asset_key: str, download: bool) -> str:
    suffix = "?download=1" if download else ""
    return f"/utilities/integrations/foobar/assets/{asset_key}{suffix}"


def resolve_foobar_asset(asset_key: str) -> tuple[dict[str, str], Path]:
    asset_definition, asset_path = resolve_foobar_reference_asset(asset_key)
    mime_type, _encoding = mimetypes.guess_type(asset_path.name)
    return {
        **asset_definition,
        "mime_type": mime_type or "text/plain",
        "filename": asset_path.name,
    }, asset_path


async def read_limited_body(request: Request, *, max_bytes: int) -> tuple[bytes, bool]:
    content_length = str(request.headers.get("content-length") or "").strip()
    if content_length:
        try:
            if int(content_length) > max_bytes:
                return b"", True
        except ValueError:
            pass

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            return b"", True
        chunks.append(chunk)
    return b"".join(chunks), False
