from pathlib import Path

import pytest

from winad.profiles import expand_win_vars, load_profile


def test_expand_win_vars_case_insensitive() -> None:
    assert expand_win_vars(
        r"%LocalAppData%\Medal", {"LOCALAPPDATA": r"C:\Users\m\AppData\Local"}
    ) == (r"C:\Users\m\AppData\Local\Medal")


def test_unknown_variable_left_visible() -> None:
    assert expand_win_vars(r"%NOPE%\x", {}) == r"%NOPE%\x"


def test_builtin_medal_profile_loads(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    prof = load_profile("medal")
    assert prof.name == "medal"
    assert prof.exe.name == "Medal.exe"
    assert "Medal*.exe" in prof.close_first
    assert prof.ad_pages == ("medal.tv/ads/",)


def test_user_override_takes_priority(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    (tmp_path / "profiles").mkdir()
    (tmp_path / "profiles" / "medal.yaml").write_text(
        "name: medal\nexe: {path: 'C:/custom/Medal.exe'}\n", encoding="utf-8"
    )
    assert load_profile("medal").exe.path == "C:/custom/Medal.exe"


def test_unknown_profile_name(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    with pytest.raises(FileNotFoundError, match="No profile named"):
        load_profile("does-not-exist")
