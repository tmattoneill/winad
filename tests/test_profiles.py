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
    prof = load_profile("chrome", os_name="windows")
    assert prof.exe.name == "chrome.exe"
    # Closing by name would take the user's own Chrome windows with it.
    assert not any(fnmatch.fnmatch("chrome.exe", p.lower()) for p in prof.close_first)
    assert prof.on_exit == "stop"
    assert prof.ad_pages == ()
    args = expand_launch_args(prof.launch_args)
    assert f"--user-data-dir={tmp_path}/chrome-profile" in args


def test_builtin_chrome_profile_on_macos(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    prof = load_profile("chrome", os_name="macos")
    assert prof.exe.path == "/Applications/Google Chrome.app"
    assert prof.exe.root == ""  # the Windows exe block is replaced, not merged
    assert prof.close_first == ()
    assert prof.on_exit == "stop"


def test_os_section_replaces_keys_only_on_that_os(tmp_path: Path) -> None:
    path = tmp_path / "app.yaml"
    path.write_text(
        "name: app\n"
        "exe: {root: 'C:/App', name: App.exe}\n"
        "close_first: ['App*.exe']\n"
        "macos:\n"
        "  exe: {path: /Applications/App.app}\n"
        "  close_first: ['App', 'App Helper*']\n",
        encoding="utf-8",
    )
    windows = load_profile(str(path), os_name="windows")
    assert windows.exe.name == "App.exe"
    assert windows.close_first == ("App*.exe",)
    mac = load_profile(str(path), os_name="macos")
    assert mac.exe.path == "/Applications/App.app"
    assert mac.exe.name == ""
    assert mac.close_first == ("App", "App Helper*")
    assert load_profile(str(path), os_name="linux").exe.name == "App.exe"


def test_os_section_must_be_a_mapping(tmp_path: Path) -> None:
    path = tmp_path / "app.yaml"
    path.write_text("name: app\nmacos: [oops]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="macos section"):
        load_profile(str(path), os_name="macos")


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


def test_list_profiles_skips_files_that_are_not_profiles_and_says_so(
    monkeypatch, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    from winad.profiles import list_profiles

    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    folder = tmp_path / "profiles"
    folder.mkdir()
    (folder / "good.yaml").write_text("name: good\n", encoding="utf-8")
    (folder / "as_list.yaml").write_text("- name: x\n", encoding="utf-8")
    (folder / "as_text.yaml").write_text("just words\n", encoding="utf-8")
    (folder / "bad_exe.yaml").write_text("name: bad_exe\nexe: 5\n", encoding="utf-8")
    (folder / "bad_args.yaml").write_text("name: bad_args\nclose_first: 5\n", encoding="utf-8")
    (folder / "broken.yaml").write_text("name: [", encoding="utf-8")
    with caplog.at_level("WARNING", logger="winad.profiles"):
        names = [p.name for p in list_profiles()]
    assert "good" in names and "medal" in names
    for skipped in ("as_list", "as_text", "bad_exe", "bad_args", "broken"):
        assert skipped not in names
        assert any(skipped in record.getMessage() for record in caplog.records), skipped


def test_a_profile_file_that_is_not_a_mapping_says_what_is_wrong(tmp_path: Path) -> None:
    path = tmp_path / "x.yaml"
    path.write_text("- a\n- b\n", encoding="utf-8")
    with pytest.raises(ValueError, match="mapping"):
        load_profile(str(path))
