"""Answer one Tab press: `ownbox _complete SHELL WORDS...`.

Reads the specs completion.py cached at install time; it never runs a tool. A
spec is a tree of nodes, each with options and positionals, where a positional
may be a set of subcommands leading to further nodes.

Output is one candidate per line, `value<TAB>description`. The line `:files` asks
the shell to add its own file name completion.
"""

from __future__ import annotations

import json
import re
import shlex
import sys
from pathlib import Path
from typing import Any

Candidate = tuple[str, str]
FILES: Candidate = (":files", "")

EMPTY_NODE: dict[str, Any] = {"options": [], "positionals": []}

YES = {"flags": ["-y", "--yes"], "help": "approve the commands it runs", "nargs": 0}
FORCE = {"flags": ["--force"], "help": "discard local changes in the checkout", "nargs": 0}


def _verb(text: str, *options: dict[str, Any]) -> dict[str, Any]:
    return {"help": f"ownbox: {text}", "node": {"options": list(options), "positionals": []}}


# The words every launcher keeps for itself (see cli.dispatch_tool). They win over
# a tool's own subcommand of the same name, so they win here too: describing
# `track remove` with track's help while it uninstalls track would be a trap.
LAUNCHER_VERBS = {
    "update": _verb("update this tool", YES),
    "uninstall": _verb("uninstall this tool", YES),
    "remove": _verb("uninstall this tool", YES),
    "rollback": _verb("go back to an earlier revision", YES, FORCE),
    "info": _verb("show the manifest and revision"),
    "where": _verb("print the checkout path"),
}

INSTALLED_NAME = {
    "uninstall", "remove", "update", "upgrade", "rollback", "run", "deps", "completions",
}  # fmt: skip
CATALOG_NAME = {"install", "add", "info"}


def spec_path(name: str) -> Path:
    from .store import data_home

    return data_home() / "completions" / f"{name}.json"


