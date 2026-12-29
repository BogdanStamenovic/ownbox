import json
import os
import shutil
import subprocess
import sys

import pytest

from ownbox import complete, completion, store
from ownbox.complete import FILES, split_line, walk

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="needs a POSIX shell")

ARGPARSE_TOOL = """\
import argparse, pathlib, sys
pre = argparse.ArgumentParser(add_help=False)
pre.add_argument("--profile")
pre.parse_known_args()
parser = argparse.ArgumentParser(prog="t")
parser.add_argument("--profile", help="100%% of it")
parser.add_argument("--secret", help=argparse.SUPPRESS)
sub = parser.add_subparsers()
add = sub.add_parser("add", aliases=["a"], help="add a thing")
add.add_argument("--kind", choices=["red", "blue"], help="which (default: %(default)s)")
add.add_argument("-v", action="count")
add.add_argument("--count", type=int)
add.add_argument("file", type=pathlib.Path)
parser.parse_args()
pathlib.Path("RAN").touch()
"""


def spec_for(tmp_path, source, command=None, name="t"):
    (tmp_path / "tool.py").write_text(source)
    return completion.build_spec(name, command or f'"{sys.executable}" tool.py', tmp_path)


def names(found):
    return [value for value, _ in found]


def test_argparse_tree_is_read_without_running_the_tool(tmp_path):
    spec = spec_for(tmp_path, ARGPARSE_TOOL)
    assert spec["source"] == "argparse"
    assert not (tmp_path / "RAN").exists()
    root = spec["root"]
    assert walk(root, [], "") == [("add", "add a thing"), ("a", "add a thing")]
    assert ("--profile", "100% of it") in walk(root, [], "-")
    assert "--secret" not in names(walk(root, [], "-"))
    assert names(walk(root, ["--profile", "x", "add", "--kind"], "")) == ["red", "blue"]
    assert names(walk(root, ["a"], "--kind=")) == ["--kind=red", "--kind=blue"]
    assert walk(root, ["add", "--count"], "") == []
    assert walk(root, ["add", "--kind", "red"], "") == [FILES]
    # Used options are not offered twice, unless repeating them means something.
    left = names(walk(root, ["add", "-v", "--kind", "red"], "-"))
    assert "-v" in left and "--kind" not in left


def test_fixed_arguments_in_the_entry_command_select_the_subparser(tmp_path):
    spec = spec_for(tmp_path, ARGPARSE_TOOL, f'"{sys.executable}" tool.py add')
    assert spec["prefix"] == ["add"]


def test_a_python_program_that_never_parses_arguments_is_not_started(tmp_path):
    spec = spec_for(tmp_path, "import pathlib\npathlib.Path('RAN').touch()\n")
    assert spec["source"] == "none"
    assert not (tmp_path / "RAN").exists()


@posix_only
def test_a_script_that_ignores_help_is_read_not_run(tmp_path):
    script = tmp_path / "ctl"
    script.write_text(
        "#!/bin/sh\n"
        "# ctl: control it\n"
        "#   ctl up [--fast]    start it\n"
        "#   ctl gone           no longer exists\n"
        "touch RAN\n"
        'case "$1" in\n'
        "  up) case $2 in inner) ;; esac ;;\n"
        "  down|stop) ;;\n"
        "  *) exit 2 ;;\n"
        "esac\n"
    )
    script.chmod(0o755)
    spec = completion.build_spec("ctl", "./ctl", tmp_path)
    assert spec["source"] == "script"
    assert not (tmp_path / "RAN").exists()
    assert walk(spec["root"], [], "") == [("up", "start it"), ("down", ""), ("stop", "")]
    assert names(walk(spec["root"], ["up"], "-")) == ["--fast"]


@posix_only
def test_a_hanging_help_is_killed_with_its_children(tmp_path, monkeypatch):
    monkeypatch.setattr(completion, "PROBE_TIMEOUT", 0.5)
    script = tmp_path / "slow"
    script.write_text("#!/bin/sh\n# --help\nsleep 60 & echo $! > pid; wait\n")
    script.chmod(0o755)
    assert completion.build_spec("slow", "./slow", tmp_path)["source"] == "none"
    pid = int((tmp_path / "pid").read_text())
    state = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, check=False
    ).stdout.strip()
    assert state == "" or state.startswith("Z")


def test_sudo_is_dropped_so_no_password_is_ever_asked():
    assert completion._without_sudo("sudo /opt/x/bin/x --env-file E") == "/opt/x/bin/x --env-file E"
    assert completion._without_sudo("sudo -u me x") is None
    assert completion._without_sudo("bin/x") == "bin/x"


