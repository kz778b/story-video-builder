"""Offline tests for autonomous workflow: serial zip upload, export package,
LAN/mobile UI, music guidance, and voice stage/elapsed/stale status."""
from __future__ import annotations

import io
import json
import os
import subprocess
import time
import zipfile
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from app import kaggle_voice, main


HTML_PATH = Path(__file__).resolve().parents[1] / "app" / "static" / "app.html"


def _make_job(tmp_path=None, beats=3, script="Burmese test script"):
    state = main.store.create({"script": script}, origin="live")
    folder = main.store.path(state["id"])
    vp = [{"serial": i, "beat_text": f"စာသား {i}", "chunk": f"စာသား {i}",
           "start": (i - 1) * 3.0, "end": i * 3.0, "seconds": 3.0,
           "prompt": f"Scene {i}", "edit_suggestion": f"အကြံပြုချက် {i}"}
          for i in range(1, beats + 1)]
    (folder / "visual_prompts.json").write_text(json.dumps(vp, ensure_ascii=False), encoding="utf-8")
    (folder / "voice_job").mkdir(parents=True, exist_ok=True)
    (folder / "voice_job" / "narration.mp3").write_bytes(b"FAKE-MP3-DATA")
    return state, folder


def _jpeg_bytes(color=(30, 120, 220)):
    buf = io.BytesIO()
    Image.new("RGB", (160, 90), color).save(buf, format="JPEG")
    return buf.getvalue()


def _zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_zip_upload_parses_serials_and_preserves_mapping_without_renumbering():
    state, folder = _make_job(beats=4)
    client = TestClient(main.app)
    data = _zip_bytes({
        "004_four.jpg": _jpeg_bytes((4, 4, 4)),
        "001_one.jpg": _jpeg_bytes((1, 1, 1)),
        "003_three.png": b"png-three",
        "002_two.jpeg": b"jpg-two",
    })
    response = client.post(f"/api/jobs/{state['id']}/upload-images-zip", content=data)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["images"] == 4
    assert body["serials"] == [1, 2, 3, 4]
    images = folder / "images"
    assert sorted(p.name for p in images.iterdir()) == [
        "001.jpg", "002.jpeg", "003.png", "004.jpg"]
    assert (images / "001.jpg").read_bytes() == _jpeg_bytes((1, 1, 1))
    assert (images / "004.jpg").read_bytes() == _jpeg_bytes((4, 4, 4))
    assert (images / "003.png").read_bytes() == b"png-three"
    assert (folder / "images.zip").read_bytes() == data


def test_zip_upload_rejects_missing_duplicate_descriptive_and_keeps_existing_images():
    state, folder = _make_job(beats=4)
    images = folder / "images"
    images.mkdir()
    (images / "001.jpg").write_bytes(b"old-1")
    (images / "002.jpg").write_bytes(b"old-2")
    client = TestClient(main.app)

    missing_zip = _zip_bytes({
        "001_a.jpg": _jpeg_bytes(), "002_b.jpg": _jpeg_bytes(),
        "004_d.jpg": _jpeg_bytes(),
    })
    resp = client.post(f"/api/jobs/{state['id']}/upload-images-zip", content=missing_zip)
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "003" in detail and "ပျောက်" in detail

    dup_zip = _zip_bytes({
        "001_a.jpg": _jpeg_bytes(), "001_b.jpg": _jpeg_bytes(),
        "002_c.jpg": _jpeg_bytes(), "003_d.jpg": _jpeg_bytes(), "004_e.jpg": _jpeg_bytes(),
    })
    resp = client.post(f"/api/jobs/{state['id']}/upload-images-zip", content=dup_zip)
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "002" in detail or "001" in detail
    assert "ထပ်" in detail

    desc_zip = _zip_bytes({
        "Stick_figure_holding_money.jpg": _jpeg_bytes(),
        "002_c.jpg": _jpeg_bytes(), "003_d.jpg": _jpeg_bytes(), "004_e.jpg": _jpeg_bytes(),
    })
    resp = client.post(f"/api/jobs/{state['id']}/upload-images-zip", content=desc_zip)
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert "Stick_figure_holding_money.jpg" in detail and "Serial" in detail

    assert (images / "001.jpg").read_bytes() == b"old-1"
    assert (images / "002.jpg").read_bytes() == b"old-2"
    assert not (folder / ".images_upload_tmp").exists()


