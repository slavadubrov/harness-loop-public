import pytest


@pytest.fixture(autouse=True)
def slept(monkeypatch):
    """The pauses of a campaign, without waiting for them."""
    pauses = []
    monkeypatch.setattr("heldfixed_loop.loop.time.sleep", pauses.append)
    return pauses
