import os
import stat
from pathlib import Path

import pytest

from winad.paths import data_dir

posix_only = pytest.mark.skipif(os.name == "nt", reason="Windows folders use per-user ACLs")


def mode_of(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture
def default_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """HOME in a temp folder with no WINAD_HOME: the default data folder, ~/.local/share/winad."""
    monkeypatch.delenv("WINAD_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    return tmp_path / ".local" / "share" / "winad"


@posix_only
def test_a_new_data_folder_is_private_whatever_the_umask(default_home: Path) -> None:
    old = os.umask(0o022)  # the usual macOS and Linux default
    try:
        assert data_dir() == default_home
    finally:
        os.umask(old)
    assert mode_of(default_home) == 0o700


@posix_only
def test_a_new_folder_from_winad_home_is_private(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("WINAD_HOME", str(tmp_path / "custom"))
    old = os.umask(0o022)
    try:
        folder = data_dir()
    finally:
        os.umask(old)
    assert mode_of(folder) == 0o700


@posix_only
def test_an_existing_default_folder_is_tightened(default_home: Path) -> None:
    default_home.mkdir(parents=True)
    default_home.chmod(0o755)  # what an earlier WinAd left behind
    data_dir()
    assert mode_of(default_home) == 0o700


@posix_only
def test_an_existing_winad_home_is_left_as_it_is(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """WINAD_HOME may name a folder the user shares or uses for more than WinAd."""
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o755)
    monkeypatch.setenv("WINAD_HOME", str(shared))
    data_dir()
    assert mode_of(shared) == 0o755


@posix_only
def test_a_symlinked_default_folder_is_not_followed(default_home: Path, tmp_path: Path) -> None:
    target = tmp_path / "elsewhere"
    target.mkdir()
    target.chmod(0o755)
    default_home.parent.mkdir(parents=True)
    default_home.symlink_to(target)
    data_dir()
    assert mode_of(target) == 0o755