def test_thumbnail_endpoint_always_returns_jpeg_even_from_webp_source():
    state, folder = _make_job(beats=1)
    images = folder / "images"
    images.mkdir()
    Image.new("RGB", (640, 360), (200, 40, 40)).save(images / "001.webp", format="WEBP")
    client = TestClient(main.app)
    resp = client.get(f"/api/jobs/{state['id']}/thumbnail.jpg?download=1")
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("image/jpeg")
    assert "thumbnail-" in resp.headers.get("content-disposition", "")
    assert ".jpg" in resp.headers.get("content-disposition", "").lower()
    assert resp.content[:3] == b"\xff\xd8\xff"
    assert not resp.content.startswith(b"RIFF")


def test_edit_suggestions_html_phone_readable_escaped_and_music_guidance():
    state, folder = _make_job(beats=2)
    vp = json.loads((folder / "visual_prompts.json").read_text(encoding="utf-8"))
    vp[0]["edit_suggestion"] = "Zoom In <script>alert(1)</script> → Fade"
    (folder / "visual_prompts.json").write_text(json.dumps(vp, ensure_ascii=False), encoding="utf-8")
    client = TestClient(main.app)
    resp = client.get(f"/api/jobs/{state['id']}/edit-suggestions.html")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    text = resp.text
    assert 'name="viewport"' in text
    assert "Zoom In" in text and "&lt;script&gt;alert(1)&lt;/script&gt;" in text
    assert "အကြံပြုချက် 2" in text
    assert "<script>alert(1)</script>" not in text
    assert "CapCut" in text and "Gentle Piano" in text
    assert "overflow-wrap:anywhere" in text

    dl = client.get(f"/api/jobs/{state['id']}/edit-suggestions.html?download=1")
    assert dl.status_code == 200
    assert "attachment" in dl.headers.get("content-disposition", "")


def test_music_options_exposes_honest_capcut_guidance_no_fake_track():
    client = TestClient(main.app)
    data = client.get("/api/music-options").json()
    assert data["bundled"] is False
    assert data["capcut_searches"]
    assert "CapCut" in data["message_my"]
    assert all(isinstance(step, str) and step for step in data["steps_my"])
    html = HTML_PATH.read_text(encoding="utf-8")
    assert "Background music" in html and "music-guide-msg" in html
    assert "sine" not in html.lower() and "woo" not in html.lower()


def test_export_package_contains_all_capcut_assets_and_jpeg_thumbnail():
    state, folder = _make_job(beats=2)
    images = folder / "images"
    images.mkdir()
    (images / "001.jpg").write_bytes(_jpeg_bytes((10, 20, 30)))
    (images / "002.jpg").write_bytes(_jpeg_bytes((40, 50, 60)))
    client = TestClient(main.app)
    prep = client.post(f"/api/jobs/{state['id']}/export-package")
    assert prep.status_code == 200, prep.text
    info = prep.json()
    assert info["status"] == "ready" and info["images"] == 2
    assert info["download_url"] == f"/api/jobs/{state['id']}/export-package"

    resp = client.get(info["download_url"])
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/zip")
    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        names = set(zf.namelist())
        assert {"images/001.jpg", "images/002.jpg", "narration.mp3",
                "edit-suggestions.html", "thumbnail.jpg", "music-guide.txt"} <= names
        assert zf.read("narration.mp3") == b"FAKE-MP3-DATA"
        assert zf.read("thumbnail.jpg")[:3] == b"\xff\xd8\xff"
        html_text = zf.read("edit-suggestions.html").decode("utf-8")
        assert "အကြံပြုချက် 1" in html_text
        guide = zf.read("music-guide.txt").decode("utf-8")
        assert "CapCut" in guide and "none" in guide.lower()
        assert not any(name.endswith((".wav", ".webm", ".ogg")) for name in names)


