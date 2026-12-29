"""Build tab completion for every installed command, and hook it into the shells.

Tools do not have to do anything. When one is installed or updated, Ownbox works
out what its launchers accept and caches that as a spec (see complete.py, which
answers Tab presses from it). A spec comes from the first of these that works:

  argparse  the tool runs with `--help` and an injected module that writes its real
            parser tree and exits; subcommands, flags, choices and help are exact
  help      the text `--help` printed, for tools that do not use argparse
  script    a shell or Node script's header comment and `case` labels, without running it

`--help` is only run on a program that shows signs of handling it: a daemon that
ignores its arguments must not be started because somebody updated it.
OWNBOX_NO_COMPLETION=1 turns all of this off.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import pathenv
from .complete import spec_path
from .manifest import Manifest, ManifestError, current_platform
from .settings import _atomic_write
from .store import SELF_NAME, data_home, installations, installed_launcher_paths, self_python

MARKER = "# added by ownbox: tab completion"
PROBE_DIR = Path(__file__).parent / "_probe"
PROBE_TIMEOUT = 30
MAX_ENTRY_BYTES = 64 * 1024 * 1024
Node = dict[str, Any]


def disabled() -> bool:
    return pathenv.flag("OWNBOX_NO_COMPLETION")


# --- what a command accepts ------------------------------------------------------


def _without_sudo(command: str) -> str | None:
    """Reading a parser needs no root, and must not stop at a password prompt."""
    match = re.match(r"\s*sudo\s+(?=\S)", command)
    if not match:
        return command
    rest = command[match.end() :]
    return None if rest.startswith("-") else rest


def _entry_file(command: str, checkout: Path) -> tuple[Path | None, list[str]]:
    """The file a command really starts (looking past an interpreter), and its fixed args."""
    windows = current_platform() == "windows"
    try:
        words = [word.strip('"') for word in shlex.split(command, posix=not windows)]
    except ValueError:
        return None, []
    interpreters = r"(ba|z|da)?sh|node|bun|deno|ruby|perl"
    if len(words) > 1 and re.fullmatch(interpreters, Path(words[0]).name):
        words = words[1:]
    if not words:
        return None, []
    candidate = checkout / words[0]
    if not candidate.is_file():
        found = shutil.which(words[0])
        if not found:
            return None, words[1:]
        candidate = Path(found)
    return candidate, words[1:]


def _parses_arguments(checkout: Path) -> bool:
    """Whether any Python in the checkout parses arguments, so --help will be handled."""
    skipped = {".venv", "venv", "node_modules", ".git", "tests", "build", "dist"}
    for folder, folders, files in os.walk(checkout):
        folders[:] = [name for name in folders if name not in skipped]
        for name in files:
            if name.endswith(".py") or folder.endswith("bin"):
                try:
                    data = (Path(folder) / name).read_bytes()
                except OSError:
                    continue
                if re.search(rb"argparse|--help|\bimport click|\bimport typer", data):
                    return True
    return False


def handles_help(entry: Path, fixed: list[str], checkout: Path) -> bool:
    if fixed and checkout.resolve() not in entry.resolve().parents:
        # `python tool.py`, `uv run tool`: what the runner accepts says nothing about the tool.
        return _parses_arguments(checkout)
    try:
        if entry.stat().st_size > MAX_ENTRY_BYTES:
            return False
        data = entry.read_bytes()
    except OSError:
        return False
    if b"python" in data[:300]:  # a console script
        return b"--help" in data or _parses_arguments(checkout)
    if b"--help" in data:
        return True
    if entry.suffix.casefold() == ".exe" and entry.parent.name == "Scripts":
        return _parses_arguments(checkout)
    if b"flag: help requested" in data:  # Go's flag package, which answers --help
        return True
    if data[:2] == b"#!":
        # A wrapper that hands its arguments on: the program behind it answers.
        return bool(re.search(rb'^[^#\n]*\bexec\b[^\n]*(\\\n[^\n]*)?"\$@"', data, re.MULTILINE))
    return False


def _run_help(command: str, checkout: Path, dump: Path) -> str:
    environment = os.environ.copy()
    inherited = environment.get("PYTHONPATH")
    environment.update(
        OWNBOX_TOOL_DIR=str(checkout),
        OWNBOX_COMPLETION_DUMP=str(dump),
        PYTHONPATH=os.pathsep.join([str(PROBE_DIR), *([inherited] if inherited else [])]),
        PYTHONDONTWRITEBYTECODE="1",
        NO_COLOR="1",
        COLUMNS="200",
        PAGER="cat",
    )
    posix = current_platform() != "windows"
    process = subprocess.Popen(
        f"{command} --help",
        shell=True,
        cwd=checkout,
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        start_new_session=posix,
    )
    try:
        return process.communicate(timeout=PROBE_TIMEOUT)[0]
    except subprocess.TimeoutExpired:
        return ""
    finally:
        # Take down anything --help started, including after a timeout.
        if sys.platform != "win32":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        elif process.poll() is None:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                capture_output=True,
                check=False,
            )
        process.wait()


def _free_node() -> Node:
    """A command whose arguments are unknown: its options, then file names."""
    return {"options": [], "positionals": [{"nargs": "*"}]}


def _command(node: Node, name: str, text: str = "") -> Node:
    """The child `name` of `node`, created on first mention; the first help text stays."""
    if "commands" not in node["positionals"][0]:
        node["positionals"] = [{"commands": {}}]
    entry = node["positionals"][0]["commands"].setdefault(
        name, {"help": "", "node": _free_node()}
    )
    entry["help"] = entry["help"] or text
    return entry["node"]


def _add_option(node: Node, flags: list[str], text: str, takes_value: bool) -> None:
    if not any(set(flags) & set(option["flags"]) for option in node["options"]):
        node["options"].append({"flags": flags, "help": text, "nargs": int(takes_value)})


FLAG = r"-{1,2}[A-Za-z0-9][\w-]*"
WORD = r"[a-z][\w-]*"
OPTION_LINE = re.compile(
    rf"\s+(?P<flags>{FLAG}(?:(?: [A-Z][\w-]*)?(?:\s*,\s*|\s*/\s*|\s+\|\s+){FLAG})*)"
    r"(?P<value>[ =]\[?[<A-Z]\S*|=\S+| \{\S+\})?(?:\s{2,}(?P<help>.*))?$"
)
LISTED_LINE = re.compile(rf"\s{{1,8}}(?P<name>{WORD})(?: \S+)*?\s{{2,}}(?P<help>\S.*)$")


def _read_usage(root: Node, usage: str, text: str) -> Node | None:
    """One `tool VERB ...` line with the tool's name removed; returns the verb's node.

    `a|b|c` and `a [N] | b X` name several commands; `verb a|b` and `verb sub` nest.
    """
    plain = re.sub(r"\[[^\[\]]*\]", " ", usage[1:] if re.match(rf"\[{WORD}[ \]|]", usage) else usage)
    parts = [part.strip() for part in plain.split("|")]
    if not re.match(rf"{WORD}(?=$|[ \])])", parts[0]):
        return None
    first = parts[0].split()[0].strip("])")
    nested = re.match(rf"{WORD} ({WORD}(?:\|{WORD})*)(?=$| )", plain)
    if nested:
        node = _command(root, first)
        subcommands = nested[1].split("|")
        for name in subcommands:
            leaf = _command(node, name, text)
        owner = leaf if len(subcommands) == 1 else node
    else:
        owner = _command(root, first, text)
        for part in parts[1:]:
            word = re.match(rf"{WORD}(?=$|[ \])])", part)
            if word:
                _command(root, word[0], text)
    if nested or len(parts) == 1:
        for flag, value in re.findall(rf"(?<![\w-])({FLAG})([ =][A-Z<]\w*)?", usage):
            _add_option(owner, [flag], "", bool(value))
    return owner


def parse_help(text: str, names: set[str]) -> Node | None:
    """Best effort on free-form help: flags, and commands however the text lists them."""
    root = _free_node()
    called = "|".join(re.escape(name) for name in sorted(names, key=len, reverse=True))
    own_line = re.compile(rf"(\s*(?:[Uu]sage:\s*)?)(?:{called}) (.+)$")
    column: int | None = None  # where the tool's own name starts on usage lines
    owner: Node | None = None  # the command that more deeply indented option lines describe
    listing = True
    for raw in re.sub(r"\x1b\[[0-9;]*m", "", text).expandtabs().splitlines():
        line = raw.rstrip()
        own = own_line.match(line)
        # The column keeps out prose that wraps right before the tool's name.
        headed = bool(own and own[1].strip())  # "usage: tool ..." sits left of the list
        if own and own[2].startswith(("- ", "-- ", "\u2014 ")) and not headed:
            continue  # the title line, "tool - what it is"
        if own and not own[1] and not re.search(r"[|\[<]|\s{2,}", own[2]):
            continue  # a sentence that starts with the tool's name
        if own and (headed or column in (None, len(own[1]))):
            if own[2][0] == " ":  # the bare command, then what it does
                column = len(own[1])
                continue
            usage, *rest = re.split(r"\s{2,}", own[2], maxsplit=1)
            if rest and re.match(r"[A-Z][A-Z]+\b", rest[0]):  # `init   NAME  what it does`
                more, *rest = re.split(r"\s{2,}", rest[0], maxsplit=1)
                usage = f"{usage} {more}"
            owner = _read_usage(root, usage, rest[0] if rest else "")
            if not headed and (owner is not None or usage[0] in "-[<" or usage[0].isupper()):
                column = len(own[1])
            continue
        option = OPTION_LINE.match(line)
        if option:
            indent = len(line) - len(line.lstrip())
            target = owner if owner is not None and column is not None and indent > column else root
            flags = re.findall(rf"(?<![\w-]){FLAG}", option["flags"])
            text_help = option["help"] or ""
            if sum(flag.startswith("--") for flag in flags) > 1:
                # Several long names are several options sharing a line, not aliases.
                for flag in flags:
                    valued = re.search(rf"{flag}[ =][<A-Z]", line)
                    _add_option(target, [flag], text_help, bool(valued))
            else:
                _add_option(target, flags, text_help, bool(option["value"]))
            continue
        if line and not line[0].isspace():
            owner = None
            if line.endswith(":"):
                listing = bool(re.search(r"commands?\b|positional arguments", line, re.IGNORECASE))
            continue
        choices = re.fullmatch(rf"\s+\{{({WORD}(?:,{WORD})*)\}}.*", line)
        if choices and listing:  # argparse lists subcommands this way
            for name in choices[1].split(","):
                _command(root, name)
            continue
        listed = LISTED_LINE.match(line) if listing else None
        if listed:
            _command(root, listed["name"], listed["help"])
    if not root["options"] and "commands" not in root["positionals"][0]:
        return None
    if "commands" in root["positionals"][0] and re.search(
        rf"(?m)^\s*(?:[Uu]sage:\s*)?(?:{called}) [A-Z]", text
    ):
        root["positionals"].append({"nargs": "*"})  # both `tool FILE` and `tool verb`
    return root


def _case_labels(text: str, node_script: bool) -> list[str]:
    """Labels of the outermost `case`/`switch` a script dispatches its first argument on."""
    if node_script:
        found = re.findall(rf"""^( *)case ['"]({WORD})['"]:""", text, re.MULTILINE)
        outer = min((len(indent) for indent, _ in found), default=0)
        return [name for indent, name in found if len(indent) == outer]
    best: list[str] = []
    subject = r'"?\$\{?(?:1|c|cmd|command|action|verb|subcommand)\b[^\n]*'
    blocks = re.finditer(
        rf"^( *)case {subject} in\n(.*?)^\1esac", text, re.MULTILINE | re.DOTALL
    )
    for block in blocks:
        lines = [line for line in block[2].splitlines() if line.strip()]
        outer = min((len(line) - len(line.lstrip()) for line in lines), default=0)
        names = []
        for line in lines:
            if len(line) - len(line.lstrip()) == outer:
                for label in re.findall(rf"(?:^\s*|;;\s*)\(?({WORD}(?:\s*\|\s*[\w-]+)*)\)", line):
                    names += [name.strip() for name in label.split("|")]
        best = max(best, names, key=len)
    return [name for name in best if re.fullmatch(WORD, name)]


