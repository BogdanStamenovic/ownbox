"""System dependencies declared by a tool, satisfied through the native package manager.

A manifest lists what a tool needs from the operating system (ffmpeg, node, a
compiler). Before setup, update or rollback, Ownbox probes each one and installs
only what is missing, using whichever package manager the machine already has.
Language-level dependencies (pip, npm) stay in the tool's own setup commands:
those are per-checkout and the tool knows them better than Ownbox does.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .manifest import Dependency, current_platform

CHECK_TIMEOUT = int(os.environ.get("OWNBOX_CHECK_TIMEOUT", "60"))
INSTALL_TIMEOUT = int(os.environ.get("OWNBOX_COMMAND_TIMEOUT", "1800"))


@dataclass(frozen=True)
class PackageManager:
    name: str
    executable: str
    install: tuple[str, ...]
    needs_root: bool = False
    refresh: tuple[str, ...] = ()
    # winget takes exactly one package id per call.
    one_per_call: bool = False
    env: Mapping[str, str] = field(default_factory=dict)


MANAGERS: dict[str, PackageManager] = {
    "apt": PackageManager(
        "apt",
        "apt-get",
        ("apt-get", "install", "-y"),
        needs_root=True,
        refresh=("apt-get", "update"),
        env={"DEBIAN_FRONTEND": "noninteractive"},
    ),
    "dnf": PackageManager("dnf", "dnf", ("dnf", "install", "-y"), needs_root=True),
    # --needed keeps an already-current package from being reinstalled. No -Sy:
    # syncing the database without upgrading is a partial upgrade, unsupported on Arch.
    "pacman": PackageManager(
        "pacman", "pacman", ("pacman", "-S", "--needed", "--noconfirm"), needs_root=True
    ),
    "zypper": PackageManager(
        "zypper", "zypper", ("zypper", "--non-interactive", "install"), needs_root=True
    ),
    "apk": PackageManager("apk", "apk", ("apk", "add"), needs_root=True),
    # Homebrew refuses to run as root, so it never gets sudo.
    "brew": PackageManager("brew", "brew", ("brew", "install")),
    "winget": PackageManager(
        "winget",
        "winget",
        (
            "winget",
            "install",
            "--exact",
            "--silent",
            "--accept-package-agreements",
            "--accept-source-agreements",
            "--id",
        ),
        one_per_call=True,
    ),
    "scoop": PackageManager("scoop", "scoop", ("scoop", "install")),
    "choco": PackageManager("choco", "choco", ("choco", "install", "-y")),
}

SEARCH_ORDER = {
    "linux": ("apt", "dnf", "pacman", "zypper", "apk", "brew"),
    "darwin": ("brew",),
    "windows": ("winget", "scoop", "choco"),
}

PACMAN_SYNC_DIR = Path("/var/lib/pacman/sync")

# Homebrew is not on PATH in a shell that predates its installation.
BREW_LOCATIONS = (
    "/opt/homebrew/bin/brew",
    "/usr/local/bin/brew",
    "/home/linuxbrew/.linuxbrew/bin/brew",
)

# Package managers Ownbox can install when a machine has none. Linux always has
# one, so it is absent here on purpose.
MANAGER_BOOTSTRAP = {
    "darwin": (
        "brew",
        '/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"',
        {"NONINTERACTIVE": "1"},
    ),
    "windows": (
        "scoop",
        'powershell -NoProfile -ExecutionPolicy RemoteSigned -Command "irm get.scoop.sh | iex"',
        {},
    ),
}

# Names whose package or executable differs between managers. A dependency named
# here needs no `packages:` in the manifest. None means "not packaged there".
KNOWN: dict[str, dict[str, Any]] = {
    "git": {"winget": "Git.Git"},
    "gh": {
        "pacman": "github-cli",
        "apk": "github-cli",
        "winget": "GitHub.cli",
    },
    "python": {
        "command": {"windows": "python", "default": "python3"},
        "apt": "python3",
        "dnf": "python3",
        "zypper": "python3",
        "apk": "python3",
        "winget": "Python.Python.3.12",
    },
    "node": {
        "apt": "nodejs",
        "dnf": "nodejs",
        "pacman": "nodejs",
        "zypper": "nodejs",
        "apk": "nodejs",
        "winget": "OpenJS.NodeJS.LTS",
        "scoop": "nodejs-lts",
        "choco": "nodejs-lts",
    },
    "npm": {
        "brew": "node",
        "winget": "OpenJS.NodeJS.LTS",
        "scoop": "nodejs-lts",
        "choco": "nodejs-lts",
    },
    "ffmpeg": {"winget": "Gyan.FFmpeg"},
    "curl": {"winget": "cURL.cURL"},
    "jq": {"winget": "jqlang.jq"},
    "sqlite3": {
        "dnf": "sqlite",
        "pacman": "sqlite",
        "apk": "sqlite",
        "brew": "sqlite",
        "winget": "SQLite.SQLite",
        "scoop": "sqlite",
        "choco": "sqlite",
    },
    "go": {
        "apt": "golang-go",
        "dnf": "golang",
        "winget": "GoLang.Go",
        "choco": "golang",
    },
    "cargo": {
        "pacman": "rust",
        "brew": "rust",
        "winget": "Rustlang.Rustup",
        "scoop": "rustup",
        "choco": "rustup.install",
    },
    "uv": {"apt": None, "dnf": None, "zypper": None, "winget": "astral-sh.uv"},
    "rg": {
        "apt": "ripgrep",
        "dnf": "ripgrep",
        "pacman": "ripgrep",
        "zypper": "ripgrep",
        "apk": "ripgrep",
        "brew": "ripgrep",
        "winget": "BurntSushi.ripgrep.MSVC",
        "scoop": "ripgrep",
        "choco": "ripgrep",
    },
    "tmux": {"winget": None, "scoop": None, "choco": None},
    "make": {"winget": "GnuWin32.Make"},
    "cmake": {"winget": "Kitware.CMake"},
    "wget": {"winget": "JernejSimoncic.Wget"},
    "rsync": {"winget": None, "scoop": None},
    "unzip": {"winget": None},
    "zstd": {"winget": "Meta.Zstandard"},
    "pkg-config": {"dnf": "pkgconf-pkg-config", "winget": None, "scoop": "pkg-config"},
    "socat": {"winget": None, "scoop": None},
    "pandoc": {"winget": "JohnMacFarlane.Pandoc"},
    "sox": {"winget": "ChrisBagwell.SoX"},
    "tesseract": {
        "apt": "tesseract-ocr",
        "zypper": "tesseract-ocr",
        "winget": "UB-Mannheim.TesseractOCR",
    },
    "yt-dlp": {"winget": "yt-dlp.yt-dlp"},
    "espeak-ng": {"winget": None, "scoop": None},
}


def _which(executable: str) -> str | None:
    found = shutil.which(executable)
    if found or executable != "brew":
        return found
    return next((path for path in BREW_LOCATIONS if Path(path).is_file()), None)


def detect_manager() -> PackageManager | None:
    """Return the package manager to use, honouring OWNBOX_PACKAGE_MANAGER."""
    override = os.environ.get("OWNBOX_PACKAGE_MANAGER")
    if override:
        if override not in MANAGERS:
            raise RuntimeError(
                f"OWNBOX_PACKAGE_MANAGER={override!r} is not one of: {', '.join(MANAGERS)}"
            )
        return MANAGERS[override]
    for name in SEARCH_ORDER.get(current_platform(), ()):
        if _which(MANAGERS[name].executable):
            return MANAGERS[name]
    return None


def probe_command(dep: Dependency) -> str:
    """The executable whose presence means the dependency is satisfied."""
    if dep.command:
        return dep.command
    known = KNOWN.get(dep.name, {}).get("command")
    if isinstance(known, dict):
        return str(known.get(current_platform(), known.get("default", dep.name)))
    return str(known) if known else dep.name


def is_satisfied(dep: Dependency) -> bool:
    if dep.check:
        try:
            result = subprocess.run(
                dep.check,
                shell=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=CHECK_TIMEOUT,
                check=False,
            )
        except (subprocess.TimeoutExpired, OSError):
            return False
        return result.returncode == 0
    return _which(probe_command(dep)) is not None


def package_names(dep: Dependency, manager: str) -> tuple[str, ...] | None:
    """Packages that provide `dep` under `manager`, or None if it is not packaged there."""
    if manager in dep.packages:
        return dep.packages[manager]
    known = KNOWN.get(dep.name, {})
    if manager in known:
        value = known[manager]
        return None if value is None else (value,)
    # winget ids are Publisher.Package, so a bare name is never right there.
    if manager == "winget":
        return None
    return (dep.name,)


def applies_here(dep: Dependency) -> bool:
    return not dep.platforms or current_platform() in dep.platforms


@dataclass
class Plan:
    """What Ownbox would do to satisfy a tool's dependencies on this machine."""

    satisfied: list[Dependency] = field(default_factory=list)
    missing: list[Dependency] = field(default_factory=list)
    manager: PackageManager | None = None
    # (argv or shell string, extra environment) pairs, in order.
    steps: list[tuple[list[str] | str, dict[str, str]]] = field(default_factory=list)
    # Dependencies that cannot be installed here, with the reason.
    unresolved: list[tuple[Dependency, str]] = field(default_factory=list)

    @property
    def display(self) -> tuple[str, ...]:
        return tuple(step if isinstance(step, str) else shlex.join(step) for step, _ in self.steps)

    def raise_if_unresolved(self, tool_name: str) -> None:
        if not self.unresolved:
            return
        lines = [f"{tool_name} needs dependencies Ownbox cannot install here:"]
        for dep, reason in self.unresolved:
            lines.append(f"  {dep.name}: {reason}")
        lines.append("Install them yourself, then retry.")
        raise RuntimeError("\n".join(lines))


