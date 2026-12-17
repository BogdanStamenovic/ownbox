import subprocess
from pathlib import Path

import pytest

from ownbox import detect, push
from ownbox.manifest import Manifest, ManifestError

MANIFEST = """\
schema: 1
name: tool
# a comment the user wrote
description: A tool.
command: ./run.sh
"""


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "tool"
    write(root / "ownbox.yaml", MANIFEST)
    write(root / "pyproject.toml", "[project]\nname='tool'\n")
    write(root / "run.sh", "#!/bin/sh\nset -e\n# ffprobe in a comment does not count\nffmpeg -i a b | jq .\n")
    write(
        root / "src/tool/media.py",
        "import shutil, subprocess\n"
        "subprocess.run(['yt-dlp', url])\n"
        "if shutil.which('tmux'):\n"
        "    pass\n"
        "NAME = 'sox'  # no process spawned on this line\n",
    )
    write(root / "tests/test_x.py", "subprocess.run(['pandoc'])\n")
    write(root / "bench/gpu.sh", "#!/bin/sh\nrsync -a a b\n")
    write(root / "scripts/dev/e2e.sh", "#!/bin/sh\nmake all\n")
    return root


def test_detect_finds_used_programs_with_evidence(repo):
    report = detect.detect(repo, Manifest.from_path(repo / "ownbox.yaml"))
    assert [f.name for f in report.new] == ["ffmpeg", "jq", "python", "yt-dlp"]
    assert report.findings["ffmpeg"].evidence == ["run.sh:4"]
    assert report.findings["yt-dlp"].evidence == ["src/tool/media.py:2"]
    assert [f.name for f in report.maybe] == ["tmux"]
    assert [f.name for f in report.optional] == ["tmux"]
    assert "pandoc" not in report.findings  # tests/ is skipped
    assert "rsync" not in report.findings  # bench/ is skipped
    assert "make" not in report.findings  # dev/ is skipped, however deep
    assert "sox" not in report.findings  # quoted, but nothing runs it


def test_declared_dependencies_are_not_new(repo):
    text = MANIFEST + "dependencies:\n  - ffmpeg\n  - name: downloader\n    command: yt-dlp\n"
    report = detect.detect(repo, Manifest.from_text(text))
    assert [f.name for f in report.new] == ["jq", "python"]


def test_manifest_commands_count_as_evidence(tmp_path):
    manifest = Manifest.from_dict(
        {
            "name": "t",
            "description": "d",
            "command": "t",
            "install": {"setup": ["FOO=1 sudo cmake -B build && make -C build", ".venv/bin/python x"]},
        }
    )
    report = detect.detect(tmp_path, manifest)
    assert {"cmake", "make"} <= {f.name for f in report.new}
    assert "python" not in report.findings  # a venv's python is not the system one


def test_add_without_existing_key_appends_block():
    out = detect.add_to_manifest_text(MANIFEST, ["ffmpeg", "jq"])
    assert out == MANIFEST + "\ndependencies:\n  - ffmpeg\n  - jq\n"


def test_add_extends_existing_block_and_keeps_comments_and_order():
    text = (
        "name: t\ndescription: d\n"
        "dependencies:   # system packages\n"
        "    - git\n"
        "    - name: py\n"
        "      check: 'true'\n"
        "\n"
        "command: t   # entry\n"
    )
    out = detect.add_to_manifest_text(text, ["ffmpeg"])
    assert out == text.replace("      check: 'true'\n", "      check: 'true'\n    - ffmpeg\n")
    assert [d.name for d in Manifest.from_text(out).dependencies] == ["git", "py", "ffmpeg"]


def test_add_replaces_empty_flow_list():
    out = detect.add_to_manifest_text("name: t\ndescription: d\ncommand: t\ndependencies: []\n", ["jq"])
    assert out.endswith("dependencies:\n  - jq\n")


def test_add_refuses_flow_style_it_cannot_edit():
    with pytest.raises(ManifestError, match="by hand"):
        detect.add_to_manifest_text("dependencies: [git]\n", ["jq"])


def test_write_dependencies_validates_and_writes(repo):
    path = repo / "ownbox.yaml"
    assert detect.write_dependencies(path, ["ffmpeg"]) is True
    assert "# a comment the user wrote" in path.read_text()
    assert [d.name for d in Manifest.from_path(path).dependencies] == ["ffmpeg"]
    assert detect.write_dependencies(path, []) is False


