from dataclasses import replace
from pathlib import Path

import pytest

from winad.launcher import LaunchError, close_processes, find_processes, resolve_exe
from winad.profiles import ExeSpec, Profile, load_profile


def make_profile(root: Path, **exe_overrides) -> Profile:
    spec = {"root": str(root), "name": "Medal.exe", "version_dirs": "app-*", **exe_overrides}
    return Profile(
        name="medal", display_name="Medal", exe=ExeSpec(**spec), close_first=("medal*.exe",)
    )


def touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    return path


def test_picks_highest_version_numerically(tmp_path: Path) -> None:
    touch(tmp_path / "app-1.9.5" / "Medal.exe")
    newest = touch(tmp_path / "app-1.10.0" / "Medal.exe")
    touch(tmp_path / "Update.exe")
    assert resolve_exe(make_profile(tmp_path)) == newest


def test_skips_version_folder_without_exe(tmp_path: Path) -> None:
    (tmp_path / "app-2.0.0").mkdir()  # half-installed update
    good = touch(tmp_path / "app-1.0.0" / "Medal.exe")
    assert resolve_exe(make_profile(tmp_path)) == good


def test_falls_back_to_exe_in_root(tmp_path: Path) -> None:
    exe = touch(tmp_path / "Medal.exe")
    assert resolve_exe(make_profile(tmp_path)) == exe


def test_explicit_path_wins(tmp_path: Path) -> None:
    touch(tmp_path / "app-9.0.0" / "Medal.exe")
    explicit = touch(tmp_path / "custom" / "Medal.exe")
    assert resolve_exe(make_profile(tmp_path, path=str(explicit))) == explicit


def test_windows_variables_in_root(tmp_path: Path) -> None:
    exe = touch(tmp_path / "Medal" / "app-1.0.0" / "Medal.exe")
    profile = make_profile(Path("%LOCALAPPDATA%") / "Medal")
    assert resolve_exe(profile, env={"LOCALAPPDATA": str(tmp_path)}) == exe


def test_chrome_is_found_in_any_usual_folder(tmp_path: Path) -> None:
    profile = load_profile("chrome", "windows")
    assert len(profile.exe.other_roots) == 2
    roots = (tmp_path / "pf", tmp_path / "x86")
    spec = ExeSpec(root=str(roots[0]), name="chrome.exe", other_roots=(str(roots[1]),))
    found = replace(profile, exe=spec)
    roots[0].mkdir()  # left behind by an old install, without chrome.exe
    exe = touch(roots[1] / "chrome.exe")
    assert resolve_exe(found) == exe
    first = touch(roots[0] / "chrome.exe")
    assert resolve_exe(found) == first


def test_missing_root_explains_itself(tmp_path: Path) -> None:
    with pytest.raises(LaunchError, match="folder not found"):
        resolve_exe(make_profile(tmp_path / "nope"))


def test_missing_exe_explains_itself(tmp_path: Path) -> None:
    (tmp_path / "app-1.0.0").mkdir()
    with pytest.raises(LaunchError, match="Could not find Medal.exe"):
        resolve_exe(make_profile(tmp_path))


class FakeProc:
    def __init__(self, pid: int, name: str, stubborn: bool = False):
        self.info = {"pid": pid, "name": name}
        self.stubborn = stubborn
        self.terminated = False
        self.killed = False

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True


def fake_iter(procs):
    return lambda attrs: iter(procs)


def test_find_processes_matches_globs_case_insensitively() -> None:
    procs = [FakeProc(1, "Medal.exe"), FakeProc(2, "MedalEncoder.exe"), FakeProc(3, "steam.exe")]
    found = find_processes(["medal*.exe"], fake_iter(procs))
    assert [p.info["pid"] for p in found] == [1, 2]


def test_close_terminates_then_kills_stragglers() -> None:
    polite = FakeProc(1, "Medal.exe")
    stubborn = FakeProc(2, "MedalHelper.exe", stubborn=True)
    calls = []

    def wait_procs(procs, timeout):
        calls.append(timeout)
        alive = [p for p in procs if p.stubborn and not p.killed]
        gone = [p for p in procs if p not in alive]
        return gone, alive

    closed = close_processes(["medal*.exe"], 5.0, fake_iter([polite, stubborn]), wait_procs)
    assert closed == [(1, "Medal.exe"), (2, "MedalHelper.exe")]
    assert polite.terminated and not polite.killed
    assert stubborn.terminated and stubborn.killed
    assert calls == [5.0, 3]


