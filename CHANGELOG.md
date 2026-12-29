# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

## [0.12.1] - 2026-12-29

### Fixed

- zsh: `sudo TOOL` completes installed commands even when a plugin (carapace) completes `sudo`.

## [0.12.0] - 2026-12-29

### Added

- Installed commands work under `sudo` and in root shells on Linux. Ownbox links each launcher
  into `/usr/local/bin` and, as root, uses the shelf of the person who installed it. The tool
  runs as root; managing the shelf under sudo runs as its owner. `OWNBOX_NO_ROOT_COMMANDS=1`
  leaves `/usr/local/bin` alone.

## [0.11.3] - 2026-12-29

### Fixed

- zsh printed "command not found: complete" at startup when a dotfile syncer had copied the
  bash completion line into `.zshrc`. Scripts and startup lines now ignore the wrong shell.

## [0.11.2] - 2026-12-29

### Fixed

- `ownbox self-update` no longer ends with the old version overwriting the completion
  scripts the new version just wrote.

## [0.11.1] - 2026-12-29

### Fixed

- zsh: a completion plugin loaded lazily after Ownbox (carapace) no longer takes over
  installed commands that share a name with an unrelated program, such as `show`.

## [0.11.0] - 2026-12-29

### Added

- Tab completion for `ownbox` and for every installed command, in bash, zsh, fish and
  PowerShell: subcommands, flags, choices and descriptions. Tools need no changes. Ownbox
  reads each tool's argparse tree at install and update, or its help text or script when it
  does not use argparse, and hooks completion into the shells' startup files.
- `ownbox completions [NAME...]` shows where each command's completion comes from;
  `--refresh` rebuilds it. `OWNBOX_NO_COMPLETION=1` turns completion off.
- `ownbox doctor --fix` also sets up tab completion.

### Changed

- PATH setup asks each shell, started from a clean environment, whether it finds the launcher
  directory. It used to look at the running process, so installing from a session that
  happened to have the directory left new terminals without it.

## [0.10.0] - 2026-12-17

### Added

- `ownbox detect [PATH] [--write]` proposes the system dependencies a repository's code
  uses, with file:line evidence, and declares them in `ownbox.yaml` without reformatting it.
- `ownbox push` runs the author loop in one command: validate the manifest, declare and commit
  newly detected dependencies, push, refresh the catalog entry, update the installed copy.
- Optional dependencies (`optional: true`, `reason:`): asked at install, answers remembered
  per tool, skipped and listed when non-interactive; `--with NAME`, `--with-optional`, and
  `ownbox deps NAME --install --optional`. `detect --write` declares programs the code only
  checks for as optional.
- `ownbox help dev`: the guide for tool authors. `ownbox --help` points to it.
- More names mapped across package managers: cmake, wget, rsync, unzip, zstd, pkg-config,
  socat, pandoc, sox, tesseract, yt-dlp, espeak-ng.

## [0.9.0] - 2026-12-17

### Added

- `install.sh` (Linux, macOS) and `install.ps1` (Windows) bootstrap Ownbox without pipx:
  they install Git and Python 3.10+ through the system package manager when missing
  (installing Homebrew or scoop when a machine has no manager), clone Ownbox, build its
  venv and register it as an installed tool. Rerunning them upgrades; a pipx install is
  replaced. `--dry-run` previews.
- `ownbox self-update` updates Ownbox through the same path as every tool, so
  `ownbox rollback ownbox` works too.
- `dependencies` manifest field: system packages probed before setup, update and rollback,
  and installed through apt, dnf, pacman, zypper, apk, brew, winget, scoop or choco only
  when missing. Shown in the approval prompt; refused before cloning if unresolvable.
- `ownbox deps NAME|PATH [--install]` shows and satisfies a tool's dependencies.
- Ownbox puts its launcher directory on PATH on every platform (shell startup files, or the
  Windows user PATH); `ownbox doctor --fix` does it on demand. `OWNBOX_NO_MODIFY_PATH=1`
  opts out.

### Changed

- The repository's own manifest is named `ownbox` (was `ownbox-dev`) and runs
  `python -m ownbox`, so a running Ownbox on Windows can reinstall itself.
- `ownbox install` asks for approval inside `install()`, after the dependency plan is known.

## [0.7.0] - 2026-09-11

### Added

- `skill` manifest field installs one or more Claude Code skills into
  `~/.claude/skills` when a tool is installed. Accepts a single checkout-relative
  path or a list. On POSIX each skill is symlinked into the checkout, so
  `ownbox update` refreshes its content automatically; where symlinks are
  unavailable the directory is copied and stamped with a marker. Uninstall
  removes the skills, refusing to touch any directory Ownbox did not install.
