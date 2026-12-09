from pathlib import Path
import json

from app import upload_reader
from app.jobs import JobStore


class FakeResult:
    def __init__(self, text):
        self.text = text


class FakeLLM:
    replies = ["not json", '{"notes":[{"finding":"စာထဲက အချက်","source_id":"S001","page":"1","evidence":"အထောက်အထား","tag":"FINDING"}],"used":["a.txt"],"irrelevant":[],"gaps":["keyword"]}']
    calls = 0

    def __init__(self, *args, **kwargs):
        pass

    def generate(self, *args, **kwargs):
        value = self.replies[min(type(self).calls, len(self.replies) - 1)]
        type(self).calls += 1
        return FakeResult(value)


def make_root(tmp_path: Path):
    store = JobStore(tmp_path / "jobs")
    state = store.create({"genres": ["documentary"], "duration_minutes": 3, "topic": "test", "script": "တစ်ခါက ရွာလေးတစ်ရွာမှာ ဇာတ်လမ်းတစ်ပုဒ် ရှိခဲ့ပါတယ်။"})
    root = tmp_path / "out" / state["id"] / "engine"
    (root.parent / "uploads").mkdir(parents=True)
    root.mkdir(parents=True)
    return root, state["id"]


def test_text_upload_report_brief_and_retry(tmp_path, monkeypatch):
    root, job_id = make_root(tmp_path)
    (root.parent / "uploads" / "a.txt").write_text("ခေါင်းစဉ်\n" + "အကြောင်းအရာ " * 20, encoding="utf-8")
    FakeLLM.calls = 0
    monkeypatch.setattr(upload_reader, "LLM", FakeLLM)
    upload_reader.analyze_uploads(root, {"_minutes": 3, "research": {"notes_per_minute": 5}}, job_id)
    assert (root / "reading_report.md").exists()
    assert "N001" in (root / "research_brief.md").read_text(encoding="utf-8")
    assert "အကြောင်းအရာ" in (root / "uploads_text" / "a.txt.txt").read_text(encoding="utf-8")
    assert FakeLLM.calls == 2


def test_duplicate_and_cache_reuse(tmp_path, monkeypatch):
    root, job_id = make_root(tmp_path)
    uploads = root.parent / "uploads"
    for name in ("a.txt", "b.md"):
        (uploads / name).write_text("same useful text " * 10, encoding="utf-8")
    monkeypatch.setattr(upload_reader, "LLM", FakeLLM)
    upload_reader.analyze_uploads(root, {"research": {}}, job_id)
    report = (root / "reading_report.md").read_text(encoding="utf-8")
    assert "တူညီသောစာသား" in report
    before = FakeLLM.calls
    upload_reader.analyze_uploads(root, {"research": {}}, job_id)
    assert FakeLLM.calls == before + 1


def test_empty_uploads_is_clear_and_does_not_call_model(tmp_path, monkeypatch):
    root, job_id = make_root(tmp_path)
    class ShouldNotRun:
        def __init__(self, *args, **kwargs): raise AssertionError("no upload should not call Gemini")
    monkeypatch.setattr(upload_reader, "LLM", ShouldNotRun)
    upload_reader.analyze_uploads(root, {"research": {}}, job_id)
    assert "ဖိုင်မရှိပါ" in (root / "reading_report.md").read_text(encoding="utf-8")


def test_unsupported_type_is_skipped(tmp_path):
    result = upload_reader.read_upload(tmp_path / "x.zip")
    assert result.status == "SKIPPED"
    assert "မထောက်ပံ့" in result.reason