def test_close_with_nothing_running() -> None:
    assert (
        close_processes(
            ["medal*.exe"],
            5.0,
            fake_iter([FakeProc(3, "steam.exe")]),
            lambda procs, timeout: ([], []),
        )
        == []
    )


def test_wait_for_devtools_returns_once_port_answers() -> None:
    import asyncio
    import urllib.error

    from winad.launcher import wait_for_devtools

    answers = iter(
        [
            urllib.error.URLError("refused"),
            {"Browser": "Chrome/130", "webSocketDebuggerUrl": "ws://x"},
        ]
    )

    def fetch(port):
        item = next(answers)
        if isinstance(item, Exception):
            raise item
        return item

    info = asyncio.run(wait_for_devtools(9222, timeout=5, fetch=fetch))
    assert info["webSocketDebuggerUrl"] == "ws://x"


def test_wait_for_devtools_times_out_with_explanation() -> None:
    import asyncio
    import urllib.error

    from winad.launcher import wait_for_devtools

    class ExitedProc:
        returncode = 0

        def poll(self):
            return 0

    def fetch(port):
        raise urllib.error.URLError("refused")

    with pytest.raises(LaunchError, match="exited early"):
        asyncio.run(wait_for_devtools(9222, timeout=0.6, proc=ExitedProc(), fetch=fetch))  # type: ignore[arg-type]


def test_prefers_velopack_current_folder(tmp_path: Path) -> None:
    touch(tmp_path / "Medal.exe")  # the root stub
    touch(tmp_path / "app-1.0.0" / "Medal.exe")
    current = touch(tmp_path / "current" / "Medal.exe")
    assert resolve_exe(make_profile(tmp_path)) == current


def test_app_version_from_newest_package(tmp_path: Path) -> None:
    from winad.launcher import app_version

    exe = touch(tmp_path / "current" / "Medal.exe")
    touch(tmp_path / "packages" / "Medal-2648.9.1-full.nupkg")
    touch(tmp_path / "packages" / "Medal-2648.669.1-full.nupkg")
    touch(tmp_path / "packages" / "Medal-2648.700.0-delta.nupkg")
    assert app_version(exe) == "2648.669.1"
    assert app_version(touch(tmp_path / "squirrel" / "app-4.2.0" / "Medal.exe")) == "4.2.0"
    assert app_version(touch(tmp_path / "elsewhere" / "plain" / "Medal.exe")) is None


def test_wait_for_exit() -> None:
    import asyncio

    from winad.launcher import wait_for_exit

    running = [FakeProc(1, "Update.exe")]

    def process_iter(attrs):
        return iter(list(running))

    async def scenario():
        waiter = asyncio.create_task(
            wait_for_exit(["update.exe"], timeout=2.0, process_iter=process_iter, poll=0.01)
        )
        await asyncio.sleep(0.05)
        assert not waiter.done()
        running.clear()
        return await waiter

    assert asyncio.run(scenario()) is True
    assert asyncio.run(wait_for_exit([], timeout=0.1)) is True


def test_launch_args_expand_winad_home(monkeypatch, tmp_path: Path) -> None:
    from winad.launcher import expand_launch_args

    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    assert expand_launch_args(
        [r"--user-data-dir=%WINAD_HOME%\p", r"%LOCALAPPDATA%\x", "--plain"],
        {"LOCALAPPDATA": r"C:\L"},
    ) == [rf"--user-data-dir={tmp_path}\p", r"C:\L\x", "--plain"]


def make_bundle(parent: Path, name: str, version: str | None = "1.2.3") -> Path:
    """A minimal macOS .app bundle: Info.plist plus the binary it names."""
    import plistlib

    app = parent / f"{name}.app"
    info: dict[str, str] = {"CFBundleExecutable": name}
    if version:
        info["CFBundleShortVersionString"] = version
    (app / "Contents").mkdir(parents=True)
    (app / "Contents" / "Info.plist").write_bytes(plistlib.dumps(info))
    touch(app / "Contents" / "MacOS" / name)
    return app


def test_explicit_path_may_name_a_mac_bundle(tmp_path: Path) -> None:
    app = make_bundle(tmp_path, "Google Chrome")
    profile = make_profile(tmp_path / "unused", path=str(app))
    assert resolve_exe(profile) == app / "Contents" / "MacOS" / "Google Chrome"


def test_root_and_name_may_name_a_mac_bundle(tmp_path: Path) -> None:
    app = make_bundle(tmp_path, "Discord")
    profile = make_profile(tmp_path, name="Discord.app")
    assert resolve_exe(profile) == app / "Contents" / "MacOS" / "Discord"


