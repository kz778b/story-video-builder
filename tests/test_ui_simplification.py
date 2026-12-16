"""Task 005: automatic Visual Bible, one-file prompt download, UI
simplification, test-job isolation/filtering/cleanup."""
import importlib.util
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main
from app.flow_prompts import build_flow_prompts_for_job
from app.jobs import JobStore
from app.main import app
from app.settings import ROOT
from test_flow_prompts import FakeAdapter, _write_bible, make_job
from test_visual_bible import _decision, rich_bible


def _load_cleanup_module():
    path = ROOT / "scripts" / "cleanup_test_jobs.py"
    spec = importlib.util.spec_from_file_location("cleanup_test_jobs", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --- criterion 1: auto-generate bible in the same run ---------------------

def test_missing_bible_auto_generated_in_same_stub_run(tmp_path):
    folder = make_job(tmp_path, 2)
    (folder / "voice_job" / "story_bible.json").unlink()
    approval = folder / "voice_job" / "visual-bible-approval.json"
    if approval.exists():
        approval.unlink()
    result = build_flow_prompts_for_job(folder, config={"stub_mode": True, "model": "stub"})
    assert result["completed_batches"] == 1
    bible = json.loads((folder / "voice_job" / "story_bible.json").read_text(encoding="utf-8"))
    assert bible["style"]["id"] == "stickman"
    entries = [p for b in result["batches"] for p in b["prompts"]]
    assert len(entries) == 2 and all(p["prompt"].startswith("Clean digital storybook illustration") for p in entries)


def test_auto_bible_failure_is_clear_and_retryable(tmp_path, monkeypatch):
    folder = make_job(tmp_path, 1)
    (folder / "voice_job" / "story_bible.json").unlink()

    class BrokenAdapter:
        def generate(self, *args, **kwargs):
            raise RuntimeError("provider unavailable")

    with pytest.raises(ValueError, match="Visual Bible") as caught:
        build_flow_prompts_for_job(folder, adapter=BrokenAdapter(),
                                   config={"stub_mode": False, "model": "m"})
    assert "အလိုအလျောက်" in str(caught.value)  # Burmese explanation for the UI
    assert not (folder / "voice_job" / "story_bible.json").exists()  # no stuck half-state; retry possible
    result = build_flow_prompts_for_job(folder, adapter=FakeAdapter(), config={"stub_mode": True, "model": "stub"})
    assert result["completed_batches"] == 1  # retry succeeds


# --- criterion 3 + UI surface ---------------------------------------------

def test_ui_has_no_visual_bible_editor_or_scene_planning():
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    html = (ROOT / "app" / "static" / "index.html").read_text(encoding="utf-8")
    for surface in (js, html):
        assert "data-visual-bible" not in surface
        assert "renderVisualBible" not in surface
        assert "Visual Bible" not in surface
    assert "Scenes and Flow" not in js
    assert "Prompt အားလုံး Download (.txt)" in js


# --- criterion 4: one text file with timing + narration --------------------

class _RichFake:
    def generate(self, prompt, **kwargs):
        rows = json.loads(prompt.split("BEATS = ", 1)[1].splitlines()[0])
        return {"text": json.dumps({"prompts": [
            {"beat": row["beat"], "scene_id": "scene-001", "shot_type": "wide",
             "visible_character_ids": ["traveller"], "visible_prop_ids": [],
             "visible_location_feature_ids": ["scene-001:0"], "prop_state_changes": [],
             "content": f"Scene {row['beat']} unfolds."} for row in rows]})}


def test_download_all_prompts_txt_format_and_no_generation(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs")
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main.pipeline, "store", store)
    state = store.create({"script": "တစ်ခါက ရွာလေးတစ်ရွာမှာ ဇာတ်လမ်းတစ်ပုဒ် ရှိခဲ့ပါတယ်။ အဲဒီရွာမှာ လူတစ်ယောက် နေထိုင်ခဲ့ပါတယ်။"},
                         origin="live")
    folder = store.path(state["id"])
    voice = folder / "voice_job"
    voice.mkdir(parents=True, exist_ok=True)
    (voice / "beats.json").write_text(json.dumps({"job_id": state["id"], "beats": [
        {"beat": 1, "text": "တစ်ခါက ရွာလေးတစ်ရွာမှာ ဇာတ်လမ်းတစ်ပုဒ် ရှိခဲ့ပါတယ်။",
         "start_seconds": 0, "end_seconds": 3.59, "duration_seconds": 3.59, "sentence_ids": ["s001"]},
        {"beat": 2, "text": "အဲဒီရွာမှာ လူတစ်ယောက် နေထိုင်ခဲ့ပါတယ်။",
         "start_seconds": 3.59, "end_seconds": 7.24, "duration_seconds": 3.65, "sentence_ids": ["s002"]},
    ]}, ensure_ascii=False), encoding="utf-8")
    _write_bible(folder, rich_bible())
    build_flow_prompts_for_job(folder, adapter=_RichFake(), config={"stub_mode": True, "model": "stub"})
    artifact = folder / "voice_job" / "flow_prompts.json"
    before = artifact.read_bytes()

    client = TestClient(app)
    response = client.get(f"/api/jobs/{state['id']}/flow-prompts.txt")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    text = response.text
    assert "Beat 1 (0.00-3.59s)" in text
    assert "Beat 2 (3.59-7.24s)" in text
    assert "Narration: တစ်ခါက ရွာလေးတစ်ရွာမှာ" in text
    assert "Clean digital storybook illustration" in text
    assert text.index("Beat 1") < text.index("Beat 2")  # in order
    assert artifact.read_bytes() == before  # download triggered no generation


# --- criterion 5/6: test-job isolation, list filter, cleanup ---------------

def test_store_is_isolated_from_real_jobs_folder():
    from app.settings import jobs_path

    real_jobs = (ROOT / "jobs").resolve()
    assert main.store.base.resolve() != real_jobs
    assert jobs_path().resolve() != real_jobs
    assert "test-jobs" in str(main.store.base)


def test_stub_jobs_hidden_from_list_but_real_jobs_show():
    store = main.store  # conftest-isolated temporary store
    stub_job = store.create({"script": "test"}, origin="stub")
    live_job = store.create({"script": "owner story"}, origin="live")
    legacy_job = store.create({"script": "legacy owner story"})  # no marker: backwards-compatible, shows
    client = TestClient(app)
    listed = {job["id"] for job in client.get("/api/jobs").json()}
    assert stub_job["id"] not in listed
    assert live_job["id"] in listed and legacy_job["id"] in listed
    assert client.get(f"/api/jobs/{stub_job['id']}").status_code == 200  # still openable by link


def test_cleanup_script_removes_only_marked_test_jobs(tmp_path):
    module = _load_cleanup_module()
    base = tmp_path / "jobs"
    store = JobStore(base)
    test_job = store.create({"script": "t"}, origin="stub")
    real_job = store.create({"script": "owner data ဇာတ်လမ်း"}, origin="live")
    legacy_job = store.create({"script": "legacy owner story"})
    assert module.main(["--jobs-dir", str(base)]) == 0
    assert store.path(test_job["id"]).exists()  # dry run deletes nothing
    assert module.main(["--jobs-dir", str(base), "--confirm"]) == 0
    assert not (base / test_job["id"]).exists()
    assert (base / real_job["id"]).exists() and (base / legacy_job["id"]).exists()