HELP = """\
gpu - share a gpu

usage:
  gpu serve                 run the broker
  gpu run [opts] -- CMD...  run CMD
      --mib N        estimate
      --cpu-ok       run anyway
  gpu lease renew|release LEASE
  gpu lease acquire --name X
  gpu on | off
notes that wrap onto
         gpu wrongly indented

flags:
  -c, --config PATH   the config
  --all, --json       two options
"""


def test_free_form_help_becomes_a_tree():
    root = completion.parse_help(HELP, {"gpu"})
    assert names(walk(root, [], "")) == ["serve", "run", "lease", "on", "off"]
    assert names(walk(root, ["lease"], "")) == ["renew", "release", "acquire"]
    assert names(walk(root, ["lease", "acquire"], "-")) == ["--name"]
    assert names(walk(root, ["run"], "-")) == ["--mib", "--cpu-ok"]
    assert names(walk(root, [], "-")) == ["-c", "--config", "--all", "--json"]
    assert names(walk(root, ["--all"], "-")) == ["-c", "--config", "--json"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("usage: t [status|logs [N]|calibrate [--json]]", ["status", "logs", "calibrate"]),
        ("  t profiles list|rm   manage", ["profiles"]),
        ("Usage: t FILE\n       t limits\n", ["limits", ":files"]),
        ("t runs things\n\nCommands:\n  build   Build it\n  test    Test it\n", ["build", "test"]),
        ("usage: t [-h] {a,b} ...\n\npositional arguments:\n  {a,b}\n    a    does a\n", ["a", "b"]),
        ("nothing useful here", None),
    ],
)
def test_help_shapes(text, expected):
    root = completion.parse_help(text, {"t"})
    assert (names(walk(root, [], "")) if root else None) == expected


@pytest.fixture
def shelf(tmp_path, monkeypatch):
    """One installed argparse tool, `t`, with its spec and shell scripts built."""
    monkeypatch.setattr(store, "data_home", lambda: tmp_path / "xdg/ownbox")
    monkeypatch.setattr(completion, "data_home", lambda: tmp_path / "xdg/ownbox")
    monkeypatch.delenv("OWNBOX_NO_COMPLETION")
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "tool.py").write_text(ARGPARSE_TOOL)
    manifest = {"name": "t", "description": "d", "command": f'"{sys.executable}" tool.py'}
    (checkout / "ownbox.yaml").write_text(json.dumps(manifest))
    entry = {"repo": "me/t", "path": str(checkout), "launchers": {"t": str(tmp_path / "t")}}
    store.save_installations({"t": entry})
    completion.sync("t")
    return tmp_path


def test_launcher_verbs_win_over_the_tools_own(shelf):
    found = dict(complete.complete(["t", ""]))
    assert found["add"] == "add a thing"
    assert found["uninstall"].startswith("ownbox:")
    assert names(complete.complete(["/x/t", "uninstall", ""])) == ["-y", "--yes"]
    assert names(complete.complete(["t", "--", "add", "--kind", ""])) == ["red", "blue"]


def test_ownbox_completes_installed_tools_and_runs_them(shelf):
    assert names(complete.complete(["ownbox", "update", ""])) == ["t"]
    assert names(complete.complete(["ownbox", "run", "t", "add", "--kind", ""])) == ["red", "blue"]
    assert names(complete.complete(["ownbox", "t", "add", "--kind", ""])) == ["red", "blue"]
    assert complete.complete(["ownbox", "nope", ""]) == []


def test_removing_a_tool_removes_its_completion(shelf):
    assert complete.spec_path("t").exists()
    store.commit_installation("t", None)
    completion.sync(None)
    assert not complete.spec_path("t").exists()


def test_opting_out_does_not_fail_the_self_update(monkeypatch, tmp_path):
    from ownbox import cli

    monkeypatch.setattr(store, "data_home", lambda: tmp_path)
    monkeypatch.setattr(completion, "data_home", lambda: tmp_path)
    monkeypatch.setenv("OWNBOX_NO_MODIFY_PATH", "1")
    assert cli.main(["completions", "--refresh"]) == 0  # conftest sets OWNBOX_NO_COMPLETION
    assert not (tmp_path / "completions").exists()


def test_self_update_leaves_the_scripts_to_the_new_version(shelf):
    script = completion.script_path("bash" if sys.platform != "win32" else "powershell")
    script.write_text("written by the new version")
    store._sync_shells(store.SELF_NAME)
    assert script.read_text() == "written by the new version"
    store._sync_shells("t")
    assert script.read_text() != "written by the new version"