def test_assemble_rejects_missing_image_serial_before_ffmpeg():
    state, folder = _make_job(beats=2)
    images = folder / "images"
    images.mkdir()
    (images / "001.jpg").write_bytes(_jpeg_bytes())
    client = TestClient(main.app)
    resp = client.post(f"/api/jobs/{state['id']}/assemble-video")
    assert resp.status_code == 400
    assert "002" in resp.json()["detail"]


def test_assemble_status_endpoint_tracks_running_done_and_error(monkeypatch):
    state, folder = _make_job(beats=2)
    images = folder / "images"
    images.mkdir()
    (images / "001.jpg").write_bytes(_jpeg_bytes())
    (images / "002.jpg").write_bytes(_jpeg_bytes())
    created = {}

    class FakePopen:
        def __init__(self, cmd, cwd=None, stdout=None, stderr=None, text=None, encoding=None, errors=None):
            created["cmd"] = cmd
            if stdout is not None:
                stdout.write("done: jobs/x/video.mp4\n")
            self.returncode = 0

        def poll(self):
            return 0

    monkeypatch.setattr(subprocess, "Popen", FakePopen)
    client = TestClient(main.app)
    resp = client.post(f"/api/jobs/{state['id']}/assemble-video")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "done" and body["images"] == 2
    assert any("assemble_fade.py" in part for part in created["cmd"])
    status = client.get(f"/api/jobs/{state['id']}/assemble-status").json()
    assert status["state"] == "done"
    assert "143" not in json.dumps(status)  # test job uses 2 images

    # missing image count is a clear error, not silent even-split
    (images / "002.jpg").unlink()
    err = client.post(f"/api/jobs/{state['id']}/assemble-video")
    assert err.status_code == 400


def _voice_job_dir(beats=5):
    state, folder = _make_job(beats=beats)
    chunks = {"chunks": [{"id": f"s{i:03d}", "text": f"t{i}"} for i in range(1, beats + 1)]}
    (folder / "voice_job" / "chunks.json").write_text(json.dumps(chunks), encoding="utf-8")
    return state, folder


def _write_cloud_log(folder: Path, text: str, age_seconds: float | None = None):
    path = folder / "voice_job" / "cloud_voice.log"
    path.write_text(text, encoding="utf-8")
    if age_seconds is not None:
        old = time.time() - age_seconds
        os.utime(path, (old, old))
    return path


