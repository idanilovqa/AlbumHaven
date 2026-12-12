"""Whether two image files show the same picture (owner 2026-12-08).

One picture is never in both artboxes, whatever file, name, size or format holds it, and a genuinely
different picture (a back cover, another title, a sticker) is never mistaken for it. The local cover
inventory stores each image's signature as it lists the folder, so Cover Look Up compares stored
values; the browser computes the same signature only for a remote preview, the one image the index
cannot have read (`album-additional-artbox.js`, which mirrors this file).

A signature is the picture as a browser shows it (EXIF orientation applied, colour profile converted to
sRGB, transparency over white), averaged over a 16x16 grid of equal areas, with the picture's shape.
Two pictures are the same when their shapes agree within 3% and no grid cell differs by more than 24
of 255 in any colour. Area averages absorb resizing, re-encoding and format changes (measured: at most
12 between a 3000 px original and its 160-480 px JPEG or WebP copies, in Pillow and in Chromium), while
any visible difference covering a 1/16 x 1/16 cell moves that cell by 40 or more: another title or a
sticker, a mirror image, or a back cover drawn on the same background.
"""

from __future__ import annotations

import base64
from io import BytesIO
import math
import os

from PIL import Image, ImageCms, ImageOps, UnidentifiedImageError

GRID = 16
_VERSION = "v1"
MAX_ASPECT_LOG_DIFFERENCE = 0.03
MAX_CELL_DIFFERENCE = 24
_SRGB = ImageCms.createProfile("sRGB")


def picture_signature(path: str | os.PathLike[str]) -> str | None:
    """`v1:<width>:<height>:<base64 16x16 RGB averages>`, or None for a file that is not a readable image."""
    try:
        with Image.open(path) as image:
            if image.format == "JPEG":
                image.draft("RGB", (GRID * 16, GRID * 16))  # decodes at 1/2..1/8 scale; the averages are unchanged
            shown = ImageOps.exif_transpose(image)
            width, height = shown.size
            if width <= 0 or height <= 0:
                return None
            pixels = _over_white(_as_srgb(shown)).resize((GRID, GRID), Image.Resampling.BOX).tobytes()
    except (OSError, ValueError, SyntaxError, UnidentifiedImageError, Image.DecompressionBombError):
        return None
    return f"{_VERSION}:{width}:{height}:{base64.b64encode(pixels).decode('ascii')}"


def _as_srgb(image: Image.Image) -> Image.Image:
    profile = image.info.get("icc_profile")
    if not profile or image.mode not in {"RGB", "RGBA", "CMYK", "L"}:
        return image
    try:
        mode = "RGBA" if image.mode == "RGBA" else "RGB"
        return ImageCms.profileToProfile(image, ImageCms.ImageCmsProfile(BytesIO(profile)), _SRGB, outputMode=mode)
    except (ImageCms.PyCMSError, OSError, ValueError):
        return image


def _over_white(image: Image.Image) -> Image.Image:
    if image.mode == "RGB":
        return image
    rgba = image.convert("RGBA")
    return Image.alpha_composite(Image.new("RGBA", rgba.size, (255, 255, 255, 255)), rgba).convert("RGB")


def _parse(signature: object) -> tuple[int, int, bytes] | None:
    try:
        version, width, height, pixels = str(signature).split(":")
        decoded = base64.b64decode(pixels, validate=True)
        if version != _VERSION or len(decoded) != GRID * GRID * 3 or int(width) <= 0 or int(height) <= 0:
            return None
        return int(width), int(height), decoded
    except (TypeError, ValueError):
        return None


def same_picture(left: object, right: object) -> bool:
    first, second = _parse(left), _parse(right)
    if first is None or second is None:
        return False
    if abs(math.log((first[0] / first[1]) / (second[0] / second[1]))) > MAX_ASPECT_LOG_DIFFERENCE:
        return False
    return all(abs(a - b) <= MAX_CELL_DIFFERENCE for a, b in zip(first[2], second[2]))