def _root_prefix(manager: PackageManager) -> list[str] | None:
    """sudo if the manager needs root and we are not root; None if that is impossible."""
    if not manager.needs_root or current_platform() == "windows":
        return []
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return []
    if shutil.which("sudo"):
        return ["sudo"]
    if shutil.which("doas"):
        return ["doas"]
    return None


def missing_optional(dependencies: tuple[Dependency, ...]) -> list[Dependency]:
    """Optional dependencies that apply here and are not yet satisfied."""
    return [
        dep
        for dep in dependencies
        if dep.optional and applies_here(dep) and not is_satisfied(dep)
    ]


def plan(dependencies: tuple[Dependency, ...], chosen: frozenset[str] = frozenset()) -> Plan:
    """Plan the required dependencies, plus the optional ones named in `chosen`."""
    result = Plan()
    for dep in dependencies:
        if not applies_here(dep) or (dep.optional and dep.name not in chosen):
            continue
        (result.satisfied if is_satisfied(dep) else result.missing).append(dep)
    if not result.missing:
        return result

    manager = detect_manager()
    if manager is None:
        bootstrap = MANAGER_BOOTSTRAP.get(current_platform())
        if bootstrap is None:
            for dep in result.missing:
                result.unresolved.append((dep, "no supported package manager was found"))
            return result
        manager_name, command, env = bootstrap
        manager = MANAGERS[manager_name]
        result.steps.append((command, dict(env)))
    result.manager = manager

    prefix = _root_prefix(manager)
    if prefix is None:
        for dep in result.missing:
            result.unresolved.append(
                (dep, f"{manager.name} needs root, and neither sudo nor doas is available")
            )
        return result

    packages: list[str] = []
    for dep in result.missing:
        names = package_names(dep, manager.name)
        if names is None:
            result.unresolved.append(
                (dep, f"no {manager.name} package is known; add packages.{manager.name} to it")
            )
            continue
        for name in names:
            if name not in packages:
                packages.append(name)
    if not packages:
        return result

    env = dict(manager.env)
    if manager.refresh:
        result.steps.append(([*prefix, *manager.refresh], env))
    elif manager.name == "pacman" and not any(PACMAN_SYNC_DIR.glob("*.db")):
        # Only a missing database is synced: syncing an existing one without
        # upgrading is a partial upgrade, which Arch does not support.
        result.steps.append(([*prefix, "pacman", "-Sy", "--noconfirm"], env))
    if manager.one_per_call:
        for name in packages:
            result.steps.append(([*prefix, *manager.install, name], env))
    else:
        result.steps.append(([*prefix, *manager.install, *packages], env))
    return result