def test_a_broken_probe_never_fails_an_install(shelf, monkeypatch, capsys):
    def boom(*_):
        raise IndexError("bug")

    monkeypatch.setattr(completion, "build_spec", boom)
    completion.sync("t")
    assert "no tab completion for t" in capsys.readouterr().err


@posix_only
def test_hooks_are_added_once_and_only_when_allowed(shelf, monkeypatch):
    home = shelf / "home"
    home.mkdir()
    (home / ".bashrc").write_text("last line without newline")
    monkeypatch.delenv("OWNBOX_NO_MODIFY_PATH", raising=False)
    assert home / ".bashrc" in completion.ensure_hooks(home)
    assert completion.ensure_hooks(home) == []
    text = (home / ".bashrc").read_text()
    assert text.startswith("last line without newline\n") and text.count(completion.MARKER) == 1
    (home / ".bashrc").write_text("")
    monkeypatch.setenv("OWNBOX_NO_MODIFY_PATH", "1")
    assert completion.ensure_hooks(home) == []


@posix_only
@pytest.mark.parametrize("shell", ["bash", "zsh", "fish"])
def test_generated_scripts_parse(shelf, shell):
    if not shutil.which(shell):
        pytest.skip(f"{shell} not installed")
    subprocess.run([shell, "-n", str(completion.script_path(shell))], check=True)


@posix_only
def test_lines_copied_between_bashrc_and_zshrc_are_harmless(shelf, monkeypatch):
    """profiler mirrors .bashrc into .zshrc, which printed "command not found: complete"."""
    if not (shutil.which("bash") and shutil.which("zsh")):
        pytest.skip("needs bash and zsh")
    monkeypatch.delenv("OWNBOX_NO_MODIFY_PATH", raising=False)
    monkeypatch.delenv("ZDOTDIR", raising=False)
    home = shelf / "home"
    home.mkdir()
    (home / ".zshrc").write_text(completion._hook("bash", home))
    changed = completion.ensure_hooks(home)
    assert home / ".zshrc" in changed  # the foreign line does not count as hooked
    both = (home / ".bashrc").read_text() + (home / ".zshrc").read_text()
    sourced = f". '{completion.script_path('bash')}'\n"
    for shell, extra in (("bash", ""), ("zsh", sourced)):
        (home / f".{shell}rc").write_text(both + extra)
        result = subprocess.run(
            [shell, "-ic", "exit 0"],
            env={"HOME": str(home), "PATH": os.environ["PATH"], "TERM": "dumb"},
            capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL,
            start_new_session=True,
        )  # fmt: skip
        assert "ownbox" not in result.stderr


@posix_only
def test_zsh_wins_names_back_from_a_plugin_loaded_later(shelf):
    if not shutil.which("zsh"):
        pytest.skip("zsh not installed")
    script = (
        "autoload -Uz compinit; compinit -D -u\n"
        f". '{completion.script_path('zsh')}'\n"
        "compdef _other t; compdef _plugin sudo; for hook in $precmd_functions; do $hook; done\n"
        "print -r -- $_comps[t] $_comps[sudo] $_ownbox_sudo_next\n"
    )
    out = subprocess.run(
        ["zsh", "-f", "-i", "-c", script],
        capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL,
        start_new_session=True,
    ).stdout  # fmt: skip
    assert out.split() == ["_ownbox_complete", "_ownbox_sudo", "_plugin"]


@posix_only
def test_bash_completes_through_the_generated_script(shelf):
    if not shutil.which("bash"):
        pytest.skip("bash not installed")
    script = (
        f". '{completion.script_path('bash')}'\n"
        "COMP_LINE='t add --kind=r'; COMP_POINT=${#COMP_LINE}; _ownbox_complete\n"
        'printf "%s\\n" "${COMPREPLY[@]}"\n'
    )
    out = subprocess.run(
        ["bash", "--norc", "-i", "-c", script],
        env={**os.environ, "XDG_DATA_HOME": str(shelf / "xdg")},
        capture_output=True, text=True, check=True, stdin=subprocess.DEVNULL,
        start_new_session=True,
    ).stdout  # fmt: skip
    # The script runs a fresh Ownbox, which looks in XDG_DATA_HOME/ownbox.
    assert out.split() == ["red"]


@pytest.mark.parametrize(
    ("line", "words"),
    [
        ("t ", ["t", ""]),
        ("t ad", ["t", "ad"]),
        ("t 'a b' c", ["t", "a b", "c"]),
        ('t "a b', ["t", "a b"]),
    ],
)
def test_split_line(line, words):
    assert split_line(line) == words
