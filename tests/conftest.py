import pytest


@pytest.fixture(autouse=True)
def force_offline_mode(monkeypatch):
    from app import settings as app_settings
    from app.stages import research
    original = app_settings.settings()
    offline = {**original, "stub_mode": True, "provider": "stub", "max_scouts": 8}
    app_settings.settings.cache_clear()
    monkeypatch.setattr(app_settings, "settings", lambda: offline)
    monkeypatch.setattr(research, "settings", lambda: offline)
    from app.stages import script
    monkeypatch.setattr(script, "settings", lambda: offline)
    from app.stages import voice
    monkeypatch.setattr(voice, "settings", lambda: offline)
