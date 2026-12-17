"""Work out which system dependencies a repository needs, and declare them.

Detection is deliberately conservative. A false positive makes every install of
the tool pull in a package nobody needs, so Ownbox proposes only executables from
a curated list (each one already mapped to every package manager in deps.KNOWN),
and only on evidence that the tool actually runs them: a project file at the
root, a lifecycle or entry command in ownbox.yaml, a command position in a shell
script, or a quoted name on a line that spawns a process in Python, JS/TS, Go or
Rust source. Every proposal carries that evidence as file:line, so it can be
checked by eye. Detection never removes a declared dependency.
"""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .deps import KNOWN
from .manifest import Manifest, ManifestError

# Executable name -> dependency name. Everything in KNOWN detects as itself.
ALIASES = {
    "ffprobe": "ffmpeg",
    "python3": "python",
    "nodejs": "node",
    "npx": "npm",
    "rustc": "cargo",
    "rustup": "cargo",
    "uvx": "uv",
    "pkgconf": "pkg-config",
    "espeak": "espeak-ng",
}
EXECUTABLES = {name: name for name in KNOWN} | ALIASES

# git is how Ownbox got the checkout in the first place; declaring it is noise.
IMPLICIT = {"git"}

# Where a dependency of the *installed tool* cannot be: tests, benchmarks, dev-only
# scripts, build output, vendored code, virtual environments. The bench/dev/e2e/testbed
# names came from a pass over 61 real repos (2026-12-18), where they were the main
# source of false "required" findings (make, rsync, curl only used by a dev script).
SKIP_DIRS = {
    ".git",
    ".venv",
    "venv",
    "env",
    "node_modules",
    "target",
    "dist",
    "build",
    "__pycache__",
    "vendor",
    "third_party",
    "tests",
    "test",
    "testbed",
    "e2e",
    "wiretest",
    "fixtures",
    "bench",
    "benchmarks",
    "dev",
    "spec",
    "examples",
    "docs",
    ".github",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
}
MAX_FILE_BYTES = 1_000_000
MAX_FILES = 5000

PROJECT_FILES = {
    "pyproject.toml": "python",
    "setup.py": "python",
    "requirements.txt": "python",
    "package.json": "node",
    "go.mod": "go",
    "Cargo.toml": "cargo",
}

SPAWN_HINT = {
    ".py": re.compile(
        r"subprocess|Popen|check_output|check_call|\brun\(|shutil\.which|os\.system|os\.exec|"
        r"create_subprocess"
    ),
    ".js": re.compile(r"spawn|exec(File|Sync)?\(|execa|child_process|\$`"),
    ".go": re.compile(r"exec\.(Command|LookPath)"),
    ".rs": re.compile(r"Command::new|which\("),
}
SPAWN_HINT[".ts"] = SPAWN_HINT[".mjs"] = SPAWN_HINT[".cjs"] = SPAWN_HINT[".js"]
# A line matching only this checks for a program rather than running it.
PRESENCE_ONLY = re.compile(r"shutil\.which|exec\.LookPath|\bwhich\(")
RUNS = re.compile(
    r"subprocess|Popen|check_output|check_call|\brun\(|os\.system|os\.exec|create_subprocess|"
    r"spawn|exec(File|Sync)?\(|execa|exec\.Command\b|Command::new|\$`"
)
QUOTED = re.compile(r"""["'`]([A-Za-z0-9][A-Za-z0-9._+-]*)["'`\s]""")
HEREDOC = re.compile(r"(?<!<)<<-?(?!<)\s*['\"]?(\w+)['\"]?")
HEREDOC_RUNS = re.compile(r"\b(?:sh|bash|zsh|ssh|su|nspawn|exec)\b")
SHELL_SUFFIXES = {".sh", ".bash", ".zsh"}
# Words in command position: start of a line or after a separator or $( .
SHELL_COMMAND = re.compile(
    r"(?:^|[|;&(]|\$\(|\bthen\b|\bdo\b|\bexec\b|\bsudo\b)\s*([A-Za-z0-9][A-Za-z0-9._+-]*)"
)


