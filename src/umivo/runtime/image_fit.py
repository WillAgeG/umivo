"""Model-facing raster copies for user attachments and local transcript references."""
from __future__ import annotations

from io import BytesIO
from typing import BinaryIO

OPTIMIZE_ABOVE = 400_000


def fit(stream: BinaryIO, original: bytes | None, limit: int) -> bytes:
    """Prefer original pixels. Only a transport limit can force a smaller raster than 4K."""
    # PNG stores the dimensions in the fixed IHDR header. Skip decoding small screenshots.
    if original is not None and len(original) <= OPTIMIZE_ABOVE and original.startswith(b"\x89PNG\r\n\x1a\n"):
        if max(int.from_bytes(original[n:n + 4], "big") for n in (16, 20)) <= 3840:
            return original
    from PIL import Image, ImageOps

    try:
        with Image.open(stream, formats=("PNG", "JPEG", "GIF", "WEBP")) as source:
            short, long = sorted(source.size)
            edge = 4096 if long * 2160 == short * 4096 else 3840  # DCI or UHD, either orientation
            if long <= edge and original is not None and (
                len(original) <= OPTIMIZE_ABOVE or getattr(source, "is_animated", False)
            ):
                return original
            if long > edge:
                original = None
                source.thumbnail((edge, edge), Image.Resampling.LANCZOS)
            image = ImageOps.exif_transpose(source)
            alpha = image.has_transparency_data
            image = image.convert("RGBA" if alpha else "RGB")
            if source.format != "JPEG":
                out = BytesIO()
                image.save(out, "PNG")
                if out.tell() <= limit:
                    return original if original is not None and len(original) <= out.tell() else out.getvalue()
                if original is not None:
                    return original
            transparent = alpha and image.getextrema()[3][0] < 255
            if alpha and not transparent:
                image = image.convert("RGB")
            # Reduce encoding quality before sacrificing pixels. Always scale from the best available image.
            candidate = image
            for attempt in range(8):
                for quality in ((92, 87, 80, 72, 62, 55) if not attempt else (80, 72, 62)):
                    out = BytesIO()
                    candidate.save(out, "WEBP" if transparent else "JPEG", quality=quality)
                    if original is not None and out.tell() > len(original) * 0.9:
                        return original  # re-encoding a photo for a marginal saving is rarely worthwhile
                    if out.tell() <= limit:
                        return out.getvalue()
                scale = min(0.9, (limit / out.tell()) ** 0.5 * 0.96)
                size = tuple(max(1, round(n * scale)) for n in candidate.size)
                candidate = image.resize(size, Image.Resampling.LANCZOS)
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("could not read this image") from exc
    raise ValueError("too large after resizing")