def refresh_path() -> None:
    """Pick up PATH entries a package manager just added.

    A Windows installer writes PATH into the registry, which the running process
    never sees; Homebrew lands outside the PATH of a shell that predates it.
    """
    entries = os.environ.get("PATH", "").split(os.pathsep)
    additions: list[str] = []
    if sys.platform == "win32":
        try:
            import winreg

            for root, key in (
                (
                    winreg.HKEY_LOCAL_MACHINE,
                    r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment",
                ),
                (winreg.HKEY_CURRENT_USER, "Environment"),
            ):
                try:
                    with winreg.OpenKey(root, key) as handle:
                        value, _ = winreg.QueryValueEx(handle, "Path")
                except OSError:
                    continue
                additions.extend(os.path.expandvars(part) for part in value.split(os.pathsep))
        except ImportError:
            pass
        scoop_shims = Path(os.environ.get("SCOOP", Path.home() / "scoop")) / "shims"
        additions.append(str(scoop_shims))
    else:
        additions.extend(str(Path(path).parent) for path in BREW_LOCATIONS)
    for addition in additions:
        if addition and addition not in entries and Path(addition).is_dir():
            entries.append(addition)
    os.environ["PATH"] = os.pathsep.join(entries)


def apply(result: Plan, tool_name: str) -> None:
    """Run the plan, then re-probe: an install that exits 0 but provides nothing is a failure."""
    result.raise_if_unresolved(tool_name)
    for step, extra_env in result.steps:
        env = {**os.environ, **extra_env}
        try:
            subprocess.run(
                step,
                shell=isinstance(step, str),
                env=env,
                check=True,
                timeout=INSTALL_TIMEOUT,
            )
        except subprocess.CalledProcessError as exc:
            shown = step if isinstance(step, str) else shlex.join(step)
            raise RuntimeError(
                f"dependency install failed (exit {exc.returncode}): {shown}"
            ) from None
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"dependency install timed out after {INSTALL_TIMEOUT}s") from None
        refresh_path()
    still_missing = [dep.name for dep in result.missing if not is_satisfied(dep)]
    if still_missing:
        raise RuntimeError(
            f"installed packages, but these are still not satisfied: {', '.join(still_missing)}"
            " (a new shell may be needed for PATH changes; otherwise check the package names)"
        )


def status_lines(dependencies: tuple[Dependency, ...]) -> list[str]:
    """Human-readable status for `ownbox deps`."""
    lines = []
    manager = detect_manager()
    lines.append(f"package manager: {manager.name if manager else 'none found'}")
    for dep in dependencies:
        if not applies_here(dep):
            lines.append(f"  {dep.name:<16} not needed on {current_platform()}")
            continue
        if is_satisfied(dep):
            lines.append(f"  {dep.name:<16} ok")
            continue
        if dep.optional:
            why = f" ({dep.reason})" if dep.reason else ""
            lines.append(f"  {dep.name:<16} optional, not installed{why}")
            continue
        names = package_names(dep, manager.name) if manager else None
        how = f"missing -> {manager.name} {' '.join(names)}" if manager and names else "missing"
        lines.append(f"  {dep.name:<16} {how}")
    return lines
