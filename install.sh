#!/bin/sh
# Ownbox installer for Linux and macOS. Windows uses install.ps1.
#
#   curl -fsSL https://raw.githubusercontent.com/BogdanStamenovic/ownbox/main/install.sh | sh
#   curl -fsSL .../install.sh | sh -s -- --dry-run      # show what it would do
#
# It installs git and Python >= 3.10 through the system package manager when they
# are missing (installing Homebrew first on a Mac that has none), clones Ownbox
# into its own tools directory, builds a virtual environment, and registers
# Ownbox as an installed tool, so `ownbox self-update` and `ownbox rollback
# ownbox` work like they do for any other tool. Rerunning it upgrades in place.
# An existing pipx installation of Ownbox is removed and replaced.
#
# Environment:
#   OWNBOX_REPO            GitHub OWNER/NAME to install from (default BogdanStamenovic/ownbox)
#   OWNBOX_REF             branch or tag to install (default: the repository's default branch)
#   OWNBOX_SOURCE          git URL or local path to clone instead of github.com/$OWNBOX_REPO
#   OWNBOX_BIN_DIR         launcher directory (default ~/.local/bin)
#   OWNBOX_NO_MODIFY_PATH  set to 1 to leave shell startup files alone
#   OWNBOX_NO_COMPLETION   set to 1 to skip tab completion
#   OWNBOX_NO_ROOT_COMMANDS  set to 1 to not link commands into /usr/local/bin for sudo
#   OWNBOX_NO_GH           set to 1 to skip installing the GitHub CLI

set -eu

REPO=${OWNBOX_REPO:-BogdanStamenovic/ownbox}
REF=${OWNBOX_REF:-}
SOURCE=${OWNBOX_SOURCE:-https://github.com/$REPO.git}
DATA_DIR=${XDG_DATA_HOME:-$HOME/.local/share}/ownbox
DEST=$DATA_DIR/tools/ownbox
BIN_DIR=${OWNBOX_BIN_DIR:-$HOME/.local/bin}
DRY_RUN=0

for arg in "$@"; do
    case $arg in
        --dry-run | -n) DRY_RUN=1 ;;
        -h | --help)
            sed -n '2,22p' "$0" 2>/dev/null | sed 's/^# \{0,1\}//'
            exit 0
            ;;
        *)
            echo "ownbox installer: unknown argument: $arg" >&2
            exit 2
            ;;
    esac
done

say() { printf '==> %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die() {
    printf 'error: %s\n' "$*" >&2
    exit 1
}

# Run a command, or only print it under --dry-run.
run() {
    printf '  $ %s\n' "$*"
    [ "$DRY_RUN" = 1 ] && return 0
    "$@"
}

have() { command -v "$1" >/dev/null 2>&1; }

OS=$(uname -s)
case $OS in
    Linux) PLATFORM=linux ;;
    Darwin) PLATFORM=darwin ;;
    MINGW* | MSYS* | CYGWIN*)
        die "this is Windows; run install.ps1 from PowerShell instead:
  irm https://raw.githubusercontent.com/$REPO/main/install.ps1 | iex"
        ;;
    *) die "unsupported system: $OS (Ownbox supports Linux, macOS and Windows)" ;;
esac

# --- privilege -----------------------------------------------------------------

SUDO=
if [ "$(id -u)" != 0 ]; then
    if have sudo; then
        SUDO=sudo
    elif have doas; then
        SUDO=doas
    else
        SUDO=none
    fi
fi

as_root() {
    case $SUDO in
        none) die "installing system packages needs root, and neither sudo nor doas exists; install them yourself: $*" ;;
        '') run "$@" ;;
        *) run "$SUDO" "$@" ;;
    esac
}

# --- package manager ---------------------------------------------------------------

find_brew() {
    for candidate in brew /opt/homebrew/bin/brew /usr/local/bin/brew /home/linuxbrew/.linuxbrew/bin/brew; do
        if have "$candidate" || [ -x "$candidate" ]; then
            BREW=$candidate
            return 0
        fi
    done
    return 1
}

PM=
if [ "$PLATFORM" = darwin ]; then
    if ! find_brew; then
        say "Homebrew is not installed; installing it (https://brew.sh)"
        if [ "$DRY_RUN" = 1 ]; then
            # shellcheck disable=SC2016  # printed literally on purpose
            printf '  $ /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"\n'
            BREW=brew
        else
            # Without a terminal the Homebrew installer would stop at its "press RETURN" prompt.
            [ -t 0 ] || export NONINTERACTIVE=1
            /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
            find_brew || die "Homebrew installed but brew was not found"
        fi
    fi
    [ "$DRY_RUN" = 1 ] || eval "$("$BREW" shellenv)"
    PM=brew
else
    for candidate in apt-get dnf pacman zypper apk; do
        if have "$candidate"; then
            PM=$candidate
            break
        fi
    done
    if [ -z "$PM" ] && find_brew; then
        PM=brew
    fi
fi