def parse_script(entry: Path, names: set[str]) -> Node | None:
    """Read a script's commands from its header comment, usage text and `case` labels."""
    try:
        text = entry.read_bytes()[:MAX_ENTRY_BYTES].decode("utf-8", "replace")
    except OSError:
        return None
    first_line = text.split("\n", 1)[0]
    node_script = "node" in first_line or entry.suffix in {".js", ".mjs", ".cjs", ".ts"}
    if not node_script and not re.match(r"#!.*\b(ba|z|da)?sh\b", first_line):
        return None
    header = re.match(r"#![^\n]*\n((?:#[^\n]*\n)+)", text)
    documented = re.sub(r"(?m)^# ?", "", header[1]) if header else ""
    constant = re.search(r"(?i)\busage\s*=\s*`([^`]*)`", text) if node_script else None
    if constant:
        documented = constant[1]
    labels = _case_labels(text, node_script)
    root = parse_help(documented, names) or _free_node()
    known = root["positionals"][0].get("commands", {})
    # Labels are what the script really accepts; prose alone could name anything.
    for name in [name for name in known if name not in labels]:
        del known[name]
    for name in labels:
        _command(root, name)
    return root if labels else None


def build_spec(name: str, command: str, checkout: Path) -> dict[str, Any]:
    """Work out what one launcher accepts. `source` says how; "none" means it could not."""
    nothing = {"source": "none", "prefix": [], "root": _free_node()}
    runnable = _without_sudo(command)
    if runnable is None:
        return nothing
    entry, fixed = _entry_file(runnable, checkout)
    if entry is None:
        return nothing
    names = {name, entry.name, entry.stem}
    if handles_help(entry, fixed, checkout):
        with tempfile.TemporaryDirectory(prefix="ownbox-") as folder:
            dump = Path(folder) / "parser.json"
            try:
                text = _run_help(runnable, checkout, dump)
            except OSError:
                text = ""
            try:
                parser = json.loads(dump.read_text(encoding="utf-8"))
                return {"source": "argparse", **parser}
            except (OSError, ValueError):
                pass
        root = parse_help(text, names)
        if root:
            if not fixed:
                # A command the text mentions but lists in some shape of its own.
                script = parse_script(entry, names) or _free_node()
                for label in script["positionals"][0].get("commands", {}):
                    if re.search(rf"(?<![\w-]){label}(?![\w-])", text):
                        _command(root, label)
            return {"source": "help", "prefix": [], "root": root}
    if not fixed:  # fixed arguments mean the labels describe the wrapper, not this launcher
        root = parse_script(entry, names)
        if root:
            return {"source": "script", "prefix": [], "root": root}
    return nothing