def test_voice_progress_stages_elapsed_download_stale_and_stop():
    client = TestClient(main.app)

    state, folder = _voice_job_dir()
    voice = folder / "voice_job"
    (voice / "cloud_voice_start.json").write_text(
        json.dumps({"started_at": time.time() - 125}), encoding="utf-8")
    _write_cloud_log(folder,
        "--- Cloud voice (Kaggle) ---\nChunks 5 ခု ဖြတ်ပြီးပြီ။\n"
        "Chunks ကို Kaggle private dataset အဖြစ် တင်နေတယ်...\n"
        "$ kaggle datasets version -p x\nStarting upload for file chunks.json\n")
    data = client.get(f"/api/jobs/{state['id']}/voice/progress").json()
    assert data["stage"] == "uploading" and data["status"] == "cloud_running"
    assert data["total"] == 5 and data["done"] == 0
    assert data["elapsed_seconds"] >= 120

    state, folder = _voice_job_dir()
    _write_cloud_log(folder,
        "--- Cloud voice (Kaggle) ---\n$ kaggle kernels push -p x\n"
        "Kernel version 1 successfully pushed.\n"
        "$ kaggle kernels status u/k\n"
        "u/k has status \"KernelWorkerStatus.QUEUED\"\n")
    data = client.get(f"/api/jobs/{state['id']}/voice/progress").json()
    assert data["stage"] == "queued" and data["status"] == "cloud_running"

    state, folder = _voice_job_dir()
    (folder / "voice_job" / "cloud_voice_start.json").write_text(
        json.dumps({"started_at": time.time() - 90}), encoding="utf-8")
    _write_cloud_log(folder,
        "--- Cloud voice (Kaggle) ---\n$ kaggle kernels push -p x\n"
        "Kernel version 1 successfully pushed.\n"
        "$ kaggle kernels status u/k\n"
        "u/k has status \"KernelWorkerStatus.RUNNING\"\n"
        "စောင့်နေတယ်... (36s)\n", age_seconds=75)
    data = client.get(f"/api/jobs/{state['id']}/voice/progress").json()
    assert data["stage"] == "generating" and data["status"] == "cloud_running"
    assert data["stale"] is True and data["updated_seconds"] >= 60
    assert "60" in data["message"] or "stale" in data["message"] or "log" in data["message"]
    assert data["total"] == 5 and data["done"] == 0

    state, folder = _voice_job_dir()
    _write_cloud_log(folder,
        "--- Cloud voice (Kaggle) ---\nNarration ပြန်ယူနေတယ်...\n"
        "$ kaggle kernels output u/k -p out -o\n"
        "Output download 30s: 18.2 MB downloaded (narration.wav 12.3 MB); timeout 1800s\n")
    data = client.get(f"/api/jobs/{state['id']}/voice/progress").json()
    assert data["stage"] == "downloading" and data["status"] == "downloading_output"
    assert data["done"] == 5 and data["total"] == 5
    assert data["download"]["elapsed_seconds"] == 30
    assert data["download"]["downloaded"] == "18.2 MB"
    assert data["download"]["timeout_seconds"] == 1800
    assert "Output download 30s" in data["message"]

    state, folder = _voice_job_dir()
    (folder / "voice_job" / "status.json").write_text(json.dumps({
        "state": "completed", "seconds": 42.5,
        "chunks": [{"id": f"s{i:03d}", "state": "completed", "seconds": 8.0}
                   for i in range(1, 6)]}), encoding="utf-8")
    _write_cloud_log(folder,
        "--- Cloud voice (Kaggle) ---\nရပြီ: voice_job/narration.mp3\n"
        "{'state': 'completed', 'seconds': 3779}\n")
    data = client.get(f"/api/jobs/{state['id']}/voice/progress").json()
    assert data["stage"] == "done" and data["status"] == "completed"
    assert data["done"] == 5 and data["total"] == 5
    assert data["elapsed_seconds"] == 3779.0

    state, folder = _voice_job_dir()
    _write_cloud_log(folder,
        "--- Cloud voice (Kaggle) ---\nTraceback (most recent call last):\n"
        "  File \"x.py\", line 1\nRuntimeError: Kaggle kernel failed\n")
    data = client.get(f"/api/jobs/{state['id']}/voice/progress").json()
    assert data["stage"] == "error" and data["status"] == "failed"
    assert "Kaggle kernel failed" in data["error"]

    state, folder = _voice_job_dir()
    _write_cloud_log(folder,
        "--- Cloud voice (Kaggle) ---\n"
        "$ kaggle kernels status u/k\n"
        "u/k has status \"KernelWorkerStatus.RUNNING\"\n"
        "--- Stop voice (user) ---\n")
    data = client.get(f"/api/jobs/{state['id']}/voice/progress").json()
    assert data["stage"] == "stopped" and data["status"] == "stopped"


