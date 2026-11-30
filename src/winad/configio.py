"""Safe writes for the user's config files (rules overlay, enrichment, mappings, secrets).

Every write goes to a temporary file in the same folder and is then renamed over the target,
so a crash or a full disk never leaves a half-written file. Config files keep the previous
version beside them as `<name>.bak`; the secrets file does not (a backup would be a second
plaintext copy of old keys).
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path
from typing import Any

import yaml


def write_text_atomic(
    path: Path, text: str, *, backup: bool = True, private: bool = False
) -> Path | None:
    """Write `text` to `path` atomically. Returns the backup path when one was written.

    `private`: the file is readable by the current user only (mode 600 on POSIX; on Windows
    the per-user data folder's inherited ACL already does this).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    bak: Path | None = None
    if backup and path.is_file():
        bak = path.with_name(path.name + ".bak")
        bak.write_bytes(path.read_bytes())
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        if private and os.name != "nt":
            os.chmod(tmp, 0o600)  # before any content is written
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    if private and os.name != "nt":
        os.chmod(path, 0o600)
    return bak


def dump_yaml(data: Any, header: str = "") -> str:
    """YAML text for a config file, keys in the order given, with an optional comment header."""
    body = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, default_flow_style=False)
    if header:
        lines = "".join(f"# {line}\n" if line else "#\n" for line in header.splitlines())
        return lines + body
    return body


def write_yaml_atomic(path: Path, data: Any, header: str = "") -> Path | None:
    return write_text_atomic(path, dump_yaml(data, header))


def read_yaml(path: Path) -> Any:
    """Parsed YAML, or None when the file is absent or empty. Raises ValueError on bad YAML."""
    if not path.is_file():
        return None
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as e:
        raise ValueError(f"{path}: not valid YAML ({e})") from None
