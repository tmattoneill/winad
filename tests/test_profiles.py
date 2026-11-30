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


def test_builtin_chrome_profile_never_closes_chrome(monkeypatch, tmp_path: Path) -> None:
    import fnmatch

    from winad.launcher import expand_launch_args

    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    prof = load_profile("chrome")
    assert prof.exe.name == "chrome.exe"
    # Closing by name would take the user's own Chrome windows with it.
    assert not any(fnmatch.fnmatch("chrome.exe", p.lower()) for p in prof.close_first)
    assert prof.on_exit == "stop"
    assert prof.ad_pages == ()
    args = expand_launch_args(prof.launch_args)
    assert rf"--user-data-dir={tmp_path}\chrome-profile" in args


def test_medal_profile_relaunches_by_default(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    assert load_profile("medal").on_exit == "relaunch"


def test_bad_on_exit_rejected(tmp_path: Path) -> None:
    path = tmp_path / "x.yaml"
    path.write_text("name: x\non_exit: sometimes\n", encoding="utf-8")
    with pytest.raises(ValueError, match="on_exit"):
        load_profile(str(path))


def test_list_profiles_includes_builtins_and_user_additions(monkeypatch, tmp_path: Path) -> None:
    from winad.profiles import list_profiles

    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    (tmp_path / "profiles").mkdir()
    (tmp_path / "profiles" / "discord.yaml").write_text(
        "name: discord\ndisplay_name: Discord\n", encoding="utf-8"
    )
    (tmp_path / "profiles" / "broken.yaml").write_text("name: [", encoding="utf-8")
    names = [p.name for p in list_profiles()]
    assert {"medal", "chrome", "discord"} <= set(names)
    assert "broken" not in names
