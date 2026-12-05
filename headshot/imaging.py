"""
Image helpers.

Uploads are never re-encoded, resized or rotated: the model APIs receive the exact
bytes the user uploaded, with the media type taken from the file extension, as in
the original stages. Pillow is only used to *read* images (a validity check on the
new /v1/runs endpoint, metadata for traces) and to draw the mock-mode stand-in.
"""

from __future__ import annotations

import hashlib
import io

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps, UnidentifiedImageError

# Same mapping (and the same image/jpeg fallback) as the original _load_image_as_base64.
MEDIA_TYPES = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "gif": "image/gif",
    "webp": "image/webp",
}
STUDIO_GREY = (223, 223, 223)  # #DFDFDF, the upper tone in the studio prompt


def media_type_for(filename: str) -> str:
    ext = filename.lower().rsplit(".", 1)[-1]
    return MEDIA_TYPES.get(ext, "image/jpeg")


def extension_of(filename: str) -> str:
    """Lower-case extension with the dot, or '' when there is none."""
    name = filename.rsplit("/", 1)[-1]
    return "." + name.rsplit(".", 1)[-1].lower() if "." in name else ""


def is_image(data: bytes) -> bool:
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.verify()
        return True
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError):
        return False


def image_size(data: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(data)) as img:
        return img.size


def describe(data: bytes, filename: str) -> dict:
    """Metadata recorded with each run (read-only)."""
    meta = {"filename": filename, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
            "media_type": media_type_for(filename)}
    try:
        with Image.open(io.BytesIO(data)) as img:
            meta.update({"width": img.size[0], "height": img.size[1], "format": img.format})
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError):
        pass
    return meta


def render_mock_headshot(
    source: bytes, *, attempt: int, label: str, size: tuple[int, int] = (1536, 1024)
) -> bytes:
    """
    Mock mode only: a free stand-in for the image model's output. It uses the
    configured native canvas, a neutral backdrop, and an explicit MOCK stamp so
    it can never be mistaken for a real result. Always a real PNG.
    """
    try:
        with Image.open(io.BytesIO(source)) as img:
            img = img.convert("RGB")
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError):
        img = Image.new("RGB", size, (200, 200, 200))
    width, height = size
    img = ImageOps.fit(img, size, method=Image.Resampling.LANCZOS, centering=(0.5, 0.2))

    backdrop = Image.new("RGB", size, STUDIO_GREY)
    mask = Image.new("L", size, 0)
    inset_x, inset_y = int(width * 0.12), int(height * 0.08)
    ImageDraw.Draw(mask).rounded_rectangle(
        (inset_x, inset_y, width - inset_x, height + inset_y), radius=inset_x, fill=255
    )
    mask = mask.filter(ImageFilter.GaussianBlur(min(width, height) // 14))
    img = Image.composite(img, backdrop, mask)

    draw = ImageDraw.Draw(img)
    text = f"MOCK · {label} · candidate {attempt}"
    font = ImageFont.load_default(size=min(width, height) // 40)
    pad = min(width, height) // 64
    box = draw.textbbox((0, 0), text, font=font)
    tw, th = box[2] - box[0], box[3] - box[1]
    x0, y0 = pad, height - th - pad * 3
    draw.rounded_rectangle((x0, y0, x0 + tw + pad * 2, y0 + th + pad * 2), radius=pad, fill=(20, 20, 20))
    draw.text((x0 + pad, y0 + pad - box[1]), text, fill=(255, 255, 255), font=font)

    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()
