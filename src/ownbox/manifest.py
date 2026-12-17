from __future__ import annotations

import difflib
import platform
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

NAME_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


class ManifestError(ValueError):
    pass


SUPPORTED_PLATFORMS = {"linux", "darwin", "windows"}

TOP_LEVEL_KEYS = {
    "schema",
    "name",
    "description",
    "install",
    "commands",
    "command",
    "skill",
    "tags",
    "homepage",
    "dependencies",
    # Present when parsing the local cache index written by to_dict(), where
    # each tool entry carries its own "repo" alongside the manifest fields.
    "repo",
}

INSTALL_KEYS = {"setup", "update", "remove", "platforms"}

DEPENDENCY_KEYS = {"name", "command", "check", "packages", "platforms", "optional", "reason"}

# Package managers a dependency's `packages:` may name; deps.py knows how to drive each.
PACKAGE_MANAGERS = {"apt", "dnf", "pacman", "zypper", "apk", "brew", "winget", "scoop", "choco"}


def check_unknown_keys(data: dict[str, Any], allowed: set[str], label: str) -> None:
    unknown = sorted(set(data) - allowed)
    if not unknown:
        return
    parts = []
    for key in unknown:
        suggestion = difflib.get_close_matches(key, allowed, n=1)
        if suggestion:
            parts.append(f"{key!r} (did you mean {suggestion[0]!r}?)")
        else:
            parts.append(repr(key))
    raise ManifestError(
        f"{label} has unknown key(s): {', '.join(parts)}; "
        f"expected one of: {', '.join(sorted(allowed))}"
    )


def current_platform() -> str:
    value = platform.system().casefold()
    return {"linux": "linux", "darwin": "darwin", "windows": "windows"}.get(value, value)


def platform_value(value: Any, label: str) -> Any:
    if not isinstance(value, dict):
        return value
    invalid = set(value) - SUPPORTED_PLATFORMS - {"default"}
    if invalid:
        raise ManifestError(f"{label} has unsupported platform keys: {', '.join(sorted(invalid))}")
    return value.get(current_platform(), value.get("default"))


def normalize_skills(raw: Any) -> tuple[str, ...]:
    """Validate the `skill:` value and return checkout-relative skill paths.

    Accepts a single string or a list of strings. Each is a path, relative to the
    repository checkout, to a skill directory (holding SKILL.md) that Ownbox links
    into the Claude Code skills directory. Absolute paths and any component that
    escapes the checkout ('..') are rejected here so a manifest can never point the
    installer at a file outside the cloned repository.
    """
    if raw is None:
        return ()
    values = [raw] if isinstance(raw, str) else raw
    if not isinstance(values, list) or not all(isinstance(item, str) for item in values):
        raise ManifestError("skill must be a path string or a list of path strings")
    result: list[str] = []
    for item in values:
        cleaned = item.strip()
        if not cleaned:
            raise ManifestError("skill paths must be non-empty")
        path = Path(cleaned)
        # path.anchor, not is_absolute(): on Windows "/abs" is drive-relative, so
        # is_absolute() is False although the path escapes the checkout.
        if path.anchor or ".." in path.parts:
            raise ManifestError(
                f"skill path must be relative to the checkout and stay inside it: {item!r}"
            )
        result.append(path.as_posix())
    return tuple(result)


@dataclass(frozen=True)
class Dependency:
    """A system dependency: probed first, installed through the package manager if missing.

    `packages` maps a package manager to the packages that provide this dependency;
    an empty tuple is never stored, and None means "not available through it".
    `check` is a shell command already resolved for this platform; exit 0 means
    satisfied. Without it, the dependency is satisfied when `command` (default:
    the name) is on PATH.
    """

    name: str
    command: str | None = None
    check: str | None = None
    packages: dict[str, tuple[str, ...] | None] = field(default_factory=dict)
    platforms: tuple[str, ...] = ()
    # An optional dependency enables a feature; the person installing is asked.
    optional: bool = False
    reason: str | None = None

    def to_dict(self) -> dict[str, Any] | str:
        if not (
            self.command or self.check or self.packages or self.platforms or self.optional
            or self.reason
        ):
            return self.name
        result: dict[str, Any] = {"name": self.name}
        if self.command:
            result["command"] = self.command
        if self.check:
            result["check"] = self.check
        if self.packages:
            result["packages"] = {
                manager: None if names is None else list(names)
                for manager, names in self.packages.items()
            }
        if self.platforms:
            result["platforms"] = list(self.platforms)
        if self.optional:
            result["optional"] = True
        if self.reason:
            result["reason"] = self.reason
        return result


