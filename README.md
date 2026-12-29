# Ownbox

Ownbox turns your GitHub account into a searchable personal tool shelf. Every repository is
searchable and cloneable immediately. Put a small `ownbox.yaml` manifest in a repository to
also teach Ownbox how to set it up and which executable receives its arguments.

It works on Linux, macOS, and Windows with public and private repositories and has no server or central registry.
Your GitHub account is the source of truth; the local catalog is just a fast cache.

## Install

Linux and macOS:

```bash
curl -fsSL https://raw.githubusercontent.com/BogdanStamenovic/ownbox/main/install.sh | sh
```

Windows (PowerShell):

```powershell
irm https://raw.githubusercontent.com/BogdanStamenovic/ownbox/main/install.ps1 | iex
```

The installer needs nothing but a shell and a network connection. It:

1. finds the system package manager: apt, dnf, pacman, zypper or apk on Linux;
   Homebrew on macOS (installing Homebrew first if it is missing); winget on Windows,
   else scoop or Chocolatey, else it installs scoop, which needs no administrator rights;
2. installs Git and Python 3.10+ through it, only if they are missing (on openSUSE Leap,
   whose `python3` is 3.6, it installs `python311`), plus the GitHub CLI if it can;
3. clones Ownbox into its own tools directory and builds a virtual environment there;
4. registers Ownbox as an installed tool, so it updates and rolls back like any other;
5. puts the launcher directory on `PATH` (see [PATH](#path)).

Rerunning the installer upgrades in place. An existing `pipx` installation of Ownbox is
removed and replaced. Preview with `sh install.sh --dry-run` (or `$env:OWNBOX_DRY_RUN='1'`
on Windows). Then:

```bash
gh auth login            # once, for private repositories and higher API limits
ownbox sync
ownbox self-update       # later: update Ownbox itself
```

| Variable | Meaning |
| --- | --- |
| `OWNBOX_REPO` | `OWNER/NAME` to install from (default `BogdanStamenovic/ownbox`) |
| `OWNBOX_REF` | Branch or tag to install |
| `OWNBOX_SOURCE` | Git URL or local path to clone instead of GitHub |
| `OWNBOX_NO_MODIFY_PATH` | `1` leaves shell startup files and the Windows user PATH alone |
| `OWNBOX_NO_GH` | `1` skips installing the GitHub CLI |

For development:

```bash
git clone https://github.com/BogdanStamenovic/ownbox.git
cd ownbox
python -m venv .venv
.venv/bin/pip install -e '.[dev]'
```

On Windows PowerShell, use:

```powershell
.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

## Use

```bash
# Scan your GitHub repositories and read any ownbox.yaml files
ownbox sync

# Search everything or narrow it down
ownbox search
ownbox search raspberry pi
ownbox search camera

# Review and install a tool
ownbox info printcam
ownbox install printcam

# Installed tools become commands routed through Ownbox
ownbox list
printcam photo --output latest.jpg
printcam update
printcam info
ownbox uninstall printcam

# Update every installed tool in one pass
ownbox update-all

# Go back to the previous revision (or further back with a step count)
ownbox rollback printcam
ownbox rollback printcam 2
```

The first sync defaults to the GitHub account authenticated by `gh`. To use an organization
or another public account, run `ownbox sync --owner NAME`.

For your own account, sync also lists repositories you are a collaborator on and every
repository of the organizations you belong to (the `shared-repos` setting, on by default).
GitHub has no listing of "repositories I have committed to", so this is the closest set it
can enumerate. Shared tools appear as `OWNER/NAME` in `search`. When two owners use the same
name, a bare name means your own repository; use `OWNER/NAME` for the other. If none of the
clashing repositories is yours, a bare name is refused as ambiguous. Repositories whose name
cannot be a tool name (for example an organization's `.github` profile repository) are skipped
with a warning.

## Add a project

Run `ownbox init` in a repository. The entry command is required because it receives everything
that Ownbox does not handle itself:

```bash
ownbox init --command '.venv/bin/python -m printcam' \
  --setup 'python -m venv .venv' \
  --setup '.venv/bin/pip install -e .' \
  --update '.venv/bin/pip install -e .' \
  --remove '.venv/bin/python -m printcam cleanup'
```

You can also create `ownbox.yaml` yourself:

```yaml
schema: 1
name: printcam
description: Set up a small Linux print camera automatically.
tags: [camera, linux, raspberry-pi]

install:
  platforms: [linux, darwin, windows]
  setup:
    linux:
      - python -m venv .venv
      - .venv/bin/python -m pip install -e .
    darwin:
      - python -m venv .venv
      - .venv/bin/python -m pip install -e .
    windows:
      - python -m venv .venv
      - '.venv\Scripts\python.exe -m pip install -e .'

command:
  linux: .venv/bin/python -m printcam
  darwin: .venv/bin/python -m printcam
  windows: '.venv\Scripts\python.exe -m printcam'
```

Repositories that provide more than one executable can use `commands` instead.
Ownbox creates a launcher for every key, while all launchers share one checkout
and lifecycle:

```yaml
commands:
  fiotransfer:
    linux: ./ownbox.sh fiotransfer
    darwin: ./ownbox.sh fiotransfer
    windows: 'powershell.exe -File "$env:OWNBOX_TOOL_DIR\fiotransfer.ps1" fiotransfer'
  fioget:
    linux: ./ownbox.sh fioget
    darwin: ./ownbox.sh fioget
    windows: 'powershell.exe -File "$env:OWNBOX_TOOL_DIR\fiotransfer.ps1" fioget'
```

Tools run with the working directory from which the launcher (or `ownbox run`) was invoked.
Checkout-relative entry executables such as `.venv/bin/python` and `./ownbox.sh` are resolved
automatically. The checkout path is also available to entry commands as `OWNBOX_TOOL_DIR`.

`install.setup` may be either one list used everywhere or a mapping with `linux`, `darwin`,
`windows`, and optional `default` keys. `command` similarly accepts either one string or a
platform mapping. Use mappings whenever virtual-environment executable paths differ.

After installation, Ownbox creates `~/.local/bin/printcam` on Linux/macOS or
`%LOCALAPPDATA%\ownbox\bin\printcam.cmd` on Windows. The launcher always goes through Ownbox,
but normal arguments pass through to the configured command:

```text
printcam photo --output a.jpg  ->  .venv/bin/python -m printcam photo --output a.jpg
printcam --help                ->  .venv/bin/python -m printcam --help
printcam update                ->  Ownbox pulls and runs its update commands (or setup fallback)
printcam rollback              ->  Ownbox reverts the checkout to a previous revision
printcam info                  ->  Ownbox shows installation information
printcam where                 ->  Ownbox prints the checkout directory
printcam uninstall             ->  Ownbox removes the launcher and checkout
printcam remove                ->  Alias for uninstall, including app-native cleanup
```

Only `update`, `rollback`, `uninstall`, `remove`, `info`, and `where` are reserved. All other arguments pass through untouched.
If the underlying app itself needs one of those words, use `--` to bypass routing—for example,
`printcam -- update` passes `-- update` to PrintCAM.

Use `ownbox uninstall printcam --keep-files` to unregister the tool and remove its launcher
without deleting its checkout.

Apps can provide native update and removal commands alongside setup:

```yaml
install:
  setup: [python -m pip install -e .]
  update: [python -m pip install -U -e .]
  remove: [python -m printcam cleanup]
```

All three fields accept platform mappings. `ownbox update printcam` pulls with a fast-forward-only
Git update, then runs `install.update`. Older manifests without it continue to rerun
`install.setup`. `ownbox uninstall printcam` and `printcam remove` run `install.remove` before
removing the launcher and checkout. Ownbox displays lifecycle commands for approval; pass `--yes`
only for repositories you trust. If a remove command fails, Ownbox leaves the app installed.

### System dependencies

A tool that needs things from the operating system declares them, and Ownbox installs
whatever is missing through the machine's own package manager before setup, update or
rollback:

```yaml
dependencies:
  - ffmpeg                       # bare name: probed with `command -v ffmpeg`
  - node                         # well-known names map to each manager's package
  - name: python
    check: python3 -c "import sys; sys.exit(sys.version_info < (3, 10))"
    packages:
      apt: [python3, python3-venv]
      brew: python@3.12
      winget: Python.Python.3.12
  - name: libcamera
    command: libcamera-hello     # probe this executable instead of the name
    packages: {apt: libcamera-apps, brew: null}   # null: not available there
    platforms: [linux]           # only needed on these platforms
  - name: tmux
    optional: true               # a feature, not a requirement: asked at install
    reason: lets wake inject reminders into tmux sessions
```

**Optional dependencies** are asked about one by one when a tool is installed, with their
`reason`. The answers are stored with the installation, so `update` asks only about optional
dependencies that are new, and quietly reinstalls one you accepted earlier if it has gone
missing. Without a terminal, or with `--yes`, optional dependencies are skipped and listed;
`--with NAME` (repeatable) or `--with-optional` choose them non-interactively, and
`ownbox deps NAME --install --optional` installs them later. An optional dependency that
cannot be installed only produces a warning.

Each dependency is probed first: a `check` command exits 0, or else `command` (default: the
name) is on `PATH`. A satisfied dependency is never reinstalled. Missing ones become one
package-manager call (one per package for winget), shown in the same approval prompt as the
setup commands and run with `sudo` (or `doas`) on Linux when you are not root. Afterwards
Ownbox probes again, so a package that installs but provides nothing is an error rather
than a silent success. If anything cannot be installed here (no package known for this
manager, no `sudo`), Ownbox refuses before cloning or touching the checkout.

Supported managers: `apt`, `dnf`, `pacman`, `zypper`, `apk`, `brew`, `winget`, `scoop`,
`choco`. Set `OWNBOX_PACKAGE_MANAGER` to force one. Names Ownbox already maps across
managers: `git`, `gh`, `python`, `node`, `npm`, `ffmpeg`, `curl`, `jq`, `sqlite3`, `go`,
`cargo`, `uv`, `rg`, `tmux`, `make`; any other bare name is assumed to have the same
package name everywhere except winget, whose `Publisher.Package` ids must be given.

Dependencies are for the operating system. Language packages (pip, npm, cargo) belong in
`install.setup`, where they install into the tool's own checkout.

```bash
ownbox deps TOOL              # what is satisfied, what is missing, which package
ownbox deps TOOL --install    # install what is missing now
ownbox deps ./ownbox.yaml     # check a manifest you are writing
```

### Detecting dependencies

`ownbox detect` reads a repository and proposes the system packages its code uses, each with
the `file:line` that shows it:

```text
$ ownbox detect ~/data/morning-brief
new        espeak-ng    src/morning_brief/cli.py:116, src/morning_brief/voice.py:67
new        ffmpeg       src/morning_brief/cli.py:113, src/morning_brief/media.py:84, ...
new        python       pyproject.toml
```

Evidence is a project file at the root (`pyproject.toml` → python, `package.json` → node,
`go.mod` → go, `Cargo.toml` → cargo), a program in a lifecycle or entry command, a command
position in a shell script, or a quoted program name on a line that starts a process in
Python, JS/TS, Go or Rust. `tests/`, `bench/`, `dev/`, `e2e/`, `testbed/`, `fixtures/`, `docs/`, `examples/`, virtual environments and vendored
code are skipped. Only programs Ownbox already maps to every package manager are proposed,
because a false positive installs a package on every machine that installs the tool.
A program the code only looks up (`shutil.which`, `exec.LookPath`) guards an optional feature, so
`--write` declares it `optional: true`. A lockfile alone (`uv.lock`) is shown as "maybe" and
never written. `ownbox detect --write` adds the new ones to `ownbox.yaml` as text, so comments
and key order survive; it never removes anything.

## Publishing changes: `ownbox push`

Run in a tool's repository after committing a change:

```bash
ownbox push              # or: ownbox push --dry-run
```

1. validates `ownbox.yaml`;
2. runs `detect` and commits newly found dependencies to `ownbox.yaml` (only if you have no
   uncommitted edits of your own in that file; otherwise it writes them and stops for you to
   review);
3. `git push` (setting the upstream on a new branch), warning about uncommitted changes that
   are therefore not included;
4. on the default branch only: refreshes that repository's catalog entry and, if the tool is
   installed on this machine, runs `ownbox update` on it.

`--no-detect` skips step 2, `--no-update` the installed-copy update, `--yes` approves its update
commands. Pushing to GitHub is the one step that is not undoable, so `--dry-run` shows the
whole plan first.

`ownbox help dev` prints the full guide for tool authors: the manifest, the lifecycle contract,
dependencies, and a checklist for a new tool.

Commit the file to the repository's default branch and run `ownbox sync`. The repository was
already searchable; its new setup and entry command will now be available. No change to a central
registry is needed.

## Installing a Claude Code skill

A repository can carry one or more [Claude Code skills](https://docs.claude.com/en/docs/claude-code/skills)
and have Ownbox install them into `~/.claude/skills` alongside (or instead of) a command. Point
`skill` at the checkout-relative directory that holds a `SKILL.md`:

```yaml
schema: 1
name: local-image
description: Generate and edit images locally with FLUX on your own GPU.
install:
  platforms: [linux]
  setup:
    linux: [python install.py]     # set up the model server, weights, venv
command: bin/imagegen              # the executable the skill drives
skill: skills/local-image          # linked into ~/.claude/skills/local-image
```

`skill` accepts a single path or a list, so a "group" repository can install several skills at
once:

```yaml
skill:
  - skills/animate
  - skills/review-animations
```

On install, Ownbox symlinks each skill directory into `~/.claude/skills/<dir-name>`, so
`ownbox update` refreshes the skill's content for free. Where symlinks are unavailable (Windows
without the privilege) the directory is copied and stamped with a marker instead. The directory
name must match the skill's own `name:` frontmatter — that is what Claude Code loads it by.
Uninstalling the tool removes its skills, and Ownbox refuses to touch a skill directory it did
not install, so a hand-made skill of the same name is never clobbered.

A tool may declare `skill` with no `command` at all — a skill-only repository installs its
instructions and creates no launcher. Override the destination with `OWNBOX_SKILLS_DIR` (it
defaults to `~/.claude/skills` on every platform).

### Manifest fields

| Field | Required | Meaning |
| --- | --- | --- |
| `schema` | yes | Manifest version; currently `1` |
| `name` | yes | Unique CLI-friendly tool name |
| `description` | yes | Searchable one-line summary |
| `tags` | no | Search terms such as `python`, `cli`, or `raspberry-pi` |
| `homepage` | no | Project or documentation URL |
| `install.platforms` | no | Any of `linux`, `darwin`, or `windows` |
| `install.setup` | no | Setup-command list, or mapping by platform |
| `install.update` | no | Native update-command list, or mapping by platform |
| `install.remove` | no | Native cleanup-command list, or mapping by platform |
| `command` | one entry form required unless `skill` is set | Single entry command string, or mapping by platform |
| `commands` | one entry form required unless `skill` is set | Launcher-name map whose values are commands or platform mappings |
| `skill` | no | Checkout-relative path (or list of paths) to skill directories linked into `~/.claude/skills` |
| `dependencies` | no | System packages the tool needs; see [System dependencies](#system-dependencies) |

Lifecycle commands are code from the repository. Ownbox displays them and asks for confirmation
before running them. Use `--yes` only for repositories you trust.

## Updating and rolling back

`ownbox update NAME` fetches, shows you the update commands from the incoming revision,
and only fast-forwards the checkout once you approve them. Declining leaves the checkout
exactly as it was.

If the fetched commit is the one already installed, `update` does nothing: no merge, no
update commands, so no rebuild and no service restart. It says "already up to date at
<rev>" and exits 0. `ownbox update NAME --force` reruns the update commands anyway, and an
installation left incomplete by a failed run is always rerun.

`ownbox update-all` runs that over every installed tool. A tool that fails does not stop
the rest; incomplete installations are skipped, unchanged tools are counted as unchanged
and left alone, and the command exits non-zero if anything failed.

Ownbox records the commit each tool is on, so `ownbox list` shows the short revision and
`NAME info` shows the full one along with the revisions available to roll back to.

`ownbox rollback NAME [STEPS]` reverts to a previously installed revision, defaulting to
one step back. It re-runs that revision's update commands (with the same approval prompt)
so the checkout is rebuilt to match. Rollback is a `git reset --hard`, so it refuses to run
when tracked files have uncommitted changes unless you pass `--force`; untracked build
artifacts are left alone and do not block it.

Rolling back consumes history: after `ownbox rollback printcam 2`, those two entries are
gone and moving forward again is just `ownbox update printcam`.

## Settings

```bash
ownbox settings                  # show every setting and its current value
ownbox set keep-history 10       # keep 10 prior revisions per tool
```

| Setting | Default | Meaning |
| --- | --- | --- |
| `keep-history` | `5` | How many prior revisions per tool stay available to `ownbox rollback`. `0` disables history. |
| `shared-repos` | `true` | Sync also lists repositories you collaborate on or reach through an organization. `false` lists only repositories you own. Takes effect on the next `ownbox sync`. |

Settings are stored alongside the catalog owner in `config.yaml` in the config directory
described below. `keep-history` caps how many revisions Ownbox *remembers* as rollback
targets, not how much disk is used—the checkout is an ordinary git clone, so every revision
is present regardless.

## Where files go

- Tools: `$XDG_DATA_HOME/ownbox/tools` (usually `~/.local/share/ownbox/tools`)
- Launchers: `$OWNBOX_BIN_DIR` (usually `~/.local/bin`)
- Tab completion: `$XDG_DATA_HOME/ownbox/completions`
- Skills: `$OWNBOX_SKILLS_DIR` (usually `~/.claude/skills`)
- Catalog: `$XDG_CACHE_HOME/ownbox/catalog.json`
- Config: `$XDG_CONFIG_HOME/ownbox/config.yaml`

On Windows, tools and `.cmd` launchers default to `%LOCALAPPDATA%\ownbox`, the catalog is under
`%LOCALAPPDATA%\ownbox\cache`, and configuration is under `%APPDATA%\ownbox`. Add
`%LOCALAPPDATA%\ownbox\bin` to `PATH`, or set `OWNBOX_BIN_DIR` to a directory already on `PATH`.

### PATH

Launchers are only useful if their directory is on `PATH`, so Ownbox puts it there when the
installer runs, when a tool is installed, and on `ownbox doctor --fix`:

- **Linux and macOS:** each shell present is started from a clean environment and asked for its
  `PATH`. Where the directory is missing, one marked block is appended to the file that shell
  reads: `~/.profile`, `~/.bashrc`, `~/.bash_profile` (only if it exists), `~/.zshrc` and
  `~/.config/fish/conf.d/ownbox.fish` for the shells that are present. The block checks before
  adding, so sourcing it twice does not duplicate the entry, and a file that already has it is
  never touched again. Shells whose own configuration already provides it are left alone.
- **Windows:** the directory is appended to the user `Path` in the registry, and running
  programs are told the environment changed. New terminals see it; the current one does not.

`OWNBOX_NO_MODIFY_PATH=1` turns all of this off, including the startup-file line for tab
completion below.

### Tab completion

`ownbox` and every installed command complete in bash, zsh, fish and PowerShell: subcommands,
flags, allowed values, and (except in bash) a description of each. The tools do not have to do
anything. New terminals have it after the first install; a tool added later completes in
terminals opened after that.

When a tool is installed, updated or rolled back, Ownbox works out what it accepts and caches
that, so pressing Tab never runs the tool. `ownbox completions` shows which of these each
command got:

| Source | How | Quality |
| --- | --- | --- |
| `argparse` | runs `TOOL --help` with a module injected that writes the real parser tree and exits | exact, at every level |
| `help` | reads the text `--help` prints | commands and flags the text mentions |
| `script` | reads a shell or Node script's header comment and `case` labels without running it | command names, some flags |
| `none` | nothing usable found | file names and the launcher's own actions |

`--help` is only run when the program shows signs of handling it, so a script that ignores its
arguments is not started by accident. `ownbox completions --refresh` rebuilds everything, and
`OWNBOX_NO_COMPLETION=1` turns the feature off.

### Commands under sudo

On Linux, `sudo TOOL` works too. sudo ignores `~/.local/bin`, so every launcher gets a symlink in
`/usr/local/bin`; Ownbox adds and removes them as tools come and go. With passwordless sudo that
happens by itself, otherwise once through `ownbox doctor --fix`, which asks for the password. A
name that already belongs to a system program or to something else in `/usr/local/bin` is left
alone and reported.

- The tool runs as root **with root's home**, as any program under sudo does. A tool that keeps
  settings or data in your home starts empty there; `sudo HOME="$HOME" TOOL` uses yours, at the
  price of root-owned files in it.
- `sudo ownbox ...` and `sudo TOOL update` act as the person who owns the shelf, so nothing in
  a checkout ends up owned by root.
- Root then runs code that your account can change. That matters only where your account is not
  already an administrator; `OWNBOX_NO_ROOT_COMMANDS=1` turns the links off.

Run `ownbox doctor` if authentication or dependencies are not working.

## Troubleshooting

Run `ownbox doctor` first. It reports whether `git` and `gh` are on `PATH`, whether the
launcher directory is on `PATH`, and whether a GitHub login was found.

**GitHub authentication failures** ("no GitHub login found; run 'gh auth login' or set
GH_TOKEN"): Ownbox looks for a `GH_TOKEN` or `GITHUB_TOKEN` environment variable first,
then falls back to `gh auth token`. Run `gh auth login`, or export `GH_TOKEN`/`GITHUB_TOKEN`
with a personal access token, then retry.

**GitHub API rate limits**: unauthenticated requests to the GitHub API are limited to 60
requests per hour; an authenticated `gh` login or token raises that substantially. If
`ownbox sync` or `ownbox search --refresh` reports a GitHub API error, authenticate as
above and try again once the rate limit window resets.

**Other GitHub API errors**: Ownbox surfaces the GitHub API's own error message (for
example, an unknown owner or a network failure reaching `api.github.com`). Re-run
`ownbox doctor` to confirm connectivity and login state.

## Limitations

- **Tested platforms.** The Linux installer is exercised in fresh containers of Debian 12,
  Ubuntu 22.04, Fedora 41, Alpine 3.20, Arch and openSUSE Leap 15.6, as root and as a sudo
  user. macOS and Windows are exercised only on GitHub's hosted runners, which already
  ship Homebrew, Git and Python; the "no package manager at all" paths (installing Homebrew
  or scoop) have not been run on a bare machine.
- **Linux needs a package manager Ownbox knows.** NixOS, Gentoo, Void and Slackware are not
  supported for automatic dependencies; declare nothing and install by hand there.
- **Old distributions.** Where the system Python is older than 3.10 and the package manager
  offers nothing newer under a name Ownbox knows (Ubuntu 20.04, Debian 11), the installer
  stops and says so instead of building Python itself.
- **Detection is a screen, not a proof.** It finds programs started with a literal name; one
  built from a variable, or needed only by a library the tool imports (a Python package that
  shells out to ffmpeg), is missed. A shared library with no executable (libcamera, a `-dev`
  package) is never detected and must be declared by hand.
- **`ownbox push` is GitHub-and-default-branch shaped.** A non-GitHub remote or another branch
  is pushed, but the catalog and installed copy are left alone.
- **Dependency checks are presence checks.** Without a `check:`, "satisfied" means the
  executable is on `PATH`, whatever its version.
- **No uninstalling of dependencies.** `ownbox uninstall` never removes system packages, since
  other software may rely on them.
- **Completion is as good as its source.** Values only the tool knows at run time (task IDs, host
  names) are not completed; file names are offered instead. Click and Typer tools go through
  their help text, so only the first level completes. A tool that treats `--help` as data will
  act on it once per update.
- **PowerShell completion needs local scripts allowed.** Under the `Restricted` policy that is
  Windows PowerShell's default, Ownbox leaves the profile alone and says what to run.
- **sudo support is Linux only**, and needs `/usr/local/bin` in sudo's `secure_path` (the default
  on Arch, Debian and Ubuntu).
- **Windows PATH changes need a new terminal.** Windows offers no way to update the
  environment of shells that are already open.
- **Root for system packages.** On Linux, installing a dependency needs root through `sudo` or
  `doas`; in a non-interactive session that means passwordless sudo, or it fails with the
  exact command to run.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for how to set up a development environment, run
tests, and the manifest conventions to follow.

## License

Ownbox is released under the [MIT License](LICENSE).
