from __future__ import annotations

import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

from . import __version__, completion, deps, detect, pathenv, superuser
from .complete import LAUNCHER_VERBS, load_spec
from .github import GitHubClient, GitHubError
from .help import TOPICS
from .manifest import Manifest, ManifestError, current_platform
from .push import PushOptions, push
from .settings import SETTINGS, all_settings, get_setting, save_config, set_setting
from .store import (
    SELF_NAME,
    Catalog,
    UpToDate,
    adopt_self,
    bin_home,
    commit_installation,
    config_home,
    install,
    installations,
    launcher_path,
    new_catalog,
    resolve_installation,
    rollback,
    skill_dest_paths,
    sync_root_links,
    uninstall,
    update,
)

TOP_LEVEL_COMMANDS = {
    "sync",
    "search",
    "info",
    "install",
    "add",
    "uninstall",
    "remove",
    "list",
    "ls",
    "update",
    "upgrade",
    "update-all",
    "rollback",
    "run",
    "init",
    "doctor",
    "set",
    "settings",
    "deps",
    "self-update",
    "detect",
    "push",
    "completions",
    "help",
}


def owner_from_config() -> str | None:
    path = config_home() / "config.yaml"
    if not path.exists():
        return None
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return data.get("owner")


def save_owner(owner: str) -> None:
    # Merge rather than overwrite: config.yaml also holds the settings, and a plain
    # write here erased them on every sync.
    save_config({"owner": owner})


def get_catalog(refresh: bool = False, owner: str | None = None) -> Catalog:
    catalog = Catalog.load()
    if catalog and not refresh and (not owner or catalog.owner.casefold() == owner.casefold()):
        return catalog
    client = GitHubClient()
    resolved_owner = owner or owner_from_config() or client.current_user()
    tools, warnings = client.discover(
        resolved_owner, include_shared=bool(get_setting("shared-repos"))
    )
    catalog = new_catalog(resolved_owner, tools)
    catalog.save()
    save_owner(resolved_owner)
    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)
    return catalog


def print_tools(tools: list[Manifest], owner: str | None = None) -> None:
    """Own tools show their bare name; shared ones show OWNER/NAME, which is also
    what to type when two owners use the same name."""
    if not tools:
        print("No matching tools found.")
        return

    def label(tool: Manifest) -> str:
        if owner and tool.repo and tool.repo.split("/", 1)[0].casefold() != owner.casefold():
            return tool.repo
        return tool.name

    width = min(28, max(len(label(tool)) for tool in tools))
    for tool in tools:
        tags = f"  [{', '.join(tool.tags)}]" if tool.tags else ""
        print(f"{label(tool):<{width}}  {tool.description}{tags}")


def confirm_commands(name: str, action: str, commands: tuple[str, ...], assume_yes: bool) -> bool:
    if not commands or assume_yes:
        return True
    print(f"Ownbox will run these {action} commands from the {name} checkout:")
    for command in commands:
        print(f"  $ {command}")
    if not sys.stdin.isatty():
        print(
            f"Use --yes to approve {action} commands in a non-interactive session.",
            file=sys.stderr,
        )
        return False
    return input("Continue? [y/N] ").strip().casefold() in {"y", "yes"}


def confirm_setup(tool: Manifest, assume_yes: bool) -> bool:
    return confirm_commands(tool.name, "setup", tool.setup, assume_yes)


def print_manifest_details(tool: Manifest) -> None:
    if tool.tags:
        print(f"Tags: {', '.join(tool.tags)}")
    if tool.dependencies:
        print(f"Dependencies: {', '.join(dep.name for dep in tool.dependencies)}")
    if tool.platforms:
        print(f"Platforms: {', '.join(tool.platforms)}")
    for label, commands in (
        ("Setup", tool.setup),
        ("Update", tool.update),
        ("Remove", tool.remove),
    ):
        if commands:
            print(f"{label}:")
            for command in commands:
                print(f"  $ {command}")
    if tool.command:
        print(f"Entry command: {tool.command}")
    if tool.commands:
        print("Commands:")
        for launcher_name, command in tool.commands.items():
            print(f"  {launcher_name}: {command}")
    if tool.skills:
        print(f"Skills: {', '.join(tool.skills)}")