# --- the shell side ------------------------------------------------------------------

BASH = """\
{header}
# Dotfile syncers copy lines between .bashrc and .zshrc, so another shell may read this.
if [ -n "${{BASH_VERSION-}}" ]; then case $- in *i*)
    _ownbox_complete() {{
        local line
        COMPREPLY=()
        while IFS= read -r line; do
            COMPREPLY[${{#COMPREPLY[@]}}]=$line
        done < <({run} _complete bash "${{COMP_LINE:0:COMP_POINT}}" 2>/dev/null)
    }}
    # No output means "file names": -o default does that, in macOS's bash 3.2 too.
    complete -o bashdefault -o default -F _ownbox_complete {names}
    ;;
esac; fi
"""

ZSH = """\
{header}
if [[ -o interactive ]]; then
    (( $+functions[compdef] )) || {{ autoload -Uz compinit && compinit -i }}
    _ownbox_complete() {{
        local line value files ret=1
        local -a described
        for line in "${{(@f)$({run} _complete zsh "${{(@Q)words[1,CURRENT-1]}}" "$PREFIX" 2>/dev/null)}}"; do
            if [[ $line == :files ]]; then
                files=1
            elif [[ -n $line ]]; then
                value=${{line%%$'\\t'*}}
                value=${{value//:/\\\\:}}
                [[ $line == *$'\\t'?* ]] && value+=":${{line#*$'\\t'}}"
                described+=("$value")
            fi
        done
        (( $#described )) && _describe -t commands 'argument' described && ret=0
        if [[ -n $files ]]; then
            [[ $PREFIX == -*=* ]] && compset -P 1 '*='
            _files && ret=0
        fi
        return ret
    }}
    # zsh's own _sudo completes `sudo TOOL ...` through us. A plugin that took sudo over
    # does not know these commands, so it keeps sudo except when one of them follows.
    _ownbox_sudo() {{
        local word
        for word in $words[2,CURRENT-1]; do
            [[ ${{_comps[$word]-}} == _ownbox_complete ]] && {{ _sudo "$@"; return }}
        done
        $_ownbox_sudo_next "$@"
    }}
    _ownbox_register() {{
        compdef _ownbox_complete {names}
        if [[ ${{_comps[sudo]:-_sudo}} != (_sudo|_ownbox_sudo) ]]; then
            typeset -g _ownbox_sudo_next=$_comps[sudo]
            autoload -Uz _sudo
            compdef _ownbox_sudo sudo
        fi
    }}
    _ownbox_register
    # Plugins loaded lazily after this file (carapace, say) claim names such as `show`
    # for unrelated programs; what is installed here wins them back.
    autoload -Uz add-zsh-hook && add-zsh-hook precmd _ownbox_register
    (( $+functions[zsh-defer] )) && zsh-defer _ownbox_register
fi
"""

