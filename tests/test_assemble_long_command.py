"""Offline tests for long ffmpeg assembly commands (143-image job)."""
import json
import subprocess
from pathlib import Path

import pytest

import assemble_fade


def _make_job(tmp_path, count=143):
    job = tmp_path / "job"
    voice = job / "voice_job"
    images_dir = job / "images"
    voice.mkdir(parents=True)
    images_dir.mkdir(parents=True)
    (voice / "narration.mp3").write_bytes(b"fake mp3")
    chunks = [{"id": f"s{i:03d}", "seconds": 3.0} for i in range(1, count + 1)]
    (voice / "status.json").write_text(
        json.dumps({"chunks": chunks}, ensure_ascii=False), encoding="utf-8")
    beats = [{"serial": i, "seconds": round(3.2 + (i % 7) * 0.25, 3),
              "prompt": f"Scene {i}"} for i in range(1, count + 1)]
    (job / "visual_prompts.json").write_text(
        json.dumps(beats, ensure_ascii=False), encoding="utf-8")
    for i in range(1, count + 1):
        (images_dir / f"{i:03d}.jpg").write_bytes(b"fake jpg")
    return job, beats


def test_143_image_command_uses_filter_script_and_fits_windows_limit(tmp_path):
    job, beats = _make_job(tmp_path, 143)
    images = sorted((job / "images").glob("*.jpg"))
    durations = assemble_fade.compute_durations(job, job / "voice_job", images)

    beat_sum = sum(float(b["seconds"]) for b in beats)
    assert len(durations) == 143
    assert durations[0] == pytest.approx(float(beats[0]["seconds"]) + 1.0)
    assert durations[-1] == pytest.approx(float(beats[-1]["seconds"]) - 1.0)
    assert durations[1:-1] == [pytest.approx(float(b["seconds"])) for b in beats[1:-1]]
    assert sum(durations) == pytest.approx(beat_sum)

    out = job / "video.mp4"
    filter_path = job / "assemble_filter.txt"
    cmd, returned_path = assemble_fade.build_assemble_command(
        job, images, durations, job / "voice_job" / "narration.mp3", out, filter_path)

    assert returned_path == filter_path and filter_path.exists()
    graph = filter_path.read_text(encoding="utf-8")
    assert graph.count("scale=1280:720:force_original_aspect_ratio=decrease") == 143
    assert graph.count("xfade=transition=fade:duration=0.5") == 142
    assert f"xfade=transition=fade:duration=0.5:offset={durations[0]:.3f}[x1]" in graph
    assert "pad=1280:720:(ow-iw)/2:(oh-ih)/2,fps=30,format=yuv420p" in graph

    assert cmd[0] == "ffmpeg"
    assert "-/filter_complex" in cmd
    assert cmd[cmd.index("-/filter_complex") + 1] == str(filter_path)
    assert "-filter_complex" not in cmd
    assert all("scale=1280:720" not in arg for arg in cmd)
    assert cmd.count("-i") == 144  # 143 images + narration
    assert cmd[cmd.index("-map") + 1] == "[x142]"
    assert cmd[cmd.index("-map") + 3] == "143:a"
    assert cmd[cmd.index("-c:v") + 1] == "libx264"
    assert cmd[cmd.index("-preset") + 1] == "medium"
    assert cmd[cmd.index("-crf") + 1] == "20"
    assert cmd[cmd.index("-c:a") + 1] == "aac"
    assert cmd[cmd.index("-b:a") + 1] == "160k"
    assert cmd[cmd.index("-movflags") + 1] == "+faststart"
    assert cmd[-1] == str(out)
    assert len(subprocess.list2cmdline(cmd)) < assemble_fade.WINDOWS_COMMAND_LIMIT


def test_assemble_143_images_calls_ffmpeg_with_filter_file(tmp_path, monkeypatch):
    job, _ = _make_job(tmp_path, 143)
    captured = {}

    def fake_run(cmd, check=False):
        captured["cmd"] = cmd
        captured["check"] = check
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(assemble_fade.subprocess, "run", fake_run)
    result = assemble_fade.assemble(job)

    assert result == job / "video.mp4"
    assert captured["check"] is True
    cmd = captured["cmd"]
    assert "-/filter_complex" in cmd
    assert "-filter_complex" not in cmd
    assert len(subprocess.list2cmdline(cmd)) < assemble_fade.WINDOWS_COMMAND_LIMIT
    filter_path = Path(cmd[cmd.index("-/filter_complex") + 1])
    assert filter_path.exists()
    graph = filter_path.read_text(encoding="utf-8")
    assert graph.count("scale=1280:720") == 143
    assert graph.count("xfade=transition=fade") == 142
    # +1s boundary shift preserved in input durations (duration + FADE)
    durations = [
        float(cmd[i + 1]) - assemble_fade.FADE
        for i, arg in enumerate(cmd)
        if arg == "-t"
    ]
    assert len(durations) == 143
    assert durations[0] == pytest.approx(3.2 + 0.25 + 1.0)  # beat 1 + shift
    assert durations[-1] == pytest.approx(3.2 + (143 % 7) * 0.25 - 1.0)


def test_short_command_still_uses_filter_script_for_one_image(tmp_path):
    images = [tmp_path / "001.jpg"]
    durations = [4.5]
    cmd, filter_path = assemble_fade.build_assemble_command(
        tmp_path, images, durations, tmp_path / "narration.mp3", tmp_path / "video.mp4")
    graph = filter_path.read_text(encoding="utf-8")
    assert "xfade" not in graph
    assert "scale=1280:720" in graph
    assert cmd[cmd.index("-map") + 1] == "[v0]"
    assert cmd[cmd.index("-map") + 3] == "1:a"