APT_UPDATED=0
pm_install() {
    case $PM in
        apt-get)
            if [ "$APT_UPDATED" = 0 ]; then
                as_root env DEBIAN_FRONTEND=noninteractive apt-get update
                APT_UPDATED=1
            fi
            as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y "$@"
            ;;
        dnf) as_root dnf install -y "$@" ;;
        pacman)
            # A fresh system (or container) has no sync database yet. Syncing it then is
            # safe; syncing an existing one without upgrading would be a partial upgrade.
            if ! ls /var/lib/pacman/sync/*.db >/dev/null 2>&1; then
                as_root pacman -Sy --noconfirm
            fi
            as_root pacman -S --needed --noconfirm "$@"
            ;;
        zypper) as_root zypper --non-interactive install "$@" ;;
        apk) as_root apk add "$@" ;;
        brew) run "$BREW" install "$@" ;;
        *) die "no supported package manager found; install these yourself and rerun: $*" ;;
    esac
}

# --- git ---------------------------------------------------------------------------

if ! have git; then
    say "installing git"
    pm_install git
fi

# --- python >= 3.10 with venv ----------------------------------------------------------

PYTHON=
python_ok() {
    "$1" -c 'import sys, venv, ensurepip; sys.exit(sys.version_info < (3, 10))' >/dev/null 2>&1
}
find_python() {
    for candidate in python3 python3.14 python3.13 python3.12 python3.11 python3.10 python; do
        if have "$candidate" && python_ok "$candidate"; then
            PYTHON=$(command -v "$candidate")
            return 0
        fi
    done
    if [ "$PM" = brew ] && [ "$DRY_RUN" = 0 ]; then
        for candidate in "$("$BREW" --prefix)"/opt/python@3.*/bin/python3.*; do
            case $candidate in *-config) continue ;; esac
            if [ -x "$candidate" ] && python_ok "$candidate"; then
                PYTHON=$candidate
                return 0
            fi
        done
    fi
    return 1
}

if ! find_python; then
    say "installing Python 3.10+ with venv support"
    case $PM in
        apt-get) pm_install python3 python3-venv ;;
        dnf) pm_install python3 ;;
        pacman) pm_install python ;;
        # Leap's python3 is 3.6; python311 exists on Leap and Tumbleweed alike.
        zypper) pm_install python311 ;;
        apk) pm_install python3 ;;
        brew) pm_install python@3.12 ;;
        *) pm_install python3 ;;
    esac
    if [ "$DRY_RUN" = 1 ]; then
        PYTHON=python3
    else
        find_python || die "the package manager installed Python, but no Python >= 3.10 with venv is usable; install one and rerun"
    fi
fi
say "using Python: $PYTHON"

# --- GitHub CLI (optional) -----------------------------------------------------------------

if [ "${OWNBOX_NO_GH:-0}" != 1 ] && ! have gh; then
    say "installing the GitHub CLI (used for private repositories; OWNBOX_NO_GH=1 skips)"
    case $PM in
        pacman | apk) gh_pkg=github-cli ;;
        *) gh_pkg=gh ;;
    esac
    # Older distributions do not package gh; Ownbox works without it for public repos.
    (pm_install "$gh_pkg") || warn "could not install the GitHub CLI; public repositories still work"
fi

# --- checkout ----------------------------------------------------------------------------------

if [ -d "$DEST/.git" ]; then
    say "updating the existing checkout at $DEST"
    run git -C "$DEST" fetch --quiet origin ${REF:+"$REF"}
    run git -C "$DEST" merge --ff-only --quiet FETCH_HEAD
else
    if [ -e "$DEST" ]; then
        die "$DEST exists but is not a git checkout; move it away and rerun"
    fi
    say "cloning $SOURCE into $DEST"
    run mkdir -p "$(dirname "$DEST")"
    run git clone --quiet ${REF:+--branch "$REF"} "$SOURCE" "$DEST"
fi

if [ ! -x "$DEST/.venv/bin/python" ] || ! python_ok "$DEST/.venv/bin/python"; then
    say "creating the virtual environment"
    run "$PYTHON" -m venv --clear "$DEST/.venv"
fi
say "installing Ownbox into it"
run "$DEST/.venv/bin/python" -m pip install --quiet --disable-pip-version-check -e "$DEST"

# --- replace a pipx installation ---------------------------------------------------------------

if have pipx && pipx list --short 2>/dev/null | grep -q '^ownbox '; then
    say "removing the old pipx installation of Ownbox"
    run pipx uninstall ownbox
fi
# A launcher pipx left behind (or a copy of one) still points at the deleted venv.
if [ -f "$BIN_DIR/ownbox" ] && ! grep -q 'generated by ownbox' "$BIN_DIR/ownbox" 2>/dev/null &&
    grep -q 'pipx' "$BIN_DIR/ownbox" 2>/dev/null; then
    run rm -f "$BIN_DIR/ownbox"
fi

# --- register Ownbox as its own tool -------------------------------------------------------------

say "registering Ownbox as an installed tool"
export OWNBOX_BIN_DIR="$BIN_DIR"
run "$DEST/.venv/bin/python" -m ownbox _adopt-self "$DEST" "$REPO"

if [ "$DRY_RUN" = 0 ]; then
    # Another ownbox earlier on PATH would shadow the new one.
    for other in $(which -a ownbox 2>/dev/null || true); do
        if [ "$other" != "$BIN_DIR/ownbox" ] && ! grep -q 'generated by ownbox' "$other" 2>/dev/null; then
            warn "another ownbox is on PATH and may shadow this one: $other"
        fi
    done
    "$DEST/.venv/bin/python" -m ownbox --version
fi

if [ "$DRY_RUN" = 1 ]; then
    echo
    echo "Dry run: nothing was changed."
    exit 0
fi

cat <<EOF

Ownbox is installed. Open a new terminal (or run: exec \$SHELL), then:
  gh auth login          # once, for private repositories and higher API limits
  ownbox sync            # read your repositories
  ownbox search          # see what you can install
Upgrade later with: ownbox self-update
EOF
