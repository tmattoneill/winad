"""winad.secrets: env > secrets.env > dev .env.local, masked status, safe writes."""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from winad import secrets
from winad.enrich.config import load_config

KEY = "sk-live-0123456789abcdef"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    for name in secrets.KNOWN:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("WINAD_TEST_KEY", raising=False)
    return tmp_path


def test_set_get_delete_round_trip(home: Path) -> None:
    assert secrets.get("SINCERA_API_KEY") is None
    secrets.set_value("SINCERA_API_KEY", f"  {KEY}\n".strip())
    assert secrets.get("SINCERA_API_KEY") == KEY
    assert secrets.lookup("SINCERA_API_KEY") == (KEY, secrets.FILE)
    text = (home / "secrets.env").read_text(encoding="utf-8")
    assert f"SINCERA_API_KEY={KEY}" in text
    assert not (home / "secrets.env.bak").exists()  # no second plaintext copy
    assert secrets.delete("SINCERA_API_KEY") is True
    assert secrets.delete("SINCERA_API_KEY") is False
    assert secrets.get("SINCERA_API_KEY") is None


def test_environment_overrides_the_file(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    secrets.set_value("ADITUDE_API_KEY", KEY)
    monkeypatch.setenv("ADITUDE_API_KEY", "from-env-value-9999")
    assert secrets.lookup("ADITUDE_API_KEY") == ("from-env-value-9999", secrets.ENV)
    (st,) = [s for s in secrets.status() if s.name == "ADITUDE_API_KEY"]
    assert st.source == "env" and st.in_file and st.last4 == "9999"


def test_dev_env_local_is_the_last_resort(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    dev = home / "repo" / ".env.local"
    dev.parent.mkdir()
    dev.write_text(
        "# comment\nexport SINCERA_API_KEY='dev-key-abcdefgh1234'\nADITUDE_API_KEY=\nJUNK\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(secrets, "dev_env_path", lambda: dev)
    assert secrets.lookup("SINCERA_API_KEY") == ("dev-key-abcdefgh1234", secrets.DEV)
    assert secrets.get("ADITUDE_API_KEY") is None  # empty value is not set
    secrets.set_value("SINCERA_API_KEY", KEY)
    assert secrets.lookup("SINCERA_API_KEY") == (KEY, secrets.FILE)


def test_dev_env_path_detects_a_source_checkout(monkeypatch: pytest.MonkeyPatch) -> None:
    # The test run itself is a source checkout: <repo>/src/winad next to pyproject.toml.
    monkeypatch.undo()  # the real dev_env_path (conftest stubs it); nothing is read here
    path = secrets.dev_env_path()
    assert path is not None and path.name == ".env.local"
    assert (path.parent / "pyproject.toml").is_file()
    assert (path.parent / "src" / "winad" / "secrets.py").is_file()


def test_status_is_masked(home: Path) -> None:
    secrets.set_value("SINCERA_API_KEY", KEY)
    secrets.set_value("WINAD_TEST_KEY", "short")
    by_name = {s.name: s.as_dict() for s in secrets.status()}
    assert list(by_name)[: len(secrets.KNOWN)] == list(secrets.KNOWN)
    assert by_name["SINCERA_API_KEY"] == {
        "name": "SINCERA_API_KEY",
        "label": "Sincera publisher API key",
        "secret": True,
        "set": True,
        "source": "file",
        "last4": "cdef",
        "in_file": True,
    }
    assert by_name["WINAD_TEST_KEY"]["last4"] is None  # too short to show any of it
    assert by_name["ADITUDE_API_KEY"]["set"] is False
    assert KEY not in repr(by_name)


@pytest.mark.parametrize("name", ["lower", "1ABC", "A-B", "", "A" * 65])
def test_bad_names_are_refused(home: Path, name: str) -> None:
    with pytest.raises(secrets.SecretError):
        secrets.set_value(name, KEY)


@pytest.mark.parametrize("value", ["", "   ", "a\nB=c", "x" * 5000])
def test_bad_values_are_refused(home: Path, value: str) -> None:
    with pytest.raises(secrets.SecretError):
        secrets.set_value("WINAD_TEST_KEY", value)
    assert not (home / "secrets.env").exists()


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_secrets_file_is_user_only(home: Path) -> None:
    secrets.set_value("WINAD_TEST_KEY", KEY)
    mode = stat.S_IMODE((home / "secrets.env").stat().st_mode)
    assert mode == 0o600


def test_enrich_api_key_reads_secrets(home: Path) -> None:
    (home / "enrichment.yaml").write_text(
        "sources:\n  s:\n    type: file\n    key_env: WINAD_TEST_KEY\n", encoding="utf-8"
    )
    (src,) = load_config(home).sources
    assert src.api_key() is None
    secrets.set_value("WINAD_TEST_KEY", KEY)
    assert src.api_key() == KEY