def parse_yes_flag(arguments: list[str], usage: str) -> bool:
    if not arguments:
        return False
    if arguments in (["-y"], ["--yes"]):
        return True
    raise RuntimeError(usage)


def parse_rollback_args(arguments: list[str]) -> tuple[int, bool, bool]:
    """Parse `[STEPS] [-y|--yes] [--force]` for `<tool> rollback`."""
    usage = "usage: <app> rollback [STEPS] [--yes] [--force]"
    steps = 1
    assume_yes = False
    force = False
    saw_steps = False
    for argument in arguments:
        if argument in ("-y", "--yes"):
            assume_yes = True
        elif argument == "--force":
            force = True
        elif not saw_steps and not argument.startswith("-"):
            try:
                steps = int(argument)
            except ValueError:
                raise RuntimeError(usage) from None
            saw_steps = True
        else:
            raise RuntimeError(usage)
    return steps, assume_yes, force


def error_message(exc: BaseException) -> str:
    if isinstance(exc, KeyError):
        return f"tool not found: {exc.args[0]}; run 'ownbox search --refresh'"
    if isinstance(exc, FileNotFoundError):
        missing = exc.filename or "a required program"
        return f"{missing} is required but was not found on PATH; run 'ownbox doctor'"
    return str(exc)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ownbox",
        description="Your personal GitHub tool shelf",
        epilog="Making a repository installable? Read 'ownbox help dev'.",
    )
    parser.add_argument("--version", action="version", version=f"ownbox {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    sync = sub.add_parser("sync", help="scan GitHub and refresh the local catalog")
    sync.add_argument("--owner", help="GitHub user or organization (defaults to your login)")

    search = sub.add_parser("search", help="search the catalog")
    search.add_argument("query", nargs="*", help="words in the name, description, or tags")
    search.add_argument("--refresh", action="store_true", help="refresh from GitHub first")

    info = sub.add_parser("info", help="show a tool and its setup commands")
    info.add_argument("name")

    add = sub.add_parser("install", aliases=["add"], help="clone and set up a tool")
    add.add_argument("name")
    add.add_argument("--path", type=Path, help="custom clone destination")
    add.add_argument("-y", "--yes", action="store_true", help="approve manifest setup commands")
    add_optional_flags(add)

    remove = sub.add_parser(
        "uninstall", aliases=["remove"], help="unregister a tool and remove its checkout"
    )
    remove.add_argument("name")
    remove.add_argument(
        "--keep-files", action="store_true", help="keep the checkout while removing the launcher"
    )
    remove.add_argument("-y", "--yes", action="store_true", help="approve app remove commands")

    sub.add_parser("list", aliases=["ls"], help="list installed tools")
    upgrade = sub.add_parser(
        "update", aliases=["upgrade"], help="pull and update an installed tool"
    )
    upgrade.add_argument("name")
    upgrade.add_argument("-y", "--yes", action="store_true", help="approve app update commands")
    upgrade.add_argument(
        "--force",
        action="store_true",
        help="rerun the update steps even when the commit has not changed",
    )
    add_optional_flags(upgrade)

    update_all = sub.add_parser("update-all", help="pull and update every installed tool")
    update_all.add_argument(
        "-y", "--yes", action="store_true", help="approve app update commands"
    )

    roll = sub.add_parser("rollback", help="revert an installed tool to a prior revision")
    roll.add_argument("name")
    roll.add_argument(
        "steps", nargs="?", type=int, default=1, help="how many recorded revisions to go back"
    )
    roll.add_argument("-y", "--yes", action="store_true", help="approve rollback commands")
    roll.add_argument(
        "--force", action="store_true", help="discard local changes in the checkout"
    )

    set_cmd = sub.add_parser("set", help="change an ownbox setting")
    set_cmd.add_argument("key")
    set_cmd.add_argument("value")

    sub.add_parser("settings", help="show all ownbox settings")

    run = sub.add_parser("run", help="run a named command from an installed tool")
    run.add_argument("name")
    run.add_argument("task")
    run.add_argument("args", nargs=argparse.REMAINDER)

    init = sub.add_parser("init", help="create an ownbox.yaml in the current repository")
    init.add_argument("--name", default=Path.cwd().name)
    init.add_argument("--description", default="TODO: describe this tool")
    init.add_argument(
        "--command",
        dest="entry_command",
        metavar="COMMAND",
        help="entry command that receives all non-Ownbox arguments",
    )
    init.add_argument(
        "--setup",
        action="append",
        default=[],
        metavar="COMMAND",
        help="setup command; repeat as needed",
    )
    init.add_argument(
        "--update",
        action="append",
        default=[],
        metavar="COMMAND",
        help="native update command; repeat as needed",
    )
    init.add_argument(
        "--remove",
        action="append",
        default=[],
        metavar="COMMAND",
        help="native cleanup command; repeat as needed",
    )
    init.add_argument(
        "--skill",
        action="append",
        default=[],
        metavar="PATH",
        help="checkout-relative path to a skill directory to install; repeat as needed",
    )

    doctor = sub.add_parser("doctor", help="check local dependencies and GitHub login")
    doctor.add_argument(
        "--fix",
        action="store_true",
        help="set up PATH, tab completion and commands under sudo where missing",
    )

    completions_cmd = sub.add_parser(
        "completions", help="show (or rebuild) tab completion for installed commands"
    )
    completions_cmd.add_argument("names", nargs="*", metavar="name", help="only these tools")
    completions_cmd.add_argument(
        "--refresh",
        action="store_true",
        help="reread what each tool accepts and hook completion (and PATH) into your shells",
    )

    deps_cmd = sub.add_parser(
        "deps", help="show (or install) the system dependencies a tool declares"
    )
    deps_cmd.add_argument("name", help="tool name, or a path to an ownbox.yaml or its directory")
    deps_cmd.add_argument(
        "--install", action="store_true", help="install whatever is missing now"
    )
    deps_cmd.add_argument("-y", "--yes", action="store_true", help="approve install commands")
    deps_cmd.add_argument(
        "--optional", action="store_true", help="with --install: optional dependencies too"
    )

    detect_cmd = sub.add_parser(
        "detect", help="find the system packages a repository's code uses"
    )
    detect_cmd.add_argument("path", nargs="?", default=".", type=Path)
    detect_cmd.add_argument(
        "--write", action="store_true", help="add newly detected ones to ownbox.yaml"
    )

    push_cmd = sub.add_parser(
        "push",
        help="author loop: validate, declare deps, git push, refresh catalog, update installed copy",
    )
    push_cmd.add_argument("path", nargs="?", default=".", type=Path)
    push_cmd.add_argument("-n", "--dry-run", action="store_true", help="show the steps only")
    push_cmd.add_argument("-y", "--yes", action="store_true", help="approve update commands")
    push_cmd.add_argument(
        "--no-update", action="store_true", help="do not update the installed copy"
    )
    push_cmd.add_argument(
        "--no-detect", action="store_true", help="skip dependency detection"
    )

    help_cmd = sub.add_parser("help", help="show help; 'ownbox help dev' for tool authors")
    help_cmd.add_argument("topic", nargs="?", choices=sorted(TOPICS))

    self_update = sub.add_parser("self-update", help="update Ownbox itself")
    self_update.add_argument("-y", "--yes", action="store_true", help="approve update commands")
    self_update.add_argument(
        "--force", action="store_true", help="rerun the update steps even if unchanged"
    )
    return parser


def run_update_all(assume_yes: bool) -> int:
    state = installations()
    if not state:
        print("No tools installed yet.")
        return 0
    updated = skipped = failed = unchanged = 0
    for name in sorted(state):
        item = state[name]
        if item.get("state") == "incomplete":
            skipped += 1
            print(f"{name}: skipped (incomplete installation)")
            continue
        def approve(commands: tuple[str, ...], name: str = name) -> bool:
            return confirm_commands(name, "update", commands, assume_yes)

        try:
            target = update(
                name,
                approve_commands=approve,
                choose_optional=optional_chooser(assume_yes, False, []),
            )
        except UpToDate as exc:
            unchanged += 1
            print(f"{name}: already up to date at {exc.revision[:7]}")
            continue
        except (RuntimeError, OSError, subprocess.CalledProcessError) as exc:
            failed += 1
            print(f"{name}: failed ({error_message(exc)})")
            continue
        updated += 1
        print(f"{name}: updated at {target}")
    print(f"update-all: {updated} updated, {unchanged} unchanged, {skipped} skipped, {failed} failed")
    return 1 if failed else 0


def print_settings() -> None:
    values = all_settings()
    if not values:
        print("No settings.")
        return
    width = max(len(key) for key in values)
    for key in sorted(values):
        help_text = SETTINGS[key].help if key in SETTINGS else None
        suffix = f"  {help_text}" if help_text else ""
        print(f"{key:<{width}}  {values[key]}{suffix}")


def main(argv: list[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)
    if raw_args[:1] == ["_adopt-self"]:
        return adopt_self_command(raw_args[1:])
    if raw_args and not raw_args[0].startswith("-") and raw_args[0] not in TOP_LEVEL_COMMANDS:
        return dispatch_tool(raw_args[0], raw_args[1:])
    if raw_args[:1] != ["run"]:
        superuser.become_owner()
    args = build_parser().parse_args(raw_args)
    try:
        if args.command == "sync":
            catalog = get_catalog(refresh=True, owner=args.owner)
            print(f"Synced {len(catalog.tools)} tools from {catalog.owner}.")
        elif args.command == "search":
            catalog = get_catalog(refresh=args.refresh)
            print_tools(
                catalog.find(" ".join(args.query)) if args.query else catalog.tools,
                owner=catalog.owner,
            )
        elif args.command == "info":
            tool = get_catalog().get(args.name)
            print(f"{tool.name} — {tool.description}\nRepository: https://github.com/{tool.repo}")
            print_manifest_details(tool)
        elif args.command in {"install", "add"}:
            tool = get_catalog().get(args.name)
            answers: list[bool] = []

            def approve(commands: tuple[str, ...]) -> bool:
                answers.append(confirm_commands(tool.name, "setup", commands, args.yes))
                return answers[-1]

            try:
                target = install(
                    tool,
                    args.path,
                    approve_commands=approve,
                    choose_optional=optional_chooser(
                        args.yes, args.with_optional, args.with_names
                    ),
                )
            except RuntimeError:
                if answers and not answers[-1]:
                    return 2
                raise
            print(f"Installed {tool.name} at {target}")
            for name in tool.entry_commands():
                print(f"Command: {launcher_path(name)}")
            for name, dest in skill_dest_paths(tool).items():
                print(f"Skill: {name} -> {dest}")
            if tool.entry_commands():
                report_shell_changes()
        elif args.command in {"uninstall", "remove"}:
            target = uninstall(
                args.name,
                keep_files=args.keep_files,
                approve_commands=lambda commands: confirm_commands(
                    args.name, "remove", commands, args.yes
                ),
            )
            if args.keep_files:
                print(f"Uninstalled {args.name}; kept checkout at {target}")
            else:
                print(f"Uninstalled {args.name}; removed checkout at {target}")
        elif args.command in {"list", "ls"}:
            state = installations()
            if not state:
                print("No tools installed yet.")
            for name, item in sorted(state.items()):
                revision = (item.get("revision") or "")[:7]
                flag = "  (incomplete)" if item.get("state") == "incomplete" else ""
                print(f"{name:<24} {revision:<8} {item['path']}{flag}")
        elif args.command in {"update", "upgrade"}:
            try:
                target = update(
                    args.name,
                    approve_commands=lambda commands: confirm_commands(
                        args.name, "update", commands, args.yes
                    ),
                    force=args.force,
                    choose_optional=optional_chooser(
                        args.yes, args.with_optional, args.with_names
                    ),
                )
            except UpToDate as exc:
                print(f"{exc} (nothing to do; --force reruns the update steps)")
                return 0
            print(f"Updated {args.name} at {target}")
        elif args.command == "self-update":
            state = installations()
            if SELF_NAME not in state:
                raise RuntimeError(
                    "this Ownbox was not installed by its installer, so it cannot update "
                    "itself; rerun install.sh (or install.ps1 on Windows) to switch over"
                )
            try:
                target = update(
                    SELF_NAME,
                    approve_commands=lambda commands: confirm_commands(
                        SELF_NAME, "update", commands, args.yes
                    ),
                    force=args.force,
                )
            except UpToDate as exc:
                print(f"{exc} (nothing to do)")
                return 0
            print(f"Updated Ownbox at {target}")
        elif args.command == "deps":
            tool = dependency_manifest(args.name)
            if not tool.dependencies:
                print(f"{tool.name} declares no system dependencies.")
                return 0
            for line in deps.status_lines(tool.dependencies):
                print(line)
            if args.install:
                chosen = frozenset(
                    dep.name for dep in tool.dependencies if dep.optional and args.optional
                )
                dep_plan = deps.plan(tool.dependencies, chosen)
                dep_plan.raise_if_unresolved(tool.name)
                if not dep_plan.steps:
                    print("Nothing to install.")
                    return 0
                if not confirm_commands(tool.name, "dependency", dep_plan.display, args.yes):
                    return 2
                deps.apply(dep_plan, tool.name)
                if chosen:
                    record_optional_choices(args.name, chosen)
                print("Dependencies satisfied.")
        elif args.command == "help":
            if args.topic:
                print(TOPICS[args.topic], end="")
            else:
                build_parser().print_help()
        elif args.command == "detect":
            root = args.path.resolve()
            manifest_path = root / "ownbox.yaml"
            manifest = Manifest.from_path(manifest_path) if manifest_path.is_file() else None
            report = detect.detect(root, manifest)
            for name in sorted(report.declared & set(report.findings)):
                print(f"declared   {name}")
            for finding in report.new:
                print(f"new        {finding.name:<12} {', '.join(finding.evidence)}")
            for finding in report.optional:
                print(f"optional   {finding.name:<12} {', '.join(finding.evidence)}  (only checked for)")
            for finding in report.maybe:
                if not finding.checked:
                    print(f"maybe      {finding.name:<12} {', '.join(finding.evidence)}  (weak evidence)")
            if not report.findings:
                print("No system dependencies detected.")
            if args.write:
                if manifest is None:
                    raise RuntimeError(f"no ownbox.yaml in {root}; run 'ownbox init' first")
                names = [finding.name for finding in report.new]
                optional = [finding.name for finding in report.optional]
                if detect.write_dependencies(manifest_path, names, optional):
                    added = names + [f"{name} (optional)" for name in optional]
                    print(f"Added to {manifest_path}: {', '.join(added)}")
                else:
                    print("ownbox.yaml already declares everything detected.")
        elif args.command == "push":
            return push(
                args.path,
                PushOptions(
                    dry_run=args.dry_run,
                    detect_deps=not args.no_detect,
                    update_installed=not args.no_update,
                ),
                approve=lambda commands: confirm_commands("push", "update", commands, args.yes),
            )
        elif args.command == "completions":
            return completions_command(args.names, args.refresh)
        elif args.command == "update-all":
            return run_update_all(args.yes)
        elif args.command == "rollback":
            target, revision = rollback(
                args.name,
                args.steps,
                approve_commands=lambda commands: confirm_commands(
                    args.name, "rollback", commands, args.yes
                ),
                force=args.force,
            )
            print(f"Rolled back {args.name} to {revision[:7]} at {target}")
        elif args.command == "set":
            value = set_setting(args.key, args.value)
            print(f"Set {args.key} = {value}")
        elif args.command == "settings":
            print_settings()
        elif args.command == "run":
            return dispatch_tool(args.name, [args.task, *args.args])
        elif args.command == "init":
            path = Path("ownbox.yaml")
            if path.exists():
                raise RuntimeError("ownbox.yaml already exists")
            command = args.entry_command
            if not command and not args.skill and sys.stdin.isatty():
                command = input("Project entry command: ").strip()
            if not command and not args.skill:
                raise RuntimeError(
                    "an entry command or a skill is required; use --command 'your command' "
                    "or --skill path/to/skill"
                )
            data = {
                "schema": 1,
                "name": args.name,
                "description": args.description,
                "tags": [],
                "install": {
                    "platforms": [current_platform()],
                    "setup": args.setup,
                    "update": args.update,
                    "remove": args.remove,
                },
            }
            if command:
                data["command"] = command
            if args.skill:
                data["skill"] = args.skill
            path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
            print(f"Created {path}; edit it, commit it, then run 'ownbox sync'.")
        elif args.command == "doctor":
            print(f"git: {'ok' if shutil.which('git') else 'missing'}")
            print(f"gh:  {'ok' if shutil.which('gh') else 'missing (public repos only)'}")
            manager = deps.detect_manager()
            print(f"package manager: {manager.name if manager else 'none found'}")
            if args.fix:
                refresh_shells(ask=sys.stdin.isatty())
            on_path = pathenv.on_current_path(bin_home())
            print(f"command directory: {bin_home()} ({'on PATH' if on_path else 'not on PATH'})")
            if not on_path and not args.fix:
                print("  run 'ownbox doctor --fix' to add it")
            known = sum(completion.spec_path(name).exists() for name in completion.launchers())
            print(f"tab completion: {known} of {len(completion.launchers())} installed commands")
            try:
                user = GitHubClient().current_user()
                print(f"GitHub login: {user}")
            except GitHubError as exc:
                print(f"GitHub login: unavailable ({exc})")
                return 1
        return 0
    except (
        GitHubError,
        ManifestError,
        RuntimeError,
        KeyError,
        OSError,
        subprocess.CalledProcessError,
    ) as exc:
        print(f"error: {error_message(exc)}", file=sys.stderr)
        return 1


def shlex_quote(value: str) -> str:
    return shlex.quote(value)


def shell_join(arguments: list[str]) -> str:
    if current_platform() == "windows":
        return subprocess.list2cmdline(arguments)
    return " ".join(shlex_quote(value) for value in arguments)


def resolve_entry_executable(command: str, checkout: Path) -> str:
    """Make a checkout-relative entry executable usable from the caller's directory."""
    match = re.match(r'^\s*(?:"(?:[^"\\]|\\.)*"|\'(?:[^\']*)\'|[^\s]+)', command)
    if not match:
        return command
    executable = match.group(0).strip()
    try:
        parsed = shlex.split(executable, posix=current_platform() != "windows")[0]
    except (ValueError, IndexError):
        return command
    parsed = parsed.strip('"')
    if Path(parsed).is_absolute() or not (
        parsed.startswith(".") or "/" in parsed or "\\" in parsed
    ):
        return command
    resolved = str(checkout / parsed)
    quoted = (
        subprocess.list2cmdline([resolved])
        if current_platform() == "windows"
        else shlex_quote(resolved)
    )
    return command[: match.start()] + quoted + command[match.end() :]


def optional_chooser(assume_yes: bool, with_all: bool, with_names: list[str]):
    """Build the callback that decides which optional dependencies to install.

    --with-optional takes them all and --with NAME takes the named ones (and so
    records the rest as declined). Otherwise a terminal is asked one by one;
    without one (or with --yes) nothing is decided and they are skipped.
    """

    def choose(candidates: list) -> set[str] | None:
        if with_all:
            return {dep.name for dep in candidates}
        if with_names:
            return {dep.name for dep in candidates if dep.name in with_names}
        if assume_yes or not sys.stdin.isatty():
            return None
        picked = set()
        for dep in candidates:
            why = dep.reason or "optional feature"
            answer = input(f"Optional dependency {dep.name}: {why}. Install it? [y/N] ")
            if answer.strip().casefold() in {"y", "yes"}:
                picked.add(dep.name)
        return picked

    return choose


def add_optional_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--with-optional", action="store_true", help="install every optional dependency"
    )
    parser.add_argument(
        "--with",
        dest="with_names",
        action="append",
        default=[],
        metavar="NAME",
        help="install this optional dependency; repeat as needed",
    )


def report_shell_changes() -> None:
    """Make sure new shells find the launchers and complete them; say what changed."""
    report_path_change()
    try:
        changed = completion.ensure_hooks()
    except OSError as exc:
        print(f"Could not set up tab completion ({exc}).", file=sys.stderr)
        return
    if changed:
        files = ", ".join(str(path) for path in changed)
        print(f"Added tab completion to {files}; new terminals have it.")


def refresh_shells(tools: list[str] | None = None, ask: bool = False) -> None:
    # Part of Ownbox's own update, so opting out must not turn it into a failure.
    if completion.disabled():
        print("OWNBOX_NO_COMPLETION is set; tab completion left alone.", file=sys.stderr)
    else:
        completion.refresh(tools)
    report_shell_changes()
    sync_root_links(ask)


def completions_command(names: list[str], refresh: bool) -> int:
    tools = [resolve_installation(installations(), name)[0] for name in names] or None
    if refresh:
        refresh_shells(tools)
    for name, (tool, _) in completion.launchers().items():
        if tools is None or tool in tools:
            print(f"{name:<24} {(load_spec(name) or {}).get('source', 'not built')}")
    return 0


def report_path_change() -> None:
    try:
        message = pathenv.ensure(bin_home())
    except OSError as exc:
        print(f"Could not add {bin_home()} to PATH ({exc}); add it yourself.", file=sys.stderr)
        return
    if message:
        print(message[0].upper() + message[1:] + ".")
    elif not pathenv.on_current_path(bin_home()):
        print(f"Add {bin_home()} to PATH to run installed tools directly.")


def adopt_self_command(arguments: list[str]) -> int:
    """Hidden entry point for install.sh / install.ps1: `_adopt-self CHECKOUT REPO`."""
    if len(arguments) != 2:
        print("usage: ownbox _adopt-self CHECKOUT OWNER/REPO", file=sys.stderr)
        return 2
    try:
        launcher = adopt_self(Path(arguments[0]), arguments[1])
    except (RuntimeError, OSError) as exc:
        print(f"error: {error_message(exc)}", file=sys.stderr)
        return 1
    print(f"Ownbox launcher: {launcher}")
    # Covers tools installed before Ownbox had completion, not only Ownbox itself.
    completion.sync_all()
    report_shell_changes()
    sync_root_links()
    return 0


def record_optional_choices(name: str, chosen: frozenset[str]) -> None:
    """Remember optional dependencies installed by hand, so updates keep them."""
    try:
        installed_name, item = resolve_installation(installations(), name)
    except (KeyError, RuntimeError):
        return
    item["optional"] = {**(item.get("optional") or {}), **{dep: True for dep in chosen}}
    commit_installation(installed_name, item)


def dependency_manifest(name: str) -> Manifest:
    """A manifest path, else the installed checkout's manifest, else the catalog's."""
    candidate = Path(name)
    if candidate.is_dir() and (candidate / "ownbox.yaml").is_file():
        candidate = candidate / "ownbox.yaml"
    if candidate.is_file() and (os.sep in name or "/" in name or name.endswith(".yaml")):
        return Manifest.from_path(candidate)
    state = installations()
    try:
        _, item = resolve_installation(state, name)
    except (KeyError, RuntimeError):
        return get_catalog().get(name)
    return Manifest.from_path(Path(item["path"]) / "ownbox.yaml", item["repo"])


def installed_tool(name: str) -> tuple[str, dict]:
    return resolve_installation(installations(), name)


def dispatch_tool(name: str, arguments: list[str]) -> int:
    if arguments and arguments[0] in LAUNCHER_VERBS:
        superuser.become_owner()
    try:
        installed_name, item = installed_tool(name)
        target = Path(item["path"])
        action = arguments[0] if arguments else None
        if action == "update":
            assume_yes = parse_yes_flag(arguments[1:], "usage: <app> update [--yes]")
            try:
                updated = update(
                    installed_name,
                    approve_commands=lambda commands: confirm_commands(
                        installed_name, "update", commands, assume_yes
                    ),
                    choose_optional=optional_chooser(assume_yes, False, []),
                )
            except UpToDate as exc:
                print(f"{exc} (nothing to do)")
                return 0
            print(f"Updated {installed_name} at {updated}")
            return 0
        if action in {"uninstall", "remove"}:
            assume_yes = parse_yes_flag(arguments[1:], f"usage: <app> {action} [--yes]")
            removed = uninstall(
                installed_name,
                approve_commands=lambda commands: confirm_commands(
                    installed_name, "remove", commands, assume_yes
                ),
            )
            print(f"Uninstalled {installed_name}; removed checkout at {removed}")
            return 0
        if action == "rollback":
            steps, assume_yes, force = parse_rollback_args(arguments[1:])
            rolled_back_target, rollback_revision = rollback(
                installed_name,
                steps,
                approve_commands=lambda commands: confirm_commands(
                    installed_name, "rollback", commands, assume_yes
                ),
                force=force,
            )
            print(
                f"Rolled back {installed_name} to {rollback_revision[:7]} "
                f"at {rolled_back_target}"
            )
            return 0
        if action == "where":
            print(target)
            return 0
        manifest = Manifest.from_path(target / "ownbox.yaml", item["repo"])
        if action == "info":
            print(f"{installed_name} — {manifest.description}")
            print(f"Repository: https://github.com/{item['repo']}")
            print(f"Installed: {target}")
            revision = item.get("revision")
            if revision:
                print(f"Revision: {revision[:12]}")
            history = item.get("history") or []
            if history:
                shas = ", ".join(entry["revision"][:7] for entry in history)
                print(f"Rollback targets: {len(history)} ({shas})")
            if item.get("state") == "incomplete":
                print("State: incomplete (setup did not finish)")
            print_manifest_details(manifest)
            return 0
        command = manifest.command_for(name)
        if not command:
            raise RuntimeError(
                f"{name!r} has no entry command; add it to 'command' or 'commands' in ownbox.yaml"
            )
        command = resolve_entry_executable(command, target)
        if arguments:
            command += " " + shell_join(arguments)
        environment = os.environ.copy()
        environment["OWNBOX_TOOL_DIR"] = str(target)
        if superuser.owner():
            # Root-owned files in the checkout would get in the way of its owner's next
            # update: Python's __pycache__, and the index `git status` rewrites. (`git describe
            # --dirty` still does; that is harmless, git replaces the file by rename.)
            environment["PYTHONDONTWRITEBYTECODE"] = "1"
            environment["GIT_OPTIONAL_LOCKS"] = "0"
        return subprocess.run(
            command, cwd=Path.cwd(), env=environment, shell=True, check=False
        ).returncode
    except (
        ManifestError,
        RuntimeError,
        KeyError,
        OSError,
        subprocess.CalledProcessError,
    ) as exc:
        print(f"error: {error_message(exc)}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
