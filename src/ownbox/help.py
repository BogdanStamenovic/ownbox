"""Long-form help topics: `ownbox help TOPIC`.

`dev` is the contract for anyone (person or agent) making a repository
installable. It lives in the package rather than only in the README so that
whatever Ownbox is installed carries the guide matching its own behaviour.
"""

from __future__ import annotations

DEV = """\
OWNBOX FOR TOOL AUTHORS  (ownbox help dev)

An Ownbox tool is a GitHub repository with an ownbox.yaml at its root. Ownbox
clones it, runs its lifecycle commands, and puts a launcher for it on PATH.
The installer does the whole job: a wrapper plus a README saying "now run X"
does not count.

THE LOOP
  ownbox init --command '.venv/bin/python -m mytool' \\
              --setup 'python -m venv .venv' \\
              --setup '.venv/bin/python -m pip install -e .'
  ownbox detect --write      declare the system packages the code uses
  ownbox deps ./ownbox.yaml  check they are satisfiable on this machine
  ownbox push                validate, declare new deps, push, refresh the
                             catalog, update the installed copy
  ownbox install mytool      first install (later pushes update it)

  ownbox push is the one command to run after every change. It commits only
  ownbox.yaml changes it makes itself; commit your own work first. On a branch
  other than the default it pushes and stops there.

MANIFEST
  schema: 1
  name: mytool                       launcher name; letters, digits, . _ -
  description: One plain sentence.   searchable
  tags: [cli, python]
  install:
    platforms: [linux, darwin, windows]
    setup:  [...]                    fresh clone -> working
    update: [...]                    a real upgrade (else setup is rerun)
    remove: [...]                    undo what setup created
  command: .venv/bin/python -m mytool       or `commands:` for several launchers
  skill: skills/mytool                      optional Claude Code skill dir(s)
  dependencies: [ffmpeg, node]              system packages, see below

  Any lifecycle field and `command` may be a mapping by platform:
    setup: {linux: [...], darwin: [...], windows: [...], default: [...]}

LIFECYCLE CONTRACT
  setup    Everything from fresh clone to working: language dependencies
           (venv, npm ci), config, data directories, services and units.
  update   Everything a real upgrade needs: rebuild dependencies, run
           migrations, restart services. It MUST keep user data and MUST be
           idempotent: `ownbox rollback` reruns an OLDER revision's update on
           data that may already be migrated forward.
  remove   Undo what setup created. Deleting user data is optional: ask when
           stdin is a TTY; without one, keep it and print what was kept.
  All three run through the shell with the checkout as working directory,
  for at most 30 minutes each. They inherit the terminal, so guard every
  prompt with a TTY check, or a non-interactive `--yes` run hangs.
  An update whose commit did not change is skipped entirely.

DEPENDENCIES
  System packages (ffmpeg, tesseract, node, cmake) go under `dependencies:`.
  pip/npm/cargo packages stay in setup: they belong to the checkout.
    dependencies:
      - ffmpeg                              probed with `command -v ffmpeg`
      - name: python
        check: python3 -c "import sys; sys.exit(sys.version_info < (3, 10))"
        packages: {apt: [python3, python3-venv], winget: Python.Python.3.12}
      - name: tmux
        optional: true                      asked at install, not required
        reason: lets wake inject reminders into tmux sessions
      - name: libcamera
        command: libcamera-hello            executable to probe
        packages: {apt: libcamera-apps, brew: null}   null = not available
        platforms: [linux]
  Before setup, update and rollback, Ownbox probes each one and installs only
  what is missing, with the machine's package manager (apt dnf pacman zypper
  apk brew winget scoop choco), after showing the command for approval.
  Bare names Ownbox maps across managers by itself: git gh python node npm
  ffmpeg curl jq sqlite3 go cargo uv rg tmux make cmake wget rsync unzip zstd
  pkg-config socat pandoc sox tesseract yt-dlp espeak-ng. Any other name needs
  `packages:` for winget at least.

  Optional dependencies are asked about one by one at install, with the
  reason shown. The answers are remembered per tool, so an update asks only
  about optional dependencies that are new. Without a terminal (or with
  --yes) they are skipped and listed; --with NAME or --with-optional picks
  them non-interactively; `ownbox deps NAME --install --optional` later.
  A failed optional install warns and does not fail the install.

  ownbox detect [PATH]          what the code uses, with file:line evidence
  ownbox detect --write         add the new ones to ownbox.yaml (comments kept)
  A program the code only checks for (shutil.which) is an optional feature:
  --write declares it `optional: true`; add a `reason:` by hand. A lockfile
  alone (uv.lock) is a "maybe": it shows what the developer uses, not what
  install runs, so it is never written.

TAB COMPLETION
  Free, in bash, zsh, fish and PowerShell; there is nothing to declare. After
  setup, update and rollback Ownbox runs `TOOL --help` and caches what it learns:
  with argparse the exact parser tree, otherwise whatever the help text shows.
  So `--help` must print help and exit, without side effects.
  ownbox completions NAME             where a tool's completion came from
  ownbox completions NAME --refresh   rebuild it after a local change

CHECKLIST FOR A NEW TOOL
  [ ] ownbox.yaml with setup, update and remove
  [ ] ownbox detect --write; review what it added
  [ ] update keeps data and is safe to rerun on newer data
  [ ] --help works at once; `ownbox completions NAME` does not say "none"
  [ ] every prompt in a lifecycle command is guarded by a TTY check
  [ ] fresh `ownbox install` works, and `ownbox update --force` on a
      populated install keeps its data
  [ ] README: what it is, install (`ownbox install NAME`), usage, limitations
  [ ] ownbox push

MORE
  ownbox info NAME     a tool's manifest as the catalog sees it
  ownbox deps NAME     dependency status on this machine
  ownbox doctor        git, gh, package manager, PATH, GitHub login
  README: https://github.com/BogdanStamenovic/ownbox
"""

TOPICS = {"dev": DEV}