# --- push ---------------------------------------------------------------------


def git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def pushed_repo(repo, tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_AUTHOR_NAME", "t")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "t@example.com")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "t")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "t@example.com")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "init")
    git(repo, "remote", "add", "origin", str(origin))
    git(repo, "push", "-q", "-u", "origin", "main")
    git(repo, "remote", "set-head", "origin", "main")
    return repo, origin


def run_push(root, **options):
    lines = []
    code = push.push(root, push.PushOptions(**options), approve=lambda c: True, say=lines.append)
    return code, "\n".join(lines)


def test_push_declares_commits_and_pushes(pushed_repo):
    root, origin = pushed_repo
    write(root / "notes.txt", "x")  # untracked: not reported, not pushed
    git(root, "add", "notes.txt")
    git(root, "commit", "-qm", "notes")
    write(root / "notes.txt", "edited")
    code, out = run_push(root)
    assert code == 0
    assert (
        git(origin, "log", "-1", "--format=%s")
        == "Declare system dependencies: ffmpeg, jq, python, yt-dlp, tmux (optional)"
    )
    assert "detected optional dependency tmux" in out
    deps = Manifest.from_path(root / "ownbox.yaml").dependencies
    assert [(d.name, d.optional) for d in deps][-1] == ("tmux", True)
    assert "1 uncommitted change(s) are NOT pushed: notes.txt" in out
    assert git(origin, "show", "HEAD:notes.txt") == "x"
    assert "origin is not on GitHub" in out


def test_push_dry_run_changes_nothing(pushed_repo):
    root, origin = pushed_repo
    before = git(origin, "rev-parse", "HEAD")
    code, out = run_push(root, dry_run=True)
    assert code == 0 and "would declare" in out and "would push" in out
    assert git(origin, "rev-parse", "HEAD") == before
    assert "dependencies" not in (root / "ownbox.yaml").read_text()


def test_push_never_commits_a_manifest_with_user_edits(pushed_repo):
    root, origin = pushed_repo
    before = git(origin, "rev-parse", "HEAD")
    write(root / "ownbox.yaml", MANIFEST.replace("A tool.", "A better tool."))
    code, out = run_push(root)
    assert code == 1 and "uncommitted edits of yours" in out
    assert git(origin, "rev-parse", "HEAD") == before
    assert "ffmpeg" in (root / "ownbox.yaml").read_text()


def test_push_updates_the_installed_copy_and_catalog(pushed_repo, monkeypatch):
    root, _ = pushed_repo
    monkeypatch.setattr(push, "github_repo", lambda r: "me/tool")
    monkeypatch.setattr(push, "installations", lambda: {"tool": {"repo": "Me/Tool"}})
    updated = []
    monkeypatch.setattr(push, "update", lambda name, approve_commands: updated.append(name) or Path("/x"))
    from ownbox.store import Catalog, new_catalog

    new_catalog("me", [Manifest.from_text(MANIFEST, "me/tool")]).save()
    code, out = run_push(root)
    assert code == 0 and updated == ["tool"]
    assert "installed copy 'tool' updated" in out
    (entry,) = Catalog.load().tools
    assert [d.name for d in entry.dependencies] == ["ffmpeg", "jq", "python", "yt-dlp", "tmux"]


def test_push_on_a_feature_branch_stops_after_pushing(pushed_repo, monkeypatch):
    root, origin = pushed_repo
    monkeypatch.setattr(push, "update", lambda *a, **k: pytest.fail("updated from a branch"))
    git(root, "switch", "-qc", "feature")
    code, out = run_push(root, detect_deps=False)
    assert code == 0 and "not the default branch" in out
    assert git(origin, "rev-parse", "feature")


def test_detect_reads_heredocs_only_when_a_shell_runs_them(tmp_path):
    write(
        tmp_path / "install.sh",
        "#!/bin/sh\n"
        "cat <<'EOF'\n  gh auth login\nEOF\n"  # help text: not a use
        "bash <<EOF\nunzip x.zip\nEOF\n"  # fed to a shell: a use
        "tr a b <<<word\n"  # a here-string opens no body
        "curl -fsSL x\n",
    )
    report = detect.detect(tmp_path)
    assert "gh" not in report.findings
    assert report.findings["unzip"].evidence == ["install.sh:6"]
    assert report.findings["curl"].evidence == ["install.sh:9"]
