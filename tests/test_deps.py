import os
import subprocess
import sys
from pathlib import Path

import pytest

from ownbox import deps, pathenv
from ownbox.manifest import Dependency, Manifest, ManifestError


def manifest_with(dependencies):
    return Manifest.from_dict(
        {"name": "t", "description": "d", "command": "t", "dependencies": dependencies}
    )


@pytest.fixture
def linux(monkeypatch):
    monkeypatch.setattr("ownbox.deps.current_platform", lambda: "linux")
    monkeypatch.setattr("ownbox.manifest.current_platform", lambda: "linux")
    monkeypatch.delenv("OWNBOX_PACKAGE_MANAGER", raising=False)
    # GitHub's Ubuntu runners ship Linuxbrew, which would otherwise be detected.
    monkeypatch.setattr("ownbox.deps.BREW_LOCATIONS", ())


def fake_which(present):
    return lambda name: f"/usr/bin/{name}" if name in present else None


# --- manifest parsing -------------------------------------------------------


def test_bare_names_and_objects_parse_and_round_trip():
    manifest = manifest_with(
        [
            "ffmpeg",
            {
                "name": "python",
                "check": "python3 -c 'import sys; assert sys.version_info >= (3, 10)'",
                "packages": {"apt": "python3", "winget": None, "brew": ["python@3.12"]},
                "platforms": ["Linux", "darwin"],
            },
        ]
    )
    ffmpeg, python = manifest.dependencies
    assert ffmpeg == Dependency("ffmpeg")
    assert python.packages == {"apt": ("python3",), "winget": None, "brew": ("python@3.12",)}
    assert python.platforms == ("linux", "darwin")
    again = Manifest.from_dict(manifest.to_dict())
    assert again.dependencies == manifest.dependencies


def test_platform_mapped_check_resolves_for_this_platform(linux):
    (dep,) = manifest_with(
        [{"name": "x", "check": {"linux": "true", "windows": "exit 1"}}]
    ).dependencies
    assert dep.check == "true"


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("ffmpeg", "must be a list"),
        ([{"name": "x", "packages": {"aptt": "x"}}], "did you mean 'apt'"),
        ([{"name": "x", "packages": {"apt": []}}], "packages.apt"),
        (["x", "x"], "listed twice"),
        ([{"name": "x", "colour": 1}], "unknown key"),
        ([{"name": "x", "platforms": ["beos"]}], "unsupported"),
        ([42], "must be a name or an object"),
    ],
)
def test_invalid_dependencies_are_rejected(value, message):
    with pytest.raises(ManifestError, match=message):
        manifest_with(value)


# --- planning ----------------------------------------------------------------


def test_satisfied_dependencies_produce_no_steps(linux, monkeypatch):
    monkeypatch.setattr("ownbox.deps.shutil.which", fake_which({"ffmpeg", "apt-get"}))
    result = deps.plan((Dependency("ffmpeg"),))
    assert result.missing == [] and result.steps == []


def test_missing_packages_install_in_one_apt_call_with_sudo(linux, monkeypatch):
    monkeypatch.setattr("ownbox.deps.shutil.which", fake_which({"apt-get", "sudo"}))
    monkeypatch.setattr("ownbox.deps.os.geteuid", lambda: 1000, raising=False)
    result = deps.plan((Dependency("ffmpeg"), Dependency("node"), Dependency("go")))
    assert result.manager.name == "apt"
    assert result.display == (
        "sudo apt-get update",
        "sudo apt-get install -y ffmpeg nodejs golang-go",
    )
    assert result.steps[-1][1] == {"DEBIAN_FRONTEND": "noninteractive"}


def test_root_needs_no_sudo(linux, monkeypatch, tmp_path):
    (tmp_path / "core.db").touch()
    monkeypatch.setattr("ownbox.deps.PACMAN_SYNC_DIR", tmp_path)
    monkeypatch.setattr("ownbox.deps.shutil.which", fake_which({"pacman"}))
    monkeypatch.setattr("ownbox.deps.os.geteuid", lambda: 0, raising=False)
    result = deps.plan((Dependency("gh"),))
    assert result.display == ("pacman -S --needed --noconfirm github-cli",)


def test_no_sudo_and_not_root_is_unresolved(linux, monkeypatch):
    monkeypatch.setattr("ownbox.deps.shutil.which", fake_which({"dnf"}))
    monkeypatch.setattr("ownbox.deps.os.geteuid", lambda: 1000, raising=False)
    result = deps.plan((Dependency("jq"),))
    assert result.unresolved and "sudo" in result.unresolved[0][1]
    with pytest.raises(RuntimeError, match="cannot install"):
        result.raise_if_unresolved("t")