def test_voice_stop_reports_honest_status_without_session(monkeypatch):
    state, folder = _voice_job_dir()
    _write_cloud_log(folder,
        "--- Cloud voice (Kaggle) ---\n$ kaggle kernels push -p x\n"
        "Kernel version 1 successfully pushed.\n"
        "$ kaggle kernels status u/k\n"
        "u/k has status \"KernelWorkerStatus.RUNNING\"\n")
    monkeypatch.setattr(kaggle_voice, "stop_cloud_voice", lambda *_a, **_k: {"state": "no_session"})
    client = TestClient(main.app)
    resp = client.post(f"/api/jobs/{state['id']}/voice/stop")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "stopped"
    assert body["kaggle"]["state"] == "no_session"
    progress = client.get(f"/api/jobs/{state['id']}/voice/progress").json()
    assert progress["stage"] == "stopped" and progress["status"] == "stopped"


def test_voice_ui_and_mobile_responsive_and_progress_cues():
    html = HTML_PATH.read_text(encoding="utf-8")
    for token in (
        "voice-stage-line", "uploading", "queued", "generating", "downloading",
        "fmtElapsed", "setInterval(renderVoiceProgress,1000)", "stop-btn",
        "loadAssembleStatus", "assemble-status", "export-btn", "thumbnail.jpg",
        "edit-suggestions.html", "music-guide-msg", "lan-url", "firewall-help",
        "menu-toggle", "sidebar-backdrop", "@media (max-width:820px)",
        "body{overflow-x:hidden}", "timeline-thumb", "overflow-wrap:anywhere",
        "p.message||lines[lines.length-1]", "Voice ထုတ်နေသည်… ",
        'name="viewport"',
    ):
        assert token in html, token


def test_assemble_status_without_status_file_reports_existing_video_as_done():
    state, folder = _make_job(beats=2)
    (folder / "video.mp4").write_bytes(b"existing-video")
    client = TestClient(main.app)
    data = client.get(f"/api/jobs/{state['id']}/assemble-status").json()
    assert data["state"] == "done"
    assert data["has_video"] is True
    assert data["video_size"] == len(b"existing-video")
    assert data["message"]


def test_kaggle_cli_run_logs_heartbeat_while_long_command_runs(monkeypatch):
    polls = iter([None, 0])

    class FakePopen:
        def __init__(self, cmd, stdout=None, stderr=None, env=None):
            stdout.write(b"status ok\n")
            self.returncode = 0

        def poll(self):
            return next(polls)

        def kill(self):
            pass

        def wait(self, timeout=None):
            return 0

    times = iter([0.0, 11.0])
    monkeypatch.setattr(kaggle_voice.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(kaggle_voice.time, "monotonic", lambda: next(times))
    monkeypatch.setattr(kaggle_voice.time, "sleep", lambda *_: None)
    logs = []
    result = kaggle_voice._run(["kernels", "status", "u/k"], logs.append)
    text = "\n".join(logs)
    assert result.returncode == 0 and "status ok" in text
    assert "Kaggle CLI လုပ်ဆောင်နေဆဲ… (11s)" in text


def test_server_info_and_run_app_bind_lan(monkeypatch, capsys):
    import run_app

    client = TestClient(main.app)
    info = client.get("/api/server-info").json()
    assert info["host"] == "0.0.0.0" and info["port"] == 8000
    assert info["lan_url"].startswith("http://") and info["lan_url"].endswith(":8000")
    assert "Windows Firewall" in info["firewall_help_my"]

    captured = {}
    monkeypatch.setattr(run_app, "server_info", lambda port=8000: {
        "local_url": "http://127.0.0.1:8000",
        "lan_url": "http://192.168.1.50:8000",
    })
    monkeypatch.setattr(run_app.uvicorn, "run", lambda *a, **k: captured.update(k))
    run_app.main()
    out = capsys.readouterr().out
    assert captured["host"] == "0.0.0.0" and captured["port"] == 8000
    assert "http://192.168.1.50:8000" in out
    assert "http://127.0.0.1:8000" in out
    assert "Windows Firewall" in out