FISH = """\
{header}
function __ownbox_complete
    set -l current (commandline -ct)
    for line in ({run} _complete fish (commandline -opc) "$current" 2>/dev/null)
        if test "$line" = ":files"
            __fish_complete_path "$current"
        else
            printf '%s\\n' $line
        end
    end
end
for name in {names}
    complete -c $name -f -a '(__ownbox_complete)'
end
"""

POWERSHELL = """\
{header}
Register-ArgumentCompleter -Native -CommandName {names} -ScriptBlock {{
    param($wordToComplete, $commandAst, $cursorPosition)
    $words = @($commandAst.CommandElements |
        Where-Object {{ $_.Extent.EndOffset -lt $cursorPosition }} |
        ForEach-Object {{ $_.ToString().Trim('"', "'") }})
    if ($wordToComplete) {{ $words += "$wordToComplete" }} else {{ $words = @('--new-word') + $words }}
    & {run} _complete powershell @words 2>$null | ForEach-Object {{
        $value, $text = $_ -split "`t", 2
        if (-not $text) {{ $text = $value }}
        [System.Management.Automation.CompletionResult]::new($value, $value, 'ParameterValue', $text)
    }}
}}
"""

HEADER = "# generated by ownbox; rewritten whenever a tool is installed, updated or removed"


