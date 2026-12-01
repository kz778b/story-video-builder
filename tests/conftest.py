import pytest


@pytest.fixture(autouse=True)
def force_offline_research(monkeypatch):
    from app.stages import research
    monkeypatch.setattr(research, "settings", lambda: {"stub_mode": True, "max_scouts": 8})