def test_explicit_packages_override_and_null_means_unavailable(linux, monkeypatch):
    monkeypatch.setattr("ownbox.deps.shutil.which", fake_which({"apk"}))
    monkeypatch.setattr("ownbox.deps.os.geteuid", lambda: 0, raising=False)
    result = deps.plan(
        (
            Dependency("lib", packages={"apk": ("lib-dev", "lib-tools")}),
            Dependency("nope", packages={"apk": None}),
        )
    )
    assert result.display == ("apk add lib-dev lib-tools",)
    assert [dep.name for dep, _ in result.unresolved] == ["nope"]


def test_custom_check_decides_satisfaction(linux, monkeypatch):
    monkeypatch.setattr("ownbox.deps.shutil.which", fake_which({"brew"}))
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return subprocess.CompletedProcess(command, 0 if "ok" in command else 1)

    monkeypatch.setattr("ownbox.deps.subprocess.run", fake_run)
    result = deps.plan((Dependency("a", check="echo ok"), Dependency("b", check="false")))
    assert [dep.name for dep in result.satisfied] == ["a"]
    assert [dep.name for dep in result.missing] == ["b"]
    assert calls == ["echo ok", "false"]


def test_platform_limited_dependency_is_skipped_elsewhere(linux, monkeypatch):
    monkeypatch.setattr("ownbox.deps.shutil.which", fake_which(set()))
    result = deps.plan((Dependency("winonly", platforms=("windows",)),))
    assert result.missing == [] and result.unresolved == []


def test_windows_uses_winget_one_package_per_call(monkeypatch):
    monkeypatch.setattr("ownbox.deps.current_platform", lambda: "windows")
    monkeypatch.delenv("OWNBOX_PACKAGE_MANAGER", raising=False)
    monkeypatch.setattr("ownbox.deps.shutil.which", fake_which({"winget"}))
    result = deps.plan((Dependency("git"), Dependency("ffmpeg"), Dependency("mystery")))
    assert [step[-1] for step, _ in result.steps] == ["Git.Git", "Gyan.FFmpeg"]
    assert result.steps[0][0][:2] == ["winget", "install"]
    # winget ids are Publisher.Package: an unmapped bare name cannot be guessed.
    assert [dep.name for dep, _ in result.unresolved] == ["mystery"]


def test_python_probes_python_on_windows_and_python3_elsewhere(monkeypatch):
    monkeypatch.setattr("ownbox.deps.current_platform", lambda: "windows")
    assert deps.probe_command(Dependency("python")) == "python"
    monkeypatch.setattr("ownbox.deps.current_platform", lambda: "darwin")
    assert deps.probe_command(Dependency("python")) == "python3"


def test_macos_without_brew_bootstraps_it_first(monkeypatch):
    monkeypatch.setattr("ownbox.deps.current_platform", lambda: "darwin")
    monkeypatch.delenv("OWNBOX_PACKAGE_MANAGER", raising=False)
    monkeypatch.setattr("ownbox.deps.shutil.which", fake_which(set()))
    monkeypatch.setattr("ownbox.deps.BREW_LOCATIONS", ())
    result = deps.plan((Dependency("ffmpeg"),))
    assert "Homebrew/install" in result.display[0]
    assert result.steps[0][1] == {"NONINTERACTIVE": "1"}
    assert result.display[1] == "brew install ffmpeg"


def test_windows_without_any_manager_bootstraps_scoop(monkeypatch):
    monkeypatch.setattr("ownbox.deps.current_platform", lambda: "windows")
    monkeypatch.delenv("OWNBOX_PACKAGE_MANAGER", raising=False)
    monkeypatch.setattr("ownbox.deps.shutil.which", fake_which(set()))
    result = deps.plan((Dependency("ffmpeg"),))
    assert "get.scoop.sh" in result.display[0]
    assert result.display[1] == "scoop install ffmpeg"


def test_override_selects_manager_and_rejects_unknown(linux, monkeypatch):
    monkeypatch.setenv("OWNBOX_PACKAGE_MANAGER", "brew")
    assert deps.detect_manager().name == "brew"
    monkeypatch.setenv("OWNBOX_PACKAGE_MANAGER", "emerge")
    with pytest.raises(RuntimeError, match="emerge"):
        deps.detect_manager()


# --- applying ----------------------------------------------------------------