def test_bundle_without_its_binary_is_not_found(tmp_path: Path) -> None:
    app = make_bundle(tmp_path, "Broken")
    (app / "Contents" / "MacOS" / "Broken").unlink()
    with pytest.raises(LaunchError, match="does not exist"):
        resolve_exe(make_profile(tmp_path, path=str(app)))


def test_app_version_from_mac_bundle(tmp_path: Path) -> None:
    from winad.launcher import app_version

    app = make_bundle(tmp_path, "Google Chrome", version="131.0.6778.86")
    assert app_version(app / "Contents" / "MacOS" / "Google Chrome") == "131.0.6778.86"
    bare = make_bundle(tmp_path / "bare", "Bare", version=None)
    assert app_version(bare / "Contents" / "MacOS" / "Bare") is None


def test_launch_detaches_from_our_terminal(monkeypatch, tmp_path: Path) -> None:
    import os
    import subprocess

    from winad import launcher

    seen: dict = {}

    def fake_popen(args, **kwargs):
        seen["args"], seen["kwargs"] = args, kwargs
        return "proc"

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    exe = touch(tmp_path / "App")
    assert launcher.launch(exe, 9222, ["--x"]) == "proc"
    assert seen["args"] == [str(exe), "--remote-debugging-port=9222", "--x"]
    # Ctrl+C in our terminal must not reach the app: a new session on POSIX.
    assert seen["kwargs"]["start_new_session"] is (os.name != "nt")


def test_launch_env_drops_winad_secrets_and_keeps_what_the_app_needs(
    monkeypatch, tmp_path: Path
) -> None:
    from winad import launcher, secrets

    monkeypatch.setenv("WINAD_HOME", str(tmp_path))
    secrets.set_value("STORED_IN_ADMIN_KEY", "a-long-secret-value")  # saved in secrets.env
    environ = {
        "ADITUDE_API_KEY": "k1",
        "ADITUDE_API_ENDPOINT": "https://insights.example",
        "SINCERA_API_KEY": "k2",
        "STORED_IN_ADMIN_KEY": "k3",
        "WINAD_UI_TOKEN": "t",
        "WINAD_HOME": str(tmp_path),
        "PATH": "/usr/bin",
        "HOME": "/home/matt",
        "LOCALAPPDATA": r"C:\Users\matt\AppData\Local",
        "HTTPS_PROXY": "http://proxy.example:3128",  # the app may need the user's proxy
        "GITHUB_TOKEN": "not-winads",  # not WinAd's, so not WinAd's to take away
        # The Advisor's keys are WinAd's (secrets.KNOWN): the app never gets them.
        "ANTHROPIC_API_KEY": "k4",
        "OPENAI_API_KEY": "k5",
    }
    env = launcher.launch_env(environ)
    assert env == {
        "PATH": "/usr/bin",
        "HOME": "/home/matt",
        "LOCALAPPDATA": r"C:\Users\matt\AppData\Local",
        "HTTPS_PROXY": "http://proxy.example:3128",
        "GITHUB_TOKEN": "not-winads",
    }
    assert "ADITUDE_API_KEY" in environ  # the caller's environment is left alone


def test_launched_app_gets_the_cleaned_environment(monkeypatch, tmp_path: Path) -> None:
    import subprocess

    from winad import launcher

    seen: dict = {}

    def fake_popen(args, **kwargs):
        seen.update(kwargs)
        return "proc"

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    monkeypatch.setenv("SINCERA_API_KEY", "k")
    monkeypatch.setenv("PATH", "/usr/bin")
    launcher.launch(touch(tmp_path / "App"), 9222)
    assert "SINCERA_API_KEY" not in seen["env"] and seen["env"]["PATH"] == "/usr/bin"


def test_port_owner_must_be_the_launched_app(monkeypatch) -> None:
    from winad import launcher
    from winad.launcher import PortOwner, check_port_owner

    def owned_by(owner: PortOwner | None) -> None:
        monkeypatch.setattr(launcher, "port_owner", lambda port: owner)

    chrome = Path("chrome.exe")
    owned_by(PortOwner(1, "Medal.exe", started=100.0))  # left running since yesterday
    with pytest.raises(LaunchError, match="belongs to Medal.exe"):
        check_port_owner(9222, chrome, launched_at=5000.0)
    for fine in (
        PortOwner(2, "Chrome.exe", started=100.0),  # same program
        PortOwner(3, "Other.exe", started=5001.0),  # started by our launch (a launcher stub)
        None,  # can't tell (macOS)
    ):
        owned_by(fine)
        assert check_port_owner(9222, chrome, launched_at=5000.0) == fine
