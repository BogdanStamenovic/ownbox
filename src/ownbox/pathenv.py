"""Keep Ownbox's launcher directory on PATH for future shells, on every platform.

POSIX shells read PATH from startup files, so Ownbox appends one marked block to
each startup file of a shell that is present. The block is guarded so sourcing
it twice does not duplicate the entry, and it is written once: an existing
marker means the file is left alone. Windows keeps PATH in the registry, so the
user PATH is extended there and the change is broadcast to running programs.
OWNBOX_NO_MODIFY_PATH=1 turns all of this off.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from .manifest import current_platform

MARKER = "# added by ownbox: launcher directory on PATH"


def disabled() -> bool:
    return os.environ.get("OWNBOX_NO_MODIFY_PATH", "").strip() not in {"", "0", "false", "no"}


def on_current_path(directory: Path) -> bool:
    wanted = os.path.normcase(os.path.normpath(str(directory)))
    return any(
        os.path.normcase(os.path.normpath(entry)) == wanted
        for entry in os.environ.get("PATH", "").split(os.pathsep)
        if entry
    )


def _posix_targets(home: Path) -> list[tuple[Path, str]]:
    """Startup files to touch, each with the snippet syntax it needs."""
    targets: list[tuple[Path, str]] = [(home / ".profile", "sh")]
    if (home / ".bashrc").exists() or shutil.which("bash"):
        targets.append((home / ".bashrc", "sh"))
    # macOS login shells read .bash_profile instead of .profile when it exists.
    if (home / ".bash_profile").exists():
        targets.append((home / ".bash_profile", "sh"))
    zdotdir = Path(os.environ.get("ZDOTDIR", home))
    if (zdotdir / ".zshrc").exists() or shutil.which("zsh"):
        targets.append((zdotdir / ".zshrc", "sh"))
    if shutil.which("fish") or (home / ".config/fish").is_dir():
        targets.append((home / ".config/fish/conf.d/ownbox.fish", "fish"))
    return targets


def _snippet(directory: Path, syntax: str, home: Path) -> str:
    try:
        shown = "$HOME/" + directory.relative_to(home).as_posix()
    except ValueError:
        shown = str(directory)
    if syntax == "fish":
        return f"{MARKER}\nfish_add_path -g {shown}\n"
    return (
        f'\n{MARKER}\ncase ":$PATH:" in *":{shown}:"*) ;; *) export PATH="{shown}:$PATH" ;; esac\n'
    )


def ensure_posix(directory: Path, home: Path | None = None) -> list[Path]:
    home = home or Path.home()
    changed: list[Path] = []
    for path, syntax in _posix_targets(home):
        existing = path.read_text(encoding="utf-8", errors="ignore") if path.exists() else ""
        if MARKER in existing:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(_snippet(directory, syntax, home))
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
    if current_platform() != "windows" and on_current_path(directory):
        # Already configured by the user's own dotfiles; never touch them then.
        return None
    if not on_current_path(directory):
        os.environ["PATH"] = os.pathsep.join([str(directory), os.environ.get("PATH", "")])
    if current_platform() == "windows":
        if ensure_windows(directory):
            return f"added {directory} to your user PATH; open a new terminal to use it"
        return None
    changed = ensure_posix(directory)
    if changed:
        files = ", ".join(str(path) for path in changed)
        return f"added {directory} to PATH in {files}; open a new shell (or source it)"
    return None
