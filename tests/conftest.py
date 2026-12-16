import pytest


@pytest.fixture(autouse=True)
def force_offline_mode(monkeypatch, tmp_path):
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
    # Test isolation (Task 005): tests must never write into the owner's
    # real jobs folder. The API store and every default JobStore() root
    # point at a per-test temporary directory.
    from app import jobs as jobs_module
    from app import main
    from app.jobs import JobStore
    test_jobs = tmp_path / "test-jobs"
    monkeypatch.setattr(jobs_module, "jobs_path", lambda: test_jobs)
    monkeypatch.setattr(app_settings, "jobs_path", lambda: test_jobs)
    test_store = JobStore(test_jobs)
    monkeypatch.setattr(main, "store", test_store)
    # The import-time Pipeline bound the original store object; point it at
    # the same temporary store or API-created jobs would look in the real
    # jobs folder.
    monkeypatch.setattr(main.pipeline, "store", test_store)
