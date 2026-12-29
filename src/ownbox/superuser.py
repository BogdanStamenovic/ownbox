"""Make installed commands work under sudo and in root shells (Linux).

Two things break there. sudo searches a fixed PATH without ~/.local/bin, so each
launcher gets a symlink in /usr/local/bin. And root's home is not the home the tools
were installed in, so Ownbox, when it runs as root from a checkout somebody else
owns, uses that person's shelf.

A tool started that way really runs as root, with root's HOME, as under any sudo.
Managing the shelf (install, update, uninstall, ...) switches back to its owner:
root-owned files in a checkout would make the owner's next update fail.
OWNBOX_NO_ROOT_COMMANDS=1 leaves /usr/local/bin alone.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import NamedTuple

from . import pathenv
from .manifest import current_platform

LINK_DIR = Path("/usr/local/bin")
SYSTEM_DIRS = (Path("/usr/bin"), Path("/bin"), Path("/usr/sbin"), Path("/sbin"))


class Owner(NamedTuple):
    uid: int
    data_home: Path


def owner() -> Owner | None:
    """Whose shelf this Ownbox belongs to, if we are root and it is not root's own."""
    if sys.platform == "win32" or os.geteuid() != 0:
        return None
    checkout = Path(__file__).resolve().parents[2]
    if checkout.parent.name != "tools":  # a development checkout, not an installed one
        return None
    uid = checkout.stat().st_uid
    return Owner(uid, checkout.parent.parent) if uid != 0 else None


def become_owner() -> None:
    """Drop root for good and act as the shelf's owner. Does nothing in any other case."""
    found = owner()
    if sys.platform == "win32" or found is None:
        return
    import pwd

    person = pwd.getpwuid(found.uid)
    os.initgroups(person.pw_name, person.pw_gid)
    os.setgid(person.pw_gid)
    os.setuid(person.pw_uid)
    for name in ("SUDO_USER", "SUDO_UID", "SUDO_GID", "SUDO_COMMAND"):
        os.environ.pop(name, None)
    os.environ.update(HOME=person.pw_dir, USER=person.pw_name, LOGNAME=person.pw_name)
    if found.data_home != Path(person.pw_dir) / ".local/share/ownbox":
        os.environ["XDG_DATA_HOME"] = str(found.data_home.parent)
    runtime = Path(f"/run/user/{person.pw_uid}")
    if runtime.is_dir():  # lets lifecycle commands reach `systemctl --user`
        os.environ["XDG_RUNTIME_DIR"] = str(runtime)
    os.environ["PATH"] = f"{person.pw_dir}/.local/bin:{os.environ.get('PATH', '')}"
    if not os.access(".", os.R_OK | os.X_OK):
        os.chdir(person.pw_dir)


def _links_to(path: Path) -> Path | None:
    return Path(os.readlink(path)) if path.is_symlink() else None


def plan(launchers: dict[str, Path]) -> tuple[list[Path], list[Path], list[str]]:
    """(launchers to link, dead links to remove, names somebody else already uses)."""
    add, taken = [], []
    for name, launcher in sorted(launchers.items()):
        link = LINK_DIR / name
        if _links_to(link) == launcher or not launcher.exists() or launcher.parent == LINK_DIR:
            continue
        # Never shadow a system program for root, nor replace what we did not make.
        if os.path.lexists(link) or any((folder / name).exists() for folder in SYSTEM_DIRS):
            taken.append(name)
        else:
            add.append(launcher)
    folders = {launcher.parent for launcher in launchers.values()}
    dead = []
    if LINK_DIR.is_dir():
        for link in sorted(LINK_DIR.iterdir()):
            target = _links_to(link)
            if target and target.parent in folders and not target.exists():
                dead.append(link)
    return add, dead, taken


def sync_links(launchers: dict[str, Path], ask: bool = False) -> None:
    """Bring /usr/local/bin in line. Only asks for a password when `ask` is set."""
    if current_platform() != "linux" or pathenv.flag("OWNBOX_NO_ROOT_COMMANDS"):
        return
    if sys.platform == "win32" or os.geteuid() == 0:
        return  # root's own installation is on root's PATH already
    add, dead, taken = plan(launchers)
    if ask and taken:
        print(f"Not linked for sudo, the name is already in use: {', '.join(taken)}")
    commands = []
    if add:
        commands.append(["ln", "-s", *map(str, add), str(LINK_DIR)])
    if dead:
        commands.append(["rm", "-f", *map(str, dead)])
    if not commands:
        return
    tool = next((name for name in ("sudo", "doas") if shutil.which(name)), None)
    if tool is None:
        return
    prefix = [tool] if ask else [tool, "-n"]
    for command in commands:
        try:
            result = subprocess.run(
                [*prefix, *command], check=False, capture_output=not ask, timeout=120
            )
            failed = result.returncode != 0
        except (OSError, subprocess.TimeoutExpired):
            failed = True
        if failed:
            print("sudo cannot find every installed command yet; run 'ownbox doctor --fix'.")
            return
    if add:
        print(f"Works under sudo now: {', '.join(path.name for path in add)}")