def normalize_dependencies(raw: Any) -> tuple[Dependency, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ManifestError("dependencies must be a list")
    result: list[Dependency] = []
    seen: set[str] = set()
    for index, item in enumerate(raw):
        label = f"dependencies[{index}]"
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict):
            raise ManifestError(f"{label} must be a name or an object")
        check_unknown_keys(item, DEPENDENCY_KEYS, label)
        name = item.get("name")
        if not isinstance(name, str) or not NAME_PATTERN.fullmatch(name):
            raise ManifestError(f"{label}.name must be a package-like name")
        if name in seen:
            raise ManifestError(f"dependency {name!r} is listed twice")
        seen.add(name)
        label = f"dependency {name!r}"

        command = platform_value(item.get("command"), f"{label} command")
        if command is not None and (not isinstance(command, str) or not command.strip()):
            raise ManifestError(f"{label} command must be an executable name")
        check = platform_value(item.get("check"), f"{label} check")
        if check is not None and (not isinstance(check, str) or not check.strip()):
            raise ManifestError(f"{label} check must be a shell command")

        raw_packages = item.get("packages") or {}
        if not isinstance(raw_packages, dict):
            raise ManifestError(f"{label} packages must map package managers to package names")
        check_unknown_keys(raw_packages, PACKAGE_MANAGERS, f"{label} packages")
        packages: dict[str, tuple[str, ...] | None] = {}
        for manager, value in raw_packages.items():
            if value is None:
                packages[manager] = None
                continue
            values = [value] if isinstance(value, str) else value
            if (
                not isinstance(values, list)
                or not values
                or not all(isinstance(v, str) and v.strip() for v in values)
            ):
                raise ManifestError(
                    f"{label} packages.{manager} must be a package name, a list, or null"
                )
            packages[manager] = tuple(v.strip() for v in values)

        platforms = item.get("platforms") or []
        if not isinstance(platforms, list) or not all(isinstance(v, str) for v in platforms):
            raise ManifestError(f"{label} platforms must be a list of strings")
        platforms = [v.casefold() for v in platforms]
        invalid = sorted(set(platforms) - SUPPORTED_PLATFORMS)
        if invalid:
            raise ManifestError(f"{label} platforms has unsupported value(s): {', '.join(invalid)}")

        optional = item.get("optional", False)
        if not isinstance(optional, bool):
            raise ManifestError(f"{label} optional must be true or false")
        reason = item.get("reason")
        if reason is not None and (not isinstance(reason, str) or not reason.strip()):
            raise ManifestError(f"{label} reason must be a sentence")

        result.append(
            Dependency(
                name=name,
                optional=optional,
                reason=reason.strip() if reason else None,
                command=command.strip() if command else None,
                check=check.strip() if check else None,
                packages=packages,
                platforms=tuple(platforms),
            )
        )
    return tuple(result)


