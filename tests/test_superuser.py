import os
import sys

import pytest

from ownbox import cli, store, superuser

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX only")


@pytest.fixture
def folders(tmp_path, monkeypatch):
    links, launchers, system = tmp_path / "links", tmp_path / "bin", tmp_path / "system"
    for folder in (links, launchers, system):
        folder.mkdir()
    monkeypatch.setattr(superuser, "LINK_DIR", links)
    monkeypatch.setattr(superuser, "SYSTEM_DIRS", (system,))
    return links, launchers, system


def test_plan_links_new_commands_and_leaves_other_peoples_files(folders):
    links, launchers, system = folders
    for name in ("new", "linked", "theirs", "ls"):
        (launchers / name).touch()
    (links / "linked").symlink_to(launchers / "linked")
    (links / "theirs").write_text("mine")
    (system / "ls").touch()
    (links / "gone").symlink_to(launchers / "gone")
    (links / "elsewhere").symlink_to("/nowhere/x")
    names = ("new", "linked", "theirs", "ls")
    add, dead, taken = superuser.plan({name: launchers / name for name in names})
    assert add == [launchers / "new"]
    assert dead == [links / "gone"]
    assert taken == ["ls", "theirs"]


def test_links_are_made_and_removed_through_sudo(folders, tmp_path, monkeypatch, capsys):
    links, launchers, _ = folders
    monkeypatch.delenv("OWNBOX_NO_ROOT_COMMANDS")
    monkeypatch.setattr(superuser, "current_platform", lambda: "linux")
    monkeypatch.setattr(superuser.os, "geteuid", lambda: 1000)
    fake = tmp_path / "sudo"
    fake.write_text('#!/bin/sh\n[ "$1" = -n ] && shift\nexec "$@"\n')
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    launcher = launchers / "t"
    launcher.touch()
    superuser.sync_links({"t": launcher})
    assert (links / "t").readlink() == launcher
    assert "Works under sudo now: t" in capsys.readouterr().out
    launcher.unlink()
    superuser.sync_links({"other": launchers / "other"})
    assert not (links / "t").is_symlink()
    fake.write_text("#!/bin/sh\nexit 1\n")
    launcher.touch()
    superuser.sync_links({"t": launcher})
    assert "doctor --fix" in capsys.readouterr().out


def test_root_uses_the_owners_shelf(tmp_path, monkeypatch):
    monkeypatch.setattr(superuser, "owner", lambda: superuser.Owner(1000, tmp_path))
    assert store.data_home() == tmp_path


def test_managing_drops_root_but_running_a_tool_does_not(monkeypatch):
    dropped = []
    monkeypatch.setattr(superuser, "become_owner", lambda: dropped.append(True))
    monkeypatch.setattr(cli, "installed_tool", lambda name: (_ for _ in ()).throw(RuntimeError(name)))
    monkeypatch.setattr(cli, "installations", dict)
    cli.main(["t", "status"])
    cli.main(["run", "t", "status"])
    assert dropped == []
    cli.main(["t", "where"])
    cli.main(["list"])
    assert len(dropped) == 2
