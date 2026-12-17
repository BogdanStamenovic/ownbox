"""`ownbox push`: the whole author loop for a tool repository in one command.

Validate the manifest, declare newly detected dependencies, push, refresh the
catalog entry, and update the copy installed on this machine. Before this
existed, the last step was routinely forgotten: a fix was pushed and the
installed tool kept running the old code.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import detect
from .manifest import Manifest
from .store import Catalog, UpToDate, installations, update

GIT_TIMEOUT = 600

Say = Callable[[str], None]
Approve = Callable[[tuple[str, ...]], bool]


def git(root: Path, *args: str, check: bool = True, strip: bool = True) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        capture_output=True,
        text=True,
        timeout=GIT_TIMEOUT,
        check=False,
    )
    if check and result.returncode != 0:
        message = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"git {' '.join(args)} failed: {message}")
    return result.stdout.strip() if strip else result.stdout


GITHUB_REMOTE = re.compile(r"github\.com[:/]+([^/]+)/([^/]+?)(?:\.git)?/?$")


def github_repo(root: Path) -> str | None:
    """OWNER/NAME of the `origin` remote, if it is on GitHub."""
    url = git(root, "remote", "get-url", "origin", check=False)
    match = GITHUB_REMOTE.search(url)
    return f"{match.group(1)}/{match.group(2)}" if match else None


def default_branch(root: Path) -> str | None:
    ref = git(root, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD", check=False)
    return ref.rsplit("/", 1)[-1] if ref else None


def dirty_paths(root: Path) -> list[str]:
    # Not stripped: porcelain lines start with a status column that may be a space.
    status = git(root, "status", "--porcelain", "--untracked-files=no", strip=False)
    return [line[3:] for line in status.splitlines() if line.strip()]


def installed_name_for(repo: str) -> str | None:
    for name, item in installations().items():
        if str(item.get("repo", "")).casefold() == repo.casefold():
            return name
    return None


@dataclass
class PushOptions:
    dry_run: bool = False
    detect_deps: bool = True
    update_installed: bool = True


def push(root: Path, options: PushOptions, approve: Approve, say: Say = print) -> int:
    root = Path(git(root, "rev-parse", "--show-toplevel"))
    manifest_path = root / "ownbox.yaml"
    if not manifest_path.is_file():
        raise RuntimeError(
            f"no ownbox.yaml in {root}; run 'ownbox init' first (see 'ownbox help dev')"
        )
    repo = github_repo(root) or ""
    manifest = Manifest.from_path(manifest_path, repo)
    say(f"manifest ok: {manifest.name} ({manifest_path})")

    branch = git(root, "rev-parse", "--abbrev-ref", "HEAD")
    if branch == "HEAD":
        raise RuntimeError("detached HEAD; check out a branch before pushing")
    dirty_before = dirty_paths(root)

    # 1. Dependencies.
    if options.detect_deps:
        report = detect.detect(root, manifest)
        for finding in report.maybe:
            if not finding.checked:
                say(
                    f"maybe needs {finding.name} (weak evidence, not declared): {', '.join(finding.evidence)}"
                )
        for finding in report.new:
            say(f"detected dependency {finding.name}: {', '.join(finding.evidence)}")
        for finding in report.optional:
            say(f"detected optional dependency {finding.name}: {', '.join(finding.evidence)}")
        optional = [finding.name for finding in report.optional]
        names = [finding.name for finding in report.new]
        everything = names + [f"{name} (optional)" for name in optional]
        if everything and options.dry_run:
            say(f"would declare in ownbox.yaml and commit: {', '.join(everything)}")
        elif everything and "ownbox.yaml" in dirty_before:
            detect.write_dependencies(manifest_path, names, optional)
            say(
                "declared them in ownbox.yaml, but it already had uncommitted edits of yours, "
                "so nothing was committed; review, commit and rerun"
            )
            return 1
        elif everything:
            detect.write_dependencies(manifest_path, names, optional)
            git(root, "add", "--", "ownbox.yaml")
            git(
                root,
                "commit",
                "--quiet",
                "-m",
                f"Declare system dependencies: {', '.join(everything)}",
            )
            say(f"committed ownbox.yaml with: {', '.join(everything)}")
        else:
            say("dependencies: nothing new detected")

    others = [path for path in dirty_paths(root) if path != "ownbox.yaml"]
    if others:
        shown = ", ".join(others[:5]) + (" ..." if len(others) > 5 else "")
        say(f"warning: {len(others)} uncommitted change(s) are NOT pushed: {shown}")

    # 2. Push.
    upstream = git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}", check=False)
    if options.dry_run:
        say(f"would push {branch} to {upstream or 'origin (setting upstream)'}")
    else:
        args = ("push", "--quiet") if upstream else ("push", "--quiet", "-u", "origin", "HEAD")
        git(root, *args)
        say(f"pushed {branch}")

    # 3. Catalog and installed copy follow the default branch only.
    default = default_branch(root)
    if default and branch != default:
        say(
            f"{branch} is not the default branch ({default}); catalog and installed copy left alone"
        )
        return 0
    if not repo:
        say("origin is not on GitHub; catalog and installed copy left alone")
        return 0

    catalog = Catalog.load()
    if catalog is not None:
        fresh = Manifest.from_path(manifest_path, repo)
        tools = [tool for tool in catalog.tools if tool.repo.casefold() != repo.casefold()]
        if options.dry_run:
            say("would refresh the catalog entry")
        else:
            catalog.tools = sorted([*tools, fresh], key=lambda tool: tool.name.casefold())
            catalog.save()
            say("catalog entry refreshed")

    name = installed_name_for(repo)
    if name is None:
        say(
            f"{manifest.name} is not installed here; 'ownbox install {manifest.name}' to install it"
        )
        return 0
    if not options.update_installed:
        say(f"installed copy '{name}' not updated (--no-update)")
        return 0
    if options.dry_run:
        say(f"would run: ownbox update {name}")
        return 0
    try:
        target = update(name, approve_commands=approve)
    except UpToDate as exc:
        say(f"installed copy: {exc}")
        return 0
    say(f"installed copy '{name}' updated at {target}")
    return 0
