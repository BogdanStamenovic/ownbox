"""Keep Ownbox's launcher directory on PATH for future shells, on every platform.

POSIX shells read PATH from startup files, so Ownbox appends one marked block to
each startup file of a shell that is present. The block is guarded so sourcing
it twice does not duplicate the entry, and it is written once: an existing
marker means the file is left alone. Whether a shell needs it is found by starting
that shell from a clean environment: this process having the directory on PATH says
nothing about the next terminal (it may come from a parent, a one-off export or an
agent's own setup). Windows keeps PATH in the registry, so the
user PATH is extended there and the change is broadcast to running programs.
OWNBOX_NO_MODIFY_PATH=1 turns all of this off.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from .manifest import current_platform

MARKER = "# added by ownbox: launcher directory on PATH"


CLEAN_PATH = "/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


def flag(variable: str) -> bool:
    return os.environ.get(variable, "").strip() not in {"", "0", "false", "no"}


def disabled() -> bool:
    return flag("OWNBOX_NO_MODIFY_PATH")


def on_current_path(directory: Path) -> bool:
    wanted = os.path.normcase(os.path.normpath(str(directory)))
    return any(
        os.path.normcase(os.path.normpath(entry)) == wanted
        for entry in os.environ.get("PATH", "").split(os.pathsep)
        if entry
    )


def interactive_files(home: Path) -> list[tuple[str, Path]]:
    """(shell, startup file) for each interactive shell present."""
    targets: list[tuple[str, Path]] = []
    if (home / ".bashrc").exists() or shutil.which("bash"):
        targets.append(("bash", home / ".bashrc"))
    # macOS terminals start login shells, which read .bash_profile and not .bashrc.
    if (home / ".bash_profile").exists():
        targets.append(("bash", home / ".bash_profile"))
    zdotdir = Path(os.environ.get("ZDOTDIR", home))
    if (zdotdir / ".zshrc").exists() or shutil.which("zsh"):
        targets.append(("zsh", zdotdir / ".zshrc"))
    if shutil.which("fish") or (home / ".config/fish").is_dir():
        targets.append(("fish", home / ".config/fish/conf.d/ownbox.fish"))
    return targets


def home_relative(path: Path, home: Path) -> str:
    try:
        return "$HOME/" + path.relative_to(home).as_posix()
    except ValueError:
        return str(path)


def append_block(path: Path, marker: str, block: str) -> bool:
    """Append `block` to a startup file unless it already carries `marker`."""
    existing = path.read_text(encoding="utf-8", errors="ignore") if path.exists() else ""
    if marker in existing:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        if existing and not existing.endswith("\n"):
            handle.write("\n")
        handle.write(block)
    return True


def _snippet(directory: Path, shell: str, home: Path) -> str:
    shown = home_relative(directory, home)
    if shell == "fish":
        return f'{MARKER}\nfish_add_path -g "{shown}"\n'
    return (
        f'\n{MARKER}\ncase ":$PATH:" in *":{shown}:"*) ;; *) export PATH="{shown}:$PATH" ;; esac\n'
    )


def fresh_shell_has(directory: Path, shell: str, file: Path, home: Path) -> bool:
    """Start the shell that reads `file` as a new terminal would, and look at its PATH.

    False when it cannot tell (the shell is absent, or its startup hangs): the block is
    guarded, so adding it needlessly costs nothing and missing it costs the command.
    """
    login = file.name in {".profile", ".bash_profile"}
    environment = {
        key: os.environ[key] for key in ("USER", "LOGNAME", "LANG", "ZDOTDIR") if key in os.environ
    }
    environment.update(HOME=str(home), PATH=CLEAN_PATH, TERM="dumb")
    executable = shutil.which(shell)
    if not executable:
        return False
    try:
        output = subprocess.run(
            # `env` prints PATH colon-separated in every shell, fish included.
            [executable, "-lc" if login else "-ic", "env"],
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
            start_new_session=True,  # an interactive shell must not grab our terminal
        ).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired):
        return False
    paths = [line[5:] for line in output.splitlines() if line.startswith("PATH=")]
    wanted = os.path.normpath(str(directory))
    return any(os.path.normpath(entry) == wanted for entry in ":".join(paths).split(":") if entry)


def ensure_posix(directory: Path, home: Path | None = None) -> list[Path]:
    home = home or Path.home()
    changed: list[Path] = []
    for shell, path in [("sh", home / ".profile"), *interactive_files(home)]:
        if path.exists() and MARKER in path.read_text(encoding="utf-8", errors="ignore"):
            continue
        if fresh_shell_has(directory, shell, path, home):
            continue
        if append_block(path, MARKER, _snippet(directory, shell, home)):
            changed.append(path)
    return changed


def ensure_windows(directory: Path) -> bool:
    if sys.platform != "win32":  # narrows the winreg/ctypes API for type checkers
        raise RuntimeError("ensure_windows runs only on Windows")
    import ctypes
    import winreg

    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_READ | winreg.KEY_WRITE
    ) as key:
        try:
            current, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            current, kind = "", winreg.REG_EXPAND_SZ
        entries = [entry for entry in current.split(";") if entry]
        wanted = os.path.normcase(os.path.normpath(str(directory)))
        if any(
            os.path.normcase(os.path.normpath(os.path.expandvars(entry))) == wanted
            for entry in entries
        ):
            return False
        entries.append(str(directory))
        # REG_EXPAND_SZ keeps %USERPROFILE%-style entries working.
        winreg.SetValueEx(key, "Path", 0, max(kind, winreg.REG_EXPAND_SZ), ";".join(entries))
    HWND_BROADCAST, WM_SETTINGCHANGE, SMTO_ABORTIFHUNG = 0xFFFF, 0x001A, 0x0002
    ctypes.windll.user32.SendMessageTimeoutW(
        HWND_BROADCAST, WM_SETTINGCHANGE, 0, "Environment", SMTO_ABORTIFHUNG, 5000, None
    )
    return True


def ensure(directory: Path) -> str | None:
    """Put `directory` on PATH for future shells and this process; describe what changed."""
    if disabled():
        return None
    here = on_current_path(directory)
    if not here:
        os.environ["PATH"] = os.pathsep.join([str(directory), os.environ.get("PATH", "")])
    if current_platform() == "windows":
        if ensure_windows(directory):
            return f"added {directory} to your user PATH; open a new terminal to use it"
        return None
    changed = ensure_posix(directory)
    if changed:
        files = ", ".join(str(path) for path in changed)
        reload = "" if here else "; open a new terminal, or run: exec $SHELL"
        return f"added {directory} to PATH in {files}{reload}"
    return None
