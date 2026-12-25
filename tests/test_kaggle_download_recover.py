"""Offline tests for Kaggle output download timeout/retry/progress."""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import kaggle_voice


class FakePopen:
    def __init__(self, behavior, recorded, *args, **kwargs):
        self.behavior = behavior
        self.recorded = recorded
        self.kwargs = kwargs
        cmd = args[0] if args else []
        self.out_dir = Path(cmd[cmd.index("-p") + 1]) if "-p" in cmd else None
        self.handle = kwargs.get("stdout")
        self.polls = 0
        self.killed = False
        self.waited = False
        self.recorded.append(cmd)

    def _write_log(self, text):
        if hasattr(self.handle, "write"):
            self.handle.write(text.encode("utf-8"))

    def poll(self):
        self.polls += 1
        if self.behavior == "timeout":
            return None
        if self.behavior == "fail_once":
            if len(self.recorded) == 1:
                self._write_log("Connection error: ChunkedEncodingError\n")
                return 1
            self._write_log("Downloading narration.mp3\n")
            (self.out_dir / "narration.mp3").write_bytes(b"x" * 1200)
            return 0
        if self.behavior == "success":
            if self.polls < 3:
                self._write_log("Downloading narration.mp3\n")
                (self.out_dir / "narration.mp3").write_bytes(b"x" * 500)
                return None
            self._write_log("100%|##########| 6.43M/6.43M [00:01<00:00]\n")
            (self.out_dir / "narration.mp3").write_bytes(b"x" * 2000)
            return 0
        return 0

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        self.waited = True
        return 0


def test_output_download_logs_visible_progress_and_succeeds(tmp_path, monkeypatch):
    out_dir = tmp_path / "output"
    recorded = []
    logs = []

    def fake_popen(*args, **kwargs):
        return FakePopen("success", recorded, *args, **kwargs)

    monkeypatch.setattr(kaggle_voice, "subprocess", type("Sub", (), {
        "Popen": staticmethod(fake_popen),
        "STDOUT": kaggle_voice.subprocess.STDOUT,
        "run": staticmethod(kaggle_voice.subprocess.run),
        "CompletedProcess": kaggle_voice.subprocess.CompletedProcess,
    }))
    monkeypatch.setattr(kaggle_voice, "OUTPUT_RETRY_BACKOFF_SECONDS", 0)
    kaggle_voice._run_output_download(
        "u/k", out_dir, logs.append, timeout_seconds=2, attempts=1, progress_interval=0.05,
    )
    text = "\n".join(logs)
    assert recorded
    assert "$ kaggle kernels output u/k" in text
    assert "Output ယူနေတယ်… (attempt 1/1" in text
    assert "Output download" in text and "downloaded" in text and "timeout 2s" in text
    assert "100%|" in text
    assert (out_dir / "narration.mp3").exists()


def test_output_download_retries_after_failure_then_succeeds(tmp_path, monkeypatch):
    out_dir = tmp_path / "output"
    recorded = []
    logs = []

    def fake_popen(*args, **kwargs):
        return FakePopen("fail_once", recorded, *args, **kwargs)

    monkeypatch.setattr(kaggle_voice.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(kaggle_voice, "OUTPUT_RETRY_BACKOFF_SECONDS", 0)
    kaggle_voice._run_output_download(
        "u/k", out_dir, logs.append, timeout_seconds=2, attempts=2, progress_interval=0.05,
    )
    text = "\n".join(logs)
    assert len(recorded) == 2
    assert "Output download attempt 1 မအောင်မြင်ပါ (exit code 1" in text
    assert "retry 2/2" in text
    assert "Downloading narration.mp3" in text
    assert (out_dir / "narration.mp3").exists()


def test_output_download_timeout_kills_and_raises_clear_error(tmp_path, monkeypatch):
    out_dir = tmp_path / "output"
    recorded = []
    logs = []
    instances = []

    def fake_popen(*args, **kwargs):
        proc = FakePopen("timeout", recorded, *args, **kwargs)
        instances.append(proc)
        return proc

    monkeypatch.setattr(kaggle_voice.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(kaggle_voice, "OUTPUT_RETRY_BACKOFF_SECONDS", 0)
    with pytest.raises(RuntimeError) as error:
        kaggle_voice._run_output_download(
            "u/k", out_dir, logs.append, timeout_seconds=0.05, attempts=2, progress_interval=0.02,
        )
    text = "\n".join(logs)
    assert len(recorded) == 2
    assert "Output download timeout" in text
    assert "retry 2/2" in text
    assert all(proc.killed for proc in instances)
    assert "Output ယူတာ 2 ကြိမ်ကြိုးစားပြီးလည်း မအောင်မြင်ပါ" in str(error.value)


def test_voice_progress_surfaces_download_step_message(tmp_path, monkeypatch):
    from app import main as app_main
    from app.jobs import JobStore

    store = JobStore(tmp_path / "jobs")
    monkeypatch.setattr(app_main, "store", store)
    job = store.create({"script": "test"})
    voice_dir = store.path(job["id"]) / "voice_job"
    voice_dir.mkdir(parents=True)
    (voice_dir / "cloud_voice.log").write_text(
        "--- Cloud voice (Kaggle) ---\n$ kaggle kernels output u/k -p out -o\n"
        "Output download 30s: 18.2 MB downloaded (narration.wav 12.3 MB); timeout 1800s\n",
        encoding="utf-8",
    )
    client = TestClient(app_main.app)
    data = client.get(f"/api/jobs/{job['id']}/voice/progress").json()
    assert data["status"] == "downloading_output"
    assert "Output download 30s" in data["message"]
    html = (Path(__file__).resolve().parents[1] / "app" / "static" / "app.html").read_text(encoding="utf-8")
    assert "p.message||lines[lines.length-1]" in html
    assert "Voice ထုတ်နေသည်… " in html