def load_spec(name: str) -> dict[str, Any] | None:
    try:
        return json.loads(spec_path(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _takes_value(option: dict[str, Any]) -> bool:
    return option.get("nargs", 0) != 0


def _find_option(node: dict[str, Any], flag: str) -> dict[str, Any] | None:
    return next((item for item in node["options"] if flag in item["flags"]), None)


def _value_candidates(item: dict[str, Any], prefix: str = "") -> list[Candidate]:
    if item.get("choices"):
        return [(prefix + choice, "") for choice in item["choices"]]
    return [] if item.get("numeric") else [FILES]


def _command_candidates(item: dict[str, Any]) -> list[Candidate]:
    return [(name, command["help"]) for name, command in item["commands"].items()]


def _option_candidates(node: dict[str, Any], used: set[str]) -> list[Candidate]:
    result: list[Candidate] = []
    for option in node["options"]:
        if not option.get("repeat") and used & set(option["flags"]):
            continue
        result.extend((flag, option["help"]) for flag in option["flags"])
    return result


def walk(node: dict[str, Any], args: list[str], current: str) -> list[Candidate]:
    """Follow the finished words `args` through the tree; complete `current` there."""
    position = 0  # index into node["positionals"]
    pending: dict[str, Any] | None = None  # option still waiting for values
    remaining = 0.0  # how many more it may take
    required = False  # whether the next word must be its value
    only_positionals = False
    used: set[str] = set()

    def consume(option: dict[str, Any]) -> tuple[float, bool]:
        nargs = option.get("nargs", 0)
        if isinstance(nargs, int):
            return nargs, nargs > 0
        return (1, False) if nargs == "?" else (float("inf"), nargs == "+")

    for word in args:
        dashed = word.startswith("-") and word != "-" and not only_positionals
        if pending and (required or not dashed):
            remaining -= 1
            if not isinstance(pending.get("nargs"), int):
                required = False
            if remaining <= 0:
                pending, required = None, False
            continue
        pending = None
        if word == "--" and not only_positionals:
            only_positionals = True
            continue
        if dashed:
            flag, equals, _ = word.partition("=")
            option = _find_option(node, flag)
            used.add(flag)
            if option and not equals and _takes_value(option):
                pending = option
                remaining, required = consume(option)
            continue
        if position >= len(node["positionals"]):
            continue
        item = node["positionals"][position]
        if "commands" in item:
            command = item["commands"].get(word)
            if command is None:
                return [FILES]
            node, position, used = command["node"], 0, set()
        elif item.get("nargs") in ("...", "A..."):
            return [FILES]
        elif item.get("nargs") not in ("*", "+"):
            position += 1

    if pending and (required or not current.startswith("-")):
        values = _value_candidates(pending)
        if required or values:
            return values
    if current.startswith("-") and not only_positionals:
        flag, equals, _ = current.partition("=")
        if equals:
            option = _find_option(node, flag)
            return _value_candidates(option, f"{flag}=") if option else [FILES]
        return _option_candidates(node, used)
    if position < len(node["positionals"]):
        item = node["positionals"][position]
        if "commands" not in item:
            return _value_candidates(item)
        found = _command_candidates(item)
        # A help text can show both `tool FILE` and `tool verb`.
        more = node["positionals"][position + 1 :]
        return found + _value_candidates(more[0]) if more and "commands" not in more[0] else found
    return [] if only_positionals else _option_candidates(node, used)


def complete_tool(name: str, args: list[str], current: str) -> list[Candidate]:
    if args and args[0] in LAUNCHER_VERBS:
        return walk(LAUNCHER_VERBS[args[0]]["node"], args[1:], current)
    # Nothing known about a tool's arguments: file names are the only useful guess.
    spec = load_spec(name) or {"root": {"options": [], "positionals": [{"nargs": "*"}]}}
    first = not args
    if args[:1] == ["--"]:
        args = args[1:]
    found = walk(spec["root"], [*spec.get("prefix", []), *args], current)
    if not first or current.startswith("-"):
        return found
    own = [item for item in found if item[0] not in LAUNCHER_VERBS]
    return own + [(verb, item["help"]) for verb, item in LAUNCHER_VERBS.items()]


def _installed_names() -> list[Candidate]:
    from .store import installations

    return [(name, item.get("repo", "")) for name, item in sorted(installations().items())]


def _catalog_names() -> list[Candidate]:
    from .store import Catalog

    catalog = Catalog.load()
    return [(tool.name, tool.description) for tool in catalog.tools] if catalog else []


def complete_ownbox(args: list[str], current: str) -> list[Candidate]:
    from .store import installations, resolve_installation

    root = (load_spec("ownbox") or {}).get("root") or EMPTY_NODE
    commands: dict[str, Any] = next(
        (item["commands"] for item in root["positionals"] if "commands" in item), {}
    )
    if args and not current.startswith("-"):
        names = [word for word in args[1:] if not word.startswith("-")]
        after_value = args[-1] in {"--path", "--with"}
        if not after_value and (not names or args[0] == "completions"):
            if args[0] in INSTALLED_NAME:
                return _installed_names()
            if args[0] in CATALOG_NAME:
                return _catalog_names()
            if args[0] == "set":
                from .settings import SETTINGS

                return [(key, setting.help or "") for key, setting in SETTINGS.items()]
    if args[:1] == ["run"] and len(args) >= 2:
        return complete_tool(args[1], args[2:], current)
    if args and not args[0].startswith("-") and args[0] not in commands:
        # `ownbox TOOL ...` is what every launcher runs.
        try:
            resolve_installation(installations(), args[0])
        except RuntimeError:
            return []
        return complete_tool(args[0], args[1:], current)
    return walk(root, args, current)


def complete(words: list[str]) -> list[Candidate]:
    """`words` is the command line up to the cursor; the last one is being typed."""
    if len(words) < 2:
        return []
    name = re.split(r"[/\\]", words[0])[-1]
    name = re.sub(r"\.(cmd|exe)$", "", name, flags=re.IGNORECASE)
    args, current = words[1:-1], words[-1]
    if name == "ownbox":
        return complete_ownbox(args, current)
    return complete_tool(name, args, current)


def split_line(line: str) -> list[str]:
    """Split a bash command line, tolerating a quote that is still open."""
    for closing in ("", '"', "'"):
        try:
            words = shlex.split(line + closing)
        except ValueError:
            continue
        if not closing and (not line or line[-1].isspace()):
            words.append("")
        return words
    return line.split()


def main(arguments: list[str]) -> int:
    if not arguments:
        return 2
    shell, words = arguments[0], arguments[1:]
    if shell == "bash":
        # Bash splits words at = and : too, so it hands over the raw line instead.
        words = split_line(words[0] if words else "")
    elif words[:1] == ["--new-word"]:
        # Windows PowerShell drops empty arguments, so an empty last word is a flag.
        words = [*words[1:], ""]
    if sys.platform != "win32" and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    found = complete(words)
    if FILES in found and shell in {"bash", "powershell"}:
        # These two complete file names only when told nothing, so files win here.
        return 0
    current = words[-1] if words else ""
    if shell == "bash":
        # Readline replaces only what follows the last word break.
        cut = max(current.rfind("="), current.rfind(":")) + 1
        for value, _ in found:
            if value.startswith(current):
                print(shlex.quote(value[cut:]))
        return 0
    for value, text in found:
        if shell == "powershell":
            if not value.casefold().startswith(current.casefold()):
                continue
            text = text.encode("ascii", "replace").decode()
        print(f"{value}\t{text}" if text else value)
    return 0