- A tool may declare `skill` with no `command`: a skill-only repository installs
  its instructions and creates no launcher.
- `ownbox init --skill PATH` scaffolds a manifest that installs a skill, and
  `OWNBOX_SKILLS_DIR` overrides the skills destination (default `~/.claude/skills`).

## [0.6.0] - 2026-08-19

### Added

- `ownbox update-all` updates every installed tool in one pass. Failures are
  isolated per tool, incomplete installations are skipped, and the command
  exits non-zero if anything failed.
- `ownbox rollback NAME [STEPS]` reverts a tool to a previously installed
  revision, re-running that revision's update commands under the usual
  approval prompt. Also available as `NAME rollback`, a new reserved word.
- `ownbox set KEY VALUE` and `ownbox settings` for configuration, with the
  first setting: `keep-history` (default 5, `0` disables), controlling how
  many prior revisions per tool stay available to roll back to.
- Update history is recorded per tool and surfaced in `NAME info` as the
  available rollback targets.

### Fixed

- `save_owner()` no longer rewrites the whole config file; config writes now
  merge, so the catalog owner and settings can coexist.

### Added

- Installs and updates now record the checked-out commit SHA. `ownbox list`
  shows the short revision and `<tool> info` shows the full one.
- Configurable subprocess timeouts for git operations and tool-authored
  lifecycle commands, via `OWNBOX_CLONE_TIMEOUT` and `OWNBOX_COMMAND_TIMEOUT`.
- `install()` accepts an optional `approve_commands` callback, matching
  `update()` and `uninstall()`, so library callers can gate setup commands.
- Test coverage for the GitHub API client, which previously had none.
- `CONTRIBUTING.md`, this changelog, and README sections for licensing and
  troubleshooting.
- CI now runs mypy and reports coverage, and caches pip downloads.

### Fixed

- A failed setup command no longer orphans the checkout. The installation is
  recorded as `incomplete` before setup runs, so `ownbox uninstall` can always
  clean it up; previously the directory was left untracked and unremovable.
- `ownbox update` now fetches, reads the incoming manifest, and asks for
  approval *before* fast-forwarding. Declining leaves the checkout completely
  untouched; previously the pull had already happened.
- A missing `git` (or other executable) now reports a readable error naming the
  program instead of an unhandled traceback.
- `installed.json` and the catalog cache are written atomically, so a crash or
  concurrent run can no longer truncate them. A corrupt state file now raises a
  clear error naming the file.
- Manifest validation rejects unsupported `install.platforms` values and unknown
  keys (with a suggestion for near-misses) instead of silently ignoring them.

### Changed

- `<tool> info` now prints the same manifest detail as catalog `info`, and the
  two share one implementation.

## [0.5.1] - 2026-08-16

### Fixed

- Installed tools now run with the working directory of the caller (the
  directory the launcher was invoked from) instead of the tool's checkout
  directory.

## [0.5.0] - 2026-08-16

### Added

- Support for multiple launchers per tool: a manifest's top-level `commands`
  mapping creates one launcher per key, with all launchers sharing the same
  checkout and lifecycle commands.

## [0.4.0] - 2026-08-16

### Added

- `ownbox uninstall` / `TOOL uninstall` (alias `remove`) to remove an
  installed tool's launcher and checkout, with `--keep-files` to keep the
  checkout while unregistering the launcher.
- Native `install.update` and `install.remove` manifest fields so apps can
  provide their own update and cleanup commands instead of relying on
  `install.setup` alone.
- `-y`/`--yes` flags on `update`/`upgrade` and `uninstall`/`remove` to approve
  their lifecycle commands non-interactively.
- `ownbox init --update` and `ownbox init --remove` flags for generating
  manifests with native update/remove commands.

### Changed

- `ownbox info` now also prints a tool's update and remove commands, not just
  setup.
- `ownbox init` now defaults `install.platforms` to the current platform
  instead of always defaulting to `linux`.

## [0.2.0] - 2026-08-14

### Added

- Transparent command launchers: installing a tool creates a launcher command
  that routes ordinary arguments to the manifest's `command` while reserving
  `update`, `uninstall`, `info`, and `where` for Ownbox itself (bypassable
  with `--`).

## [0.1.0] - 2026-08-14

### Added

- Initial release of Ownbox: `sync`, `search`, `info`, `install`/`add`,
  `list`/`ls`, `update`/`upgrade`, `run`, `init`, and `doctor` commands for
  discovering, installing, and running tools from `ownbox.yaml` manifests in
  GitHub repositories.
