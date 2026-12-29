"""Injected into a tool's Python through PYTHONPATH to read its argparse tree.

Ownbox runs `TOOL --help` with this directory on PYTHONPATH. The first real
parse_args() call writes the parser as JSON to $OWNBOX_COMPLETION_DUMP and exits,
so nothing past argument parsing ever runs. It executes under whatever Python the
tool uses, so it is standard library only and imports nothing from Ownbox.
"""

import argparse
import json
import os
import sys

_dump = os.environ.get("OWNBOX_COMPLETION_DUMP")
_original = argparse.ArgumentParser.parse_known_args


def _help(parser, action):
    text = action.help
    if not text or text == argparse.SUPPRESS:
        return ""
    try:
        text = text % dict(vars(action), prog=parser.prog)
    except Exception:  # noqa: BLE001, S110 - somebody else's help text; show it raw
        pass
    return " ".join(str(text).split())


def _nargs(action):
    if action.nargs is not None:
        return action.nargs
    return 1


def _value(parser, action):
    choices = None
    if action.choices is not None:
        try:
            choices = [str(choice) for choice in action.choices][:200]
        except Exception:  # noqa: BLE001 - `choices` may be any lazy container
            choices = None
    return {
        "name": str(action.metavar or action.dest),
        "help": _help(parser, action),
        "nargs": _nargs(action),
        "choices": choices,
        "numeric": action.type in (int, float),
    }


def _node(parser, depth=0):
    options, positionals = [], []
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            helps = {}
            for choice in action._choices_actions:
                helps[choice.dest] = _help(parser, choice)
            # Aliases share the parser object; they also share its help line.
            by_parser = {}
            for name, child in action.choices.items():
                if name in helps:
                    by_parser[id(child)] = helps[name]
            commands = {}
            if depth < 6:
                for name, child in action.choices.items():
                    commands[name] = {
                        "help": by_parser.get(id(child), ""),
                        "node": _node(child, depth + 1),
                    }
            positionals.append({"commands": commands})
        elif action.help == argparse.SUPPRESS:
            if not action.option_strings:
                positionals.append(_value(parser, action))
        elif action.option_strings:
            item = _value(parser, action)
            item["flags"] = list(action.option_strings)
            item["repeat"] = isinstance(action, (argparse._AppendAction, argparse._CountAction))
            options.append(item)
        else:
            positionals.append(_value(parser, action))
    return {"options": options, "positionals": positionals}


def _write(parser, args):
    # What the manifest's entry command (or a wrapper script) put before --help.
    prefix = [str(arg) for arg in (sys.argv[1:] if args is None else args)]
    if prefix[-1:] == ["--help"]:
        prefix.pop()
    with open(_dump, "w", encoding="utf-8") as handle:
        json.dump({"prefix": prefix, "root": _node(parser)}, handle)


def _parse_known_args(self, args=None, namespace=None, *rest, **options):
    _write(self, args)
    if not self.add_help:
        # A preliminary parser that only peels off global options: let it work, and
        # let the main parser that follows overwrite the dump.
        return _original(self, args, namespace, *rest, **options)
    sys.stdout.flush()
    os._exit(0)


if _dump:
    argparse.ArgumentParser.parse_known_args = _parse_known_args  # type: ignore[method-assign]