def script_path(shell: str) -> Path:
    suffix = {"powershell": "ps1"}.get(shell, shell)
    return data_home() / "completions" / f"ownbox.{suffix}"


def launchers() -> dict[str, tuple[str, dict]]:
    """Every launcher on this machine, with the installed tool it belongs to."""
    result = {}
    for tool, item in sorted(installations().items()):
        if isinstance(item.get("launchers"), dict) or item.get("launcher"):
            for name in installed_launcher_paths(tool, item):
                result[name] = (tool, item)
    return result


def _python() -> str:
    item = installations().get(SELF_NAME)
    if item and self_python(Path(item["path"])).exists():
        return str(self_python(Path(item["path"])))
    return sys.executable


def write_scripts() -> None:
    """Rewrite the per-shell scripts for the launchers installed now; drop stale specs."""
    names = sorted({SELF_NAME, *launchers()})
    python = _python()
    if current_platform() == "windows":
        quoted = "'" + python.replace("'", "''") + "'"
        listed = ", ".join(f"'{name}', '{name}.cmd'" for name in names)
        _atomic_write(
            script_path("powershell"),
            POWERSHELL.format(header=HEADER, run=f"{quoted} -m ownbox", names=listed),
        )
    else:
        run = f"{shlex.quote(python)} -m ownbox"
        for shell, template in (("bash", BASH), ("zsh", ZSH), ("fish", FISH)):
            _atomic_write(
                script_path(shell),
                template.format(header=HEADER, run=run, names=" ".join(names)),
            )
    for path in script_path("bash").parent.glob("*.json"):
        if path.stem not in names:
            path.unlink(missing_ok=True)