@dataclass(frozen=True)
class Manifest:
    name: str
    description: str
    repo: str
    tags: tuple[str, ...] = ()
    platforms: tuple[str, ...] = ()
    setup: tuple[str, ...] = ()
    update: tuple[str, ...] = ()
    remove: tuple[str, ...] = ()
    commands: dict[str, str] = field(default_factory=dict)
    command: str | None = None
    skills: tuple[str, ...] = ()
    dependencies: tuple[Dependency, ...] = ()
    schema: int = 1
    homepage: str | None = None

    @classmethod
    def from_text(cls, text: str, repo: str = "") -> Manifest:
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise ManifestError(f"invalid YAML: {exc}") from exc
        if not isinstance(data, dict):
            raise ManifestError("manifest must be a YAML object")
        return cls.from_dict(data, repo)

    @classmethod
    def from_path(cls, path: Path, repo: str = "") -> Manifest:
        return cls.from_text(path.read_text(encoding="utf-8"), repo)

    @classmethod
    def from_dict(cls, data: dict[str, Any], repo: str = "") -> Manifest:
        check_unknown_keys(data, TOP_LEVEL_KEYS, "manifest")
        schema = data.get("schema", 1)
        if schema != 1:
            raise ManifestError(f"unsupported schema {schema!r}; expected 1")
        name = data.get("name")
        description = data.get("description")
        if not isinstance(name, str) or not NAME_PATTERN.fullmatch(name):
            raise ManifestError("name must contain only letters, numbers, '.', '_' and '-'")
        if not isinstance(description, str) or not description.strip():
            raise ManifestError("description is required")

        install = data.get("install") or {}
        if not isinstance(install, dict):
            raise ManifestError("install must be an object")
        check_unknown_keys(install, INSTALL_KEYS, "install")
        lifecycle: dict[str, list[str]] = {}
        for field_name in ("setup", "update", "remove"):
            raw_value = install.get(field_name) or []
            if isinstance(raw_value, dict) and not all(
                isinstance(value, list) and all(isinstance(item, str) for item in value)
                for value in raw_value.values()
            ):
                raise ManifestError(
                    f"install.{field_name} platform values must be lists of shell commands"
                )
            value = platform_value(raw_value, f"install.{field_name}") or []
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                raise ManifestError(f"install.{field_name} must be a list of shell commands")
            lifecycle[field_name] = value
        raw_commands = data.get("commands") or {}
        raw_command = data.get("command")
        if isinstance(raw_command, dict) and not all(
            isinstance(value, str) and value.strip() for value in raw_command.values()
        ):
            raise ManifestError("command platform values must be non-empty shell commands")
        command = platform_value(raw_command, "command")
        tags = data.get("tags") or []
        platforms = install.get("platforms") or []
        if not isinstance(raw_commands, dict):
            raise ManifestError("commands must map launcher names to shell commands")
        commands: dict[str, str] = {}
        for launcher_name, raw_value in raw_commands.items():
            if not isinstance(launcher_name, str) or not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9._-]*", launcher_name
            ):
                raise ManifestError(
                    "command names must contain only letters, numbers, '.', '_' and '-'"
                )
            if isinstance(raw_value, dict) and not all(
                isinstance(value, str) and value.strip() for value in raw_value.values()
            ):
                raise ManifestError("commands platform values must be non-empty shell commands")
            value = platform_value(raw_value, f"commands.{launcher_name}")
            if value is not None and (not isinstance(value, str) or not value.strip()):
                raise ManifestError("commands must map launcher names to shell commands")
            if value:
                commands[launcher_name] = value.strip()
        if command is not None and (not isinstance(command, str) or not command.strip()):
            raise ManifestError("command must be a non-empty shell command or platform mapping")
        if not isinstance(tags, list) or not all(isinstance(v, str) for v in tags):
            raise ManifestError("tags must be a list of strings")
        if not isinstance(platforms, list) or not all(isinstance(v, str) for v in platforms):
            raise ManifestError("install.platforms must be a list of strings")
        normalized_platforms = [value.casefold() for value in platforms]
        invalid_platforms = sorted(set(normalized_platforms) - SUPPORTED_PLATFORMS)
        if invalid_platforms:
            raise ManifestError(
                f"install.platforms has unsupported value(s): {', '.join(invalid_platforms)}; "
                f"expected one of: {', '.join(sorted(SUPPORTED_PLATFORMS))}"
            )
        platforms = normalized_platforms

        return cls(
            schema=1,
            name=name,
            description=description.strip(),
            repo=repo,
            tags=tuple(tags),
            platforms=tuple(platforms),
            setup=tuple(lifecycle["setup"]),
            update=tuple(lifecycle["update"]),
            remove=tuple(lifecycle["remove"]),
            commands=commands,
            command=command.strip() if command else None,
            skills=normalize_skills(data.get("skill")),
            dependencies=normalize_dependencies(data.get("dependencies")),
            homepage=data.get("homepage"),
        )

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "schema": self.schema,
            "name": self.name,
            "description": self.description,
            "repo": self.repo,
            "tags": list(self.tags),
            "install": {
                "platforms": list(self.platforms),
                "setup": list(self.setup),
                "update": list(self.update),
                "remove": list(self.remove),
            },
            "commands": self.commands,
        }
        if self.command:
            result["command"] = self.command
        if self.skills:
            result["skill"] = list(self.skills)
        if self.homepage:
            result["homepage"] = self.homepage
        if self.dependencies:
            result["dependencies"] = [dep.to_dict() for dep in self.dependencies]
        return result

    def entry_commands(self) -> dict[str, str]:
        """Return every launcher name and its checkout-local entry command."""
        result = {name: command for name, command in self.commands.items() if name != "default"}
        if self.command:
            result.setdefault(self.name, self.command)
        elif default_command := self.commands.get("default"):
            result.setdefault(self.name, default_command)
        return result

    def command_for(self, launcher_name: str) -> str | None:
        for name, command in self.entry_commands().items():
            if name.casefold() == launcher_name.casefold():
                return command
        return None