def test_apply_reprobes_and_fails_when_install_provided_nothing(linux, monkeypatch):
    monkeypatch.setattr("ownbox.deps.shutil.which", fake_which({"apt-get"}))
    monkeypatch.setattr("ownbox.deps.os.geteuid", lambda: 0, raising=False)
    ran = []
    monkeypatch.setattr(
        "ownbox.deps.subprocess.run",
        lambda command, **kwargs: ran.append(command) or subprocess.CompletedProcess(command, 0),
    )
    result = deps.plan((Dependency("ffmpeg"),))
    with pytest.raises(RuntimeError, match="still not satisfied: ffmpeg"):
        deps.apply(result, "t")
    assert ran[-1] == ["apt-get", "install", "-y", "ffmpeg"]


def test_apply_succeeds_once_the_package_appears(linux, monkeypatch):
    present = {"apt-get"}
    monkeypatch.setattr("ownbox.deps.shutil.which", lambda name: name if name in present else None)
    monkeypatch.setattr("ownbox.deps.os.geteuid", lambda: 0, raising=False)

    def fake_run(command, **kwargs):
        if "install" in command:
            present.add("ffmpeg")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr("ownbox.deps.subprocess.run", fake_run)
    deps.apply(deps.plan((Dependency("ffmpeg"),)), "t")


def test_apply_reports_failing_command(linux, monkeypatch):
    monkeypatch.setattr("ownbox.deps.shutil.which", fake_which({"apt-get"}))
    monkeypatch.setattr("ownbox.deps.os.geteuid", lambda: 0, raising=False)

    def fake_run(command, **kwargs):
        raise subprocess.CalledProcessError(100, command)

    monkeypatch.setattr("ownbox.deps.subprocess.run", fake_run)
    with pytest.raises(RuntimeError, match=r"exit 100\): apt-get update"):
        deps.apply(deps.plan((Dependency("ffmpeg"),)), "t")


# --- store integration ---------------------------------------------------------


def test_install_refuses_unresolvable_dependency_before_cloning(tmp_path, monkeypatch, linux):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("OWNBOX_BIN_DIR", str(tmp_path / "bin"))
    monkeypatch.setattr("ownbox.deps.shutil.which", fake_which(set()))
    cloned = []
    monkeypatch.setattr("ownbox.store._run", lambda command, **kw: cloned.append(command))
    from ownbox.store import install

    tool = Manifest.from_dict(
        {"name": "t", "description": "d", "command": "t", "dependencies": ["ffmpeg"]}, "me/t"
    )
    with pytest.raises(RuntimeError, match="no supported package manager"):
        install(tool, approve_commands=lambda commands: True)
    assert cloned == []


def test_install_shows_dependency_steps_in_the_approval(tmp_path, monkeypatch, linux):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("OWNBOX_BIN_DIR", str(tmp_path / "bin"))
    monkeypatch.setattr("ownbox.deps.shutil.which", fake_which({"apt-get"}))
    monkeypatch.setattr("ownbox.deps.os.geteuid", lambda: 0, raising=False)
    shown = []
    from ownbox.store import install

    tool = Manifest.from_dict(
        {
            "name": "t",
            "description": "d",
            "command": "t",
            "dependencies": ["ffmpeg"],
            "install": {"setup": ["make"]},
        },
        "me/t",
    )
    with pytest.raises(RuntimeError, match="not approved"):
        install(tool, approve_commands=lambda commands: shown.append(commands) and False)
    assert shown == [("apt-get update", "apt-get install -y ffmpeg", "make")]


# --- PATH ----------------------------------------------------------------------


def test_posix_path_block_is_written_once_per_startup_file(tmp_path, monkeypatch):
    monkeypatch.setattr("ownbox.pathenv.shutil.which", fake_which({"bash", "zsh", "fish"}))
    monkeypatch.delenv("ZDOTDIR", raising=False)
    (tmp_path / ".zshrc").write_text("existing\n")
    first = pathenv.ensure_posix(tmp_path / ".local/bin", home=tmp_path)
    assert {path.name for path in first} == {".profile", ".bashrc", ".zshrc", "ownbox.fish"}
    assert pathenv.ensure_posix(tmp_path / ".local/bin", home=tmp_path) == []
    zshrc = (tmp_path / ".zshrc").read_text()
    assert zshrc.startswith("existing\n") and zshrc.count(pathenv.MARKER) == 1
    assert '"$HOME/.local/bin:$PATH"' in zshrc
    fish = (tmp_path / ".config/fish/conf.d/ownbox.fish").read_text()
    assert 'fish_add_path -g "$HOME/.local/bin"' in fish


@pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX sh")
def test_posix_path_block_actually_works_in_sh(tmp_path, monkeypatch):
    monkeypatch.setattr("ownbox.pathenv.shutil.which", fake_which(set()))
    target = tmp_path / "my bin"
    pathenv.ensure_posix(target, home=tmp_path)
    profile = tmp_path / ".profile"
    out = subprocess.run(
        ["sh", "-c", f'. "{profile}"; . "{profile}"; printf %s "$PATH"'],
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert out.split(":").count(str(target)) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX shells")
def test_ensure_asks_a_fresh_shell_not_this_process(tmp_path, monkeypatch):
    monkeypatch.delenv("OWNBOX_NO_MODIFY_PATH", raising=False)
    monkeypatch.delenv("ZDOTDIR", raising=False)
    monkeypatch.setattr("ownbox.pathenv.Path.home", lambda: tmp_path)
    directory = tmp_path / "bin"
    # On PATH here, as when run from an agent or after a one-off export.
    monkeypatch.setenv("PATH", f"{directory}{os.pathsep}{os.environ['PATH']}")
    assert str(tmp_path / ".profile") in (pathenv.ensure(directory) or "")
    # Now every startup file provides it, so nothing is left to do.
    assert pathenv.ensure(directory) is None


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX shells")
def test_ensure_leaves_dotfiles_that_already_provide_it(tmp_path, monkeypatch):
    monkeypatch.setattr("ownbox.pathenv.interactive_files", lambda home: [])
    line = 'export PATH="$HOME/bin:$PATH"\n'
    (tmp_path / ".profile").write_text(line)
    assert pathenv.ensure_posix(tmp_path / "bin", home=tmp_path) == []
    assert (tmp_path / ".profile").read_text() == line


def test_ensure_honours_opt_out(tmp_path, monkeypatch):
    monkeypatch.setenv("OWNBOX_NO_MODIFY_PATH", "1")
    monkeypatch.setenv("PATH", "/usr/bin")
    assert pathenv.ensure(tmp_path / "bin") is None


# --- self-hosting ----------------------------------------------------------------


def test_adopt_self_records_entry_and_writes_direct_launcher(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("OWNBOX_BIN_DIR", str(tmp_path / "bin"))
    monkeypatch.setattr("ownbox.store.current_platform", lambda: "linux")
    revisions = iter(["aaa", "bbb"])
    monkeypatch.setattr("ownbox.store.git_revision", lambda target: next(revisions))
    from ownbox.store import adopt_self, installations

    checkout = tmp_path / "data/ownbox/tools/ownbox"
    checkout.mkdir(parents=True)
    launcher = adopt_self(checkout, "me/ownbox")
    text = launcher.read_text()
    assert "generated by ownbox" in text
    assert f"'{checkout / '.venv' / 'bin' / 'python'}' -m ownbox" in text
    assert "exec ownbox" not in text
    adopt_self(checkout, "me/ownbox")
    entry = installations()["ownbox"]
    assert entry["revision"] == "bbb" and entry["state"] == "complete"
    assert [item["revision"] for item in entry["history"]] == ["aaa"]


def test_adopt_self_refuses_foreign_launcher(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("OWNBOX_BIN_DIR", str(tmp_path / "bin"))
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin/ownbox").write_text("#!/pipx/venvs/ownbox/bin/python\n")
    monkeypatch.setattr("ownbox.store.current_platform", lambda: "linux")
    from ownbox.store import adopt_self

    with pytest.raises(RuntimeError, match="refusing to replace"):
        adopt_self(tmp_path, "me/ownbox")


def test_installing_ownbox_from_catalog_uses_the_self_launcher(tmp_path, monkeypatch):
    monkeypatch.setenv("OWNBOX_BIN_DIR", str(tmp_path / "bin"))
    monkeypatch.setattr("ownbox.store.current_platform", lambda: "linux")
    from ownbox.store import create_launchers

    manifest = Manifest.from_path(Path(__file__).resolve().parent.parent / "ownbox.yaml", "x/o")
    launchers = create_launchers(manifest, tmp_path / "co")
    assert "-m ownbox" in Path(launchers["ownbox"]).read_text()


def test_pacman_syncs_only_a_missing_database(linux, monkeypatch, tmp_path):
    monkeypatch.setattr("ownbox.deps.PACMAN_SYNC_DIR", tmp_path)
    monkeypatch.setattr("ownbox.deps.shutil.which", fake_which({"pacman"}))
    monkeypatch.setattr("ownbox.deps.os.geteuid", lambda: 0, raising=False)
    assert deps.plan((Dependency("jq"),)).display == (
        "pacman -Sy --noconfirm",
        "pacman -S --needed --noconfirm jq",
    )


# --- optional dependencies ---------------------------------------------------------


def test_optional_parse_and_round_trip():
    manifest = manifest_with([{"name": "tmux", "optional": True, "reason": "session wake"}])
    (dep,) = manifest.dependencies
    assert dep.optional and dep.reason == "session wake"
    assert Manifest.from_dict(manifest.to_dict()).dependencies == manifest.dependencies
    with pytest.raises(ManifestError, match="true or false"):
        manifest_with([{"name": "x", "optional": "yes"}])


def test_plan_ignores_unchosen_optional(linux, monkeypatch):
    monkeypatch.setattr("ownbox.deps.shutil.which", fake_which({"apk"}))
    monkeypatch.setattr("ownbox.deps.os.geteuid", lambda: 0, raising=False)
    deps_ = (Dependency("jq"), Dependency("tmux", optional=True))
    assert deps.plan(deps_).display == ("apk add jq",)
    assert deps.plan(deps_, frozenset({"tmux"})).display == ("apk add jq tmux",)


@pytest.fixture
def optional_env(tmp_path, monkeypatch, linux):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("OWNBOX_BIN_DIR", str(tmp_path / "bin"))
    present = {"apk"}
    monkeypatch.setattr("ownbox.deps.shutil.which", lambda n: n if n in present else None)
    monkeypatch.setattr("ownbox.deps.os.geteuid", lambda: 0, raising=False)
    installed = []

    def fake_dep_run(command, **kwargs):
        if command[:2] == ["apk", "add"]:
            installed.append(command[2:])
            present.update(command[2:])
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr("ownbox.deps.subprocess.run", fake_dep_run)

    def fake_store_run(command, **kwargs):
        if command[:2] == ["git", "clone"]:
            Path(command[-1]).mkdir(parents=True)
        return subprocess.CompletedProcess(command, 0, stdout="abc\n", stderr="")

    monkeypatch.setattr("ownbox.store._run", fake_store_run)
    return installed, present


def optional_tool(*extra):
    return Manifest.from_dict(
        {
            "name": "t",
            "description": "d",
            "command": "t",
            "dependencies": [
                {"name": "tmux", "optional": True, "reason": "session wake"},
                {"name": "jq", "optional": True},
                *extra,
            ],
        },
        "me/t",
    )


def test_install_asks_about_optional_and_remembers(optional_env):
    installed, _ = optional_env
    from ownbox.store import install, installations

    asked = []
    install(optional_tool(), choose_optional=lambda c: asked.append([d.name for d in c]) or {"tmux"})
    assert asked == [["tmux", "jq"]]
    assert installed == [["tmux"]]
    assert installations()["t"]["optional"] == {"tmux": True, "jq": False}


def test_non_interactive_install_skips_optional_without_recording(optional_env, capsys):
    installed, _ = optional_env
    from ownbox.store import install, installations

    install(optional_tool(), choose_optional=lambda c: None)
    assert installed == []
    assert "optional" not in installations()["t"]
    assert "ownbox deps t --install --optional" in capsys.readouterr().err


def test_update_asks_only_about_new_optional_and_restores_accepted(optional_env, monkeypatch):
    installed, present = optional_env
    from ownbox import store

    store.install(optional_tool(), choose_optional=lambda c: {"tmux"})
    present.discard("tmux")  # accepted earlier, gone now: reinstalled silently
    monkeypatch.setattr(
        store,
        "_read_incoming_manifest",
        lambda target, repo: optional_tool({"name": "rg", "optional": True}),
    )
    asked = []
    store.update("t", force=True, choose_optional=lambda c: asked.append([d.name for d in c]) or set())
    assert asked == [["rg"]]
    assert installed[-1] == ["tmux"]
    assert store.installations()["t"]["optional"] == {"tmux": True, "jq": False, "rg": False}


def test_unavailable_optional_warns_instead_of_failing(optional_env, capsys):
    from ownbox.store import install, installations

    tool = optional_tool({"name": "special", "optional": True, "packages": {"apk": None}})
    install(tool, choose_optional=lambda c: {"special"})
    assert installations()["t"]["state"] == "complete"
    assert "skipping optional special" in capsys.readouterr().err