def refresh(tools: list[str] | None = None) -> dict[str, str]:
    """Rebuild the specs of `tools` (default: all); returns each launcher's spec source."""
    wanted = {
        name: (tool, item)
        for name, (tool, item) in launchers().items()
        if tools is None or tool in tools
    }

    def one(entry: tuple[str, tuple[str, dict]]) -> tuple[str, str]:
        name, (_, item) = entry
        checkout = Path(item["path"])
        try:
            manifest = Manifest.from_path(checkout / "ownbox.yaml", item.get("repo", ""))
            command = manifest.command_for(name)
        except (OSError, ManifestError):
            command = None
        if not command:
            return name, "none"
        try:
            spec = build_spec(name, command, checkout)
        except Exception as exc:  # noqa: BLE001 - guesswork on foreign text must not fail an install
            print(f"warning: no tab completion for {name}: {exc!r}", file=sys.stderr)
            return name, "none"
        _atomic_write(spec_path(name), json.dumps(spec) + "\n")
        return name, spec["source"]

    with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 1)) as pool:
        result = dict(pool.map(one, wanted.items()))
    write_scripts()
    return result


def _best_effort(action: Callable[[], object]) -> None:
    """Completion is a convenience: an install or update never fails for it."""
    if disabled():
        return
    try:
        action()
    except (OSError, RuntimeError, ValueError) as exc:
        print(f"warning: tab completion was not updated: {exc}", file=sys.stderr)


def sync(tool: str | None) -> None:
    """After installing or updating `tool`, or (None) after removing one."""
    _best_effort(write_scripts if tool is None else lambda: refresh([tool]))


def sync_all() -> None:
    _best_effort(refresh)


# --- startup files ----------------------------------------------------------------------


def _hook(shell: str, home: Path) -> str:
    path = pathenv.home_relative(script_path(shell), home)
    if shell == "fish":
        return f'{MARKER}\nif status is-interactive; and test -r "{path}"\n    source "{path}"\nend\n'
    # The version check keeps the line harmless when a dotfile syncer copies it into the
    # other shell's startup file.
    version = {"bash": "BASH_VERSION", "zsh": "ZSH_VERSION"}[shell]
    return f'\n{MARKER}\nif [ -n "${{{version}-}}" ] && [ -r "{path}" ]; then . "{path}"; fi\n'


def _powershell_profiles() -> list[Path]:
    """Profiles of the PowerShells present whose execution policy lets a profile run.

    Windows PowerShell's default policy (Restricted) refuses every script, so writing a
    profile there would only add an error to each new terminal.
    """
    query = "Get-ExecutionPolicy; $PROFILE.CurrentUserAllHosts"
    result = []
    for shell in ("powershell", "pwsh"):
        if not shutil.which(shell):
            continue
        try:
            lines = subprocess.run(
                [shell, "-NoProfile", "-Command", query],
                capture_output=True, text=True, timeout=60, check=True,
            ).stdout.split("\n")  # fmt: skip
        except (OSError, subprocess.SubprocessError):
            continue
        if len(lines) < 2:
            continue
        if lines[0].strip() in {"Restricted", "AllSigned"}:
            print(
                f"Tab completion is off in {shell}: its execution policy is {lines[0].strip()}. "
                "Allow local scripts with 'Set-ExecutionPolicy -Scope CurrentUser RemoteSigned', "
                "then run 'ownbox completions --refresh'."
            )
            continue
        result.append(Path(lines[1].strip()))
    return result


def ensure_hooks(home: Path | None = None) -> list[Path]:
    """Load the completion script from each present shell's startup file, once."""
    if disabled() or pathenv.disabled():
        return []
    home = home or Path.home()
    # (file, what proves it is hooked, block). The proof is the script's own name: the
    # marker alone may have been copied here together with another shell's line.
    blocks: list[tuple[Path, str, str]] = []
    if current_platform() == "windows":
        script = str(script_path("powershell")).replace("'", "''")
        block = f"\n{MARKER}\nif (Test-Path '{script}') {{ . '{script}' }}\n"
        blocks = [(path, script_path("powershell").name, block) for path in _powershell_profiles()]
    else:
        for shell, path in pathenv.interactive_files(home):
            if shell == "fish":
                path = path.with_name("ownbox-completion.fish")
            blocks.append((path, script_path(shell).name, _hook(shell, home)))
    return [path for path, proof, block in blocks if pathenv.append_block(path, proof, block)]
