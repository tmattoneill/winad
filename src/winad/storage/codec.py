"""Body compression: zstd on Python 3.14+ (standard library), zlib before that.

The codec name is stored with each body so a database written on one version reads on another
(zlib is always available; zstd bodies need 3.14 to read).
"""

from __future__ import annotations

import zlib

try:  # Python 3.14+
    from compression import zstd  # pyright: ignore[reportMissingImports]
except ImportError:  # pragma: no cover - depends on the interpreter
    zstd = None

DEFAULT_CODEC = "zstd" if zstd is not None else "zlib"


def compress(data: bytes, codec: str = DEFAULT_CODEC) -> bytes:
    if codec == "zstd":
        if zstd is None:
            raise RuntimeError("zstd needs Python 3.14 or newer")
        return zstd.compress(data, level=6)
    if codec == "zlib":
        return zlib.compress(data, 6)
    if codec == "none":
        return data
    raise ValueError(f"unknown codec {codec!r}")


def decompress(data: bytes, codec: str) -> bytes:
    if codec == "zstd":
        if zstd is None:
            raise RuntimeError("this body is zstd-compressed; reading it needs Python 3.14+")
        return zstd.decompress(data)
    if codec == "zlib":
        return zlib.decompress(data)
    if codec == "none":
        return data
    raise ValueError(f"unknown codec {codec!r}")
