import pytest


@pytest.fixture(autouse=True)
def no_completion_side_effects(monkeypatch):
    """Lifecycle tests fake subprocess.run; building completion would run real programs."""
    monkeypatch.setenv("OWNBOX_NO_COMPLETION", "1")
