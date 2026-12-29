import pytest


@pytest.fixture(autouse=True)
def no_shell_side_effects(monkeypatch):
    """Lifecycle tests must not run real programs or link into the real /usr/local/bin."""
    monkeypatch.setenv("OWNBOX_NO_ROOT_COMMANDS", "1")
    monkeypatch.setenv("OWNBOX_NO_COMPLETION", "1")
