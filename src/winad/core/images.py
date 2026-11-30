"""Image dimensions from the first bytes of PNG, GIF, JPEG, WebP and SVG files (no dependencies)."""

from __future__ import annotations

import re
import struct

EXTENSIONS = {
    "image/png": "png",
    "image/gif": "gif",
    "image/jpeg": "jpg",
    "image/webp": "webp",
    "image/svg+xml": "svg",
    "image/avif": "avif",
}


def image_size(data: bytes) -> tuple[int, int] | None:
    """(width, height), or None if the format isn't recognised or the header is cut short."""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
            w, h = struct.unpack(">II", data[16:24])
            return w, h
        if data[:6] in (b"GIF87a", b"GIF89a"):
            w, h = struct.unpack("<HH", data[6:10])
            return w, h
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            chunk = data[12:16]
            if chunk == b"VP8X":
                w = int.from_bytes(data[24:27], "little") + 1
                h = int.from_bytes(data[27:30], "little") + 1
                return w, h
            if chunk == b"VP8 ":
                w, h = struct.unpack("<HH", data[26:30])
                return w & 0x3FFF, h & 0x3FFF
            if chunk == b"VP8L":
                bits = int.from_bytes(data[21:25], "little")
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            return None
        if data[:2] == b"\xff\xd8":
            return _jpeg_size(data)
    except (struct.error, IndexError):
        return None
    return _svg_size(data)


# SVG is read with bounded regexes over the first few KB, never an XML parser: no entity
# expansion, no external references, no cost beyond the window.
_SVG_WINDOW = 4096
_SVG_ROOT = re.compile(r"<(?:[A-Za-z_][\w.-]{0,32}:)?svg\b([^>]{0,2048})>")
_SVG_LENGTH = r"""\s*=\s*["']\s*([0-9]{1,6}(?:\.[0-9]{1,6})?)\s*(?:px)?\s*["']"""
_SVG_WIDTH = re.compile(r"(?:^|\s)width" + _SVG_LENGTH)
_SVG_HEIGHT = re.compile(r"(?:^|\s)height" + _SVG_LENGTH)
_SVG_NUM = r"(-?[0-9]{1,6}(?:\.[0-9]{1,6})?)"
_SVG_VIEWBOX = re.compile(
    r"""(?:^|\s)viewBox\s*=\s*["']\s*""" + r"[\s,]+".join([_SVG_NUM] * 4) + r"""\s*["']"""
)


def _svg_size(data: bytes) -> tuple[int, int] | None:
    """Root `width`/`height` (px or unitless), else the `viewBox` size; one of them with a
    viewBox scales the other. Percentages, ems and the like count as absent."""
    head = data[:_SVG_WINDOW].lstrip(b"\xef\xbb\xbf \t\r\n")
    if not head.startswith(b"<"):
        return None
    root = _SVG_ROOT.search(head.decode("utf-8", "ignore"))
    if root is None:
        return None
    attrs = root.group(1)
    w = _SVG_WIDTH.search(attrs)
    h = _SVG_HEIGHT.search(attrs)
    width = float(w.group(1)) if w else None
    height = float(h.group(1)) if h else None
    vb = _SVG_VIEWBOX.search(attrs)
    vw, vh = (float(vb.group(3)), float(vb.group(4))) if vb else (0.0, 0.0)
    if vw > 0 and vh > 0:
        if width and not height:
            height = width * vh / vw
        elif height and not width:
            width = height * vw / vh
        elif not width and not height:
            width, height = vw, vh
    if not width or not height:
        return None
    size = round(width), round(height)
    return size if size[0] > 0 and size[1] > 0 else None


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            i += 1
            continue
        marker = data[i + 1]
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
            i += 2
            continue
        length = struct.unpack(">H", data[i + 2 : i + 4])[0]
        # SOF0-SOF15 except DHT (C4), JPG (C8) and DAC (CC) carry the frame size
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            h, w = struct.unpack(">HH", data[i + 5 : i + 9])
            return w, h
        i += 2 + length
    return None


def extension(mime: str | None, data: bytes | None = None) -> str:
    base = (mime or "").split(";", 1)[0].strip().lower()
    if base in EXTENSIONS:
        return EXTENSIONS[base]
    if data:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return "png"
        if data[:3] == b"GIF":
            return "gif"
        if data[:2] == b"\xff\xd8":
            return "jpg"
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return "webp"
    return "bin"
