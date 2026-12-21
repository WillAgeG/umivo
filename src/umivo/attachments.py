"""Budgets for user-attached images, separate from file previews and model tool output."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from typing import Any

from umivo.runtime import image_fit
from umivo.runtime.providers import image_mime

# Only the model-facing copy has a byte budget.
OUTPUT_MAX = 4_000_000
OUTPUT_MIN = 1024


def budget(cfg: dict[str, Any]) -> int:
    """A session may need a smaller copy for its model or gateway."""
    limit = cfg.get("image_max_bytes")
    return min(limit, OUTPUT_MAX) if type(limit) is int and limit > 0 else OUTPUT_MAX


def prepare_file(path: Path, limit: int) -> bytes:
    """Let the decoder seek in a large original instead of storing a second full copy."""
    with path.open("rb") as stream:
        data = stream.read(max(12, limit + 1))
        if len(data) <= limit:
            return prepare(data, limit)
        mime = image_mime(data)
        if not mime:
            raise ValueError("not a valid image")
        if limit < OUTPUT_MIN:
            raise ValueError("too large")
        stream.seek(0)
        return image_fit.fit(stream, None, limit)


def prepare(data: bytes, limit: int) -> bytes:
    """Prepare the first copy once, before it enters the draft."""
    mime = image_mime(data)
    if not mime:
        raise ValueError("not a valid image")
    if limit < OUTPUT_MIN and len(data) > limit:
        raise ValueError("too large")
    return image_fit.fit(BytesIO(data), data if len(data) <= limit else None, limit)