@dataclass
class Finding:
    name: str
    evidence: list[str] = field(default_factory=list)
    # False while the only evidence is a presence check (shutil.which, LookPath),
    # which usually guards an optional feature: shown, never auto-declared.
    strong: bool = False
    # Code looks the program up (shutil.which) without running it on that line:
    # the signature of an optional feature, so it is declared `optional: true`.
    checked: bool = False


@dataclass
class Report:
    declared: set[str]
    findings: dict[str, Finding]

    @property
    def new(self) -> list[Finding]:
        return [
            f for name, f in sorted(self.findings.items()) if name not in self.declared and f.strong
        ]

    @property
    def optional(self) -> list[Finding]:
        return [f for f in self.maybe if f.checked]

    @property
    def maybe(self) -> list[Finding]:
        return [
            f
            for name, f in sorted(self.findings.items())
            if name not in self.declared and not f.strong
        ]


def _add(findings: dict[str, Finding], executable: str, where: str, strong: bool = True) -> None:
    name = EXECUTABLES.get(executable)
    if not name or name in IMPLICIT:
        return
    finding = findings.setdefault(name, Finding(name))
    finding.strong = finding.strong or strong
    if len(finding.evidence) < 5 and where not in finding.evidence:
        finding.evidence.append(where)


def _files(root: Path) -> Iterator[Path]:
    count = 0
    stack = [root]
    while stack:
        directory = stack.pop()
        try:
            entries = sorted(directory.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.is_symlink():
                continue
            if entry.is_dir():
                if entry.name not in SKIP_DIRS and not entry.name.startswith("."):
                    stack.append(entry)
                continue
            count += 1
            if count > MAX_FILES:
                return
            yield entry


def _command_words(command: str) -> list[str]:
    words = []
    for part in re.split(r"&&|\|\||[|;]", command):
        try:
            tokens = shlex.split(part, posix=True)
        except ValueError:
            tokens = part.split()
        while tokens and ("=" in tokens[0] or tokens[0] in {"sudo", "env", "exec", "command"}):
            tokens.pop(0)
        # A path-qualified program (.venv/bin/python, ./build.sh) lives in the
        # checkout, not on the system, so only bare names are evidence.
        if tokens and "/" not in tokens[0] and "\\" not in tokens[0]:
            words.append(tokens[0])
    return words


def _is_shell_script(path: Path, head: str) -> bool:
    if path.suffix in SHELL_SUFFIXES:
        return True
    first = head.split("\n", 1)[0]
    return first.startswith("#!") and any(sh in first for sh in ("sh", "bash", "zsh"))


def _scan_file(path: Path, rel: str, findings: dict[str, Finding]) -> None:
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return
    if _is_shell_script(path, text[:200]):
        terminator = None
        for number, line in enumerate(text.splitlines(), 1):
            if terminator is not None:
                if line.strip() == terminator:
                    terminator = None
                continue
            stripped = line.split("#", 1)[0] if not line.lstrip().startswith("#!") else ""
            heredoc = HEREDOC.search(stripped)
            # A heredoc body is text (help output, a config file) unless a shell reads it:
            # "cat <<EOF ... gh auth login" in an installer's closing message is not a use.
            if heredoc and not HEREDOC_RUNS.search(stripped[: heredoc.start()]):
                terminator = heredoc.group(1)
            for match in SHELL_COMMAND.finditer(stripped):
                _add(findings, match.group(1), f"{rel}:{number}")
        return
    hint = SPAWN_HINT.get(path.suffix)
    if hint is None:
        return
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith(("#", "//")) or not hint.search(line):
            continue
        strong = not (PRESENCE_ONLY.search(line) and not RUNS.search(line))
        for match in QUOTED.finditer(line + " "):
            _add(findings, match.group(1), f"{rel}:{number}", strong)
            name = EXECUTABLES.get(match.group(1))
            if not strong and name in findings:
                findings[name].checked = True


def detect(root: Path, manifest: Manifest | None = None) -> Report:
    findings: dict[str, Finding] = {}
    for filename, name in PROJECT_FILES.items():
        if (root / filename).is_file():
            finding = findings.setdefault(name, Finding(name))
            finding.evidence.append(filename)
            finding.strong = True
    # A lockfile shows what the developer uses, not what an install runs.
    if (root / "uv.lock").is_file():
        _add(findings, "uv", "uv.lock", strong=False)
    if manifest is not None:
        commands = [*manifest.setup, *manifest.update, *manifest.remove]
        commands += list(manifest.entry_commands().values())
        for command in commands:
            for word in _command_words(command):
                _add(findings, word, f"ownbox.yaml: {command}")
    for path in _files(root):
        _scan_file(path, path.relative_to(root).as_posix(), findings)

    declared: set[str] = set()
    if manifest is not None:
        for dep in manifest.dependencies:
            declared.add(dep.name)
            if dep.command:
                declared.add(EXECUTABLES.get(dep.command, dep.command))
    return Report(declared=declared, findings=findings)


DEPENDENCIES_LINE = re.compile(r"^dependencies:[ \t]*(\[\s*\])?[ \t]*(#.*)?$")


def _entry(name: str, optional: bool) -> str:
    return f"{{name: {name}, optional: true}}" if optional else name


def add_to_manifest_text(text: str, names: list[str], optional: list[str] | None = None) -> str:
    """Append `names` to the dependencies list without reformatting the file.

    A YAML round trip would drop comments and reorder keys in a file a person
    maintains, so the new entries are spliced in as text and the result is
    re-parsed by the caller.
    """
    entries = [_entry(name, False) for name in names] + [
        _entry(name, True) for name in optional or []
    ]
    if not entries:
        return text
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    for index, line in enumerate(lines):
        match = DEPENDENCIES_LINE.match(line.rstrip("\r\n"))
        if not match:
            continue
        if match.group(1):  # `dependencies: []`
            lines[index] = "dependencies:\n"
        end = index + 1
        indent = "  "
        while end < len(lines):
            current = lines[end]
            if current.strip() and not current[0].isspace() and not current.startswith("-"):
                break
            if current.lstrip().startswith("- ") and indent == "  ":
                indent = current[: len(current) - len(current.lstrip())]
            end += 1
        # Insert after the last non-blank line of the block, not after trailing blanks.
        while end > index + 1 and not lines[end - 1].strip():
            end -= 1
        new_lines = [f"{indent}- {entry}\n" for entry in entries]
        return "".join(lines[:end] + new_lines + lines[end:])
    if any(re.match(r"^dependencies\s*:", line) for line in lines):
        raise ManifestError(
            "ownbox.yaml has a dependencies key Ownbox cannot edit safely (flow style?); "
            "add these by hand: " + ", ".join(entries)
        )
    block = "\ndependencies:\n" + "".join(f"  - {entry}\n" for entry in entries)
    return "".join(lines) + block


def write_dependencies(
    manifest_path: Path, names: list[str], optional: list[str] | None = None
) -> bool:
    """Add `names` (and `optional` ones) to ownbox.yaml; True if it changed. Validates first."""
    optional = optional or []
    if not names and not optional:
        return False
    original = manifest_path.read_text(encoding="utf-8")
    updated = add_to_manifest_text(original, names, optional)
    data = yaml.safe_load(updated)
    parsed = Manifest.from_dict(data) if isinstance(data, dict) else None
    if parsed is None or not {*names, *optional} <= {dep.name for dep in parsed.dependencies}:
        raise ManifestError("adding dependencies produced an invalid ownbox.yaml; nothing written")
    manifest_path.write_text(updated, encoding="utf-8")
    return True
