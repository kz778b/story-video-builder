import json
from pathlib import Path

import pytest

from app import beats
from app.beats import build_beats, build_beats_for_job, _split_text


def make_chunks(texts):
    return {
        "job_id": "job-test",
        "voice": "test",
        "chunks": [
            {"id": f"s{index:03d}", "sentence_id": f"s{index:03d}", "text": text}
            for index, text in enumerate(texts, 1)
        ],
    }


def make_status(rows, texts=None):
    """rows: (start_seconds, end_seconds, pause_after_seconds)."""
    texts = texts or ["x"] * len(rows)
    return {
        "job_id": "job-test",
        "state": "completed",
        "chunks": [
            {
                "id": f"s{index:03d}",
                "sentence_id": f"s{index:03d}",
                "text": texts[index - 1],
                "duration_seconds": end - start,
                "start_seconds": start,
                "end_seconds": end,
                "pause_after_seconds": pause,
            }
            for index, (start, end, pause) in enumerate(rows, 1)
        ],
    }


def assert_contiguous(result):
    beats_out = result["beats"]
    assert beats_out[0]["start_seconds"] == pytest.approx(0.0)
    assert beats_out[-1]["end_seconds"] == pytest.approx(result["narration_seconds"], abs=0.001)
    for left, right in zip(beats_out, beats_out[1:]):
        assert left["end_seconds"] == pytest.approx(right["start_seconds"], abs=0.001)


def assert_text_preserved(result, status):
    produced = "".join("".join(beat["text"].split()) for beat in result["beats"])
    original = "".join("".join(chunk["text"].split()) for chunk in status["chunks"])
    assert produced == original
    assert result["narration_seconds"] == pytest.approx(
        status["chunks"][-1]["end_seconds"] + status["chunks"][-1]["pause_after_seconds"], abs=0.001
    )


def test_short_chunks_merge_to_about_target():
    texts = ["က", "ခ", "ဂ", "ဃ"]
    chunks = make_chunks(texts)
    status = make_status([(0.0, 2.0, 0.0), (2.0, 4.0, 0.0), (4.0, 6.0, 0.0), (6.0, 8.0, 0.0)], texts)

    result = build_beats(chunks, status, target=4.0, min_seconds=3.0, max_seconds=6.0)

    assert result["stats"]["count"] == 2
    assert [beat["duration_seconds"] for beat in result["beats"]] == [4.0, 4.0]
    assert [beat["sentence_ids"] for beat in result["beats"]] == [["s001", "s002"], ["s003", "s004"]]
    assert all(beat["kind"] == "merged" for beat in result["beats"])
    assert result["stats"]["below_min"] == 0
    assert result["stats"]["above_max"] == 0
    assert result["warnings"] == []
    assert_contiguous(result)
    assert_text_preserved(result, status)


def test_ten_second_chunk_splits_with_proportional_time():
    text = "က" * 10 + "၊" + "ခ" * 10 + "၊" + "ဂ" * 10
    chunks = make_chunks([text])
    status = make_status([(0.0, 10.0, 0.0)], [text])

    result = build_beats(chunks, status, target=4.0, min_seconds=3.0, max_seconds=6.0)

    assert result["stats"]["count"] == 3
    parts = [beat["split_part"] for beat in result["beats"]]
    assert [part["index"] for part in parts] == [1, 2, 3]
    assert all(part["of"] == 3 and part["sentence_id"] == "s001" for part in parts)
    assert all(beat["kind"] == "split" for beat in result["beats"])
    # 11, 11, 10 characters out of 32 across 10 seconds.
    lengths = [len(beat["text"]) for beat in result["beats"]]
    assert lengths == [11, 11, 10]
    total = sum(beat["duration_seconds"] for beat in result["beats"])
    assert total == pytest.approx(10.0, abs=0.002)
    for length, beat in zip(lengths, result["beats"]):
        assert beat["duration_seconds"] == pytest.approx(10.0 * length / 32, abs=0.002)
    assert_contiguous(result)
    assert_text_preserved(result, status)


def test_long_chunk_without_split_points_is_flagged_unsplittable():
    text = "က" * 40
    chunks = make_chunks([text])
    status = make_status([(0.0, 8.0, 0.0)], [text])

    result = build_beats(chunks, status, target=4.0, min_seconds=3.0, max_seconds=6.0)

    assert result["stats"]["count"] == 1
    beat = result["beats"][0]
    assert beat["duration_seconds"] == 8.0
    assert beat["kind"] == "single"
    assert beat["split_part"] is None
    assert beat["unsplittable"] is True
    assert result["stats"]["unsplittable"] == 1
    assert result["stats"]["above_max"] == 1
    assert_contiguous(result)
    assert_text_preserved(result, status)


def test_split_pieces_stay_consecutive_and_do_not_merge_across_sentences():
    text = "က" * 10 + "၊" + "ခ" * 10 + "၊" + "ဂ" * 10
    chunks = make_chunks([text, "င"])
    status = make_status([(0.0, 10.0, 0.2), (10.2, 11.7, 0.0)], [text, "င"])

    result = build_beats(chunks, status)

    split_beats = [beat for beat in result["beats"] if beat["sentence_ids"] == ["s001"]]
    assert [beat["split_part"]["index"] for beat in split_beats] == [1, 2, 3]
    assert [beat["beat"] for beat in split_beats] == [1, 2, 3]
    assert all(beat["kind"] == "split" for beat in split_beats)
    tail = result["beats"][-1]
    assert tail["sentence_ids"] == ["s002"]
    assert tail["kind"] == "single"
    assert tail["duration_seconds"] == pytest.approx(1.5, abs=0.001)
    assert result["stats"]["below_min"] == 1
    assert_contiguous(result)
    assert_text_preserved(result, status)


def test_tiny_last_split_piece_merges_into_previous_piece():
    text = "က" * 30 + "၊" + "ခ" * 46 + "၊" + "ဂ" * 22 + "၊" + "ဃ" * 4
    chunks = make_chunks([text])
    status = make_status([(0.0, 16.0, 0.0)], [text])

    pieces = _split_text(text, 4)
    assert pieces is not None and len(pieces) == 4
    assert len(pieces[-1]) == 4

    result = build_beats(chunks, status, target=4.0, min_seconds=3.0, max_seconds=6.0)

    # Pieces are 4.72 s, 7.16 s, 3.51 s, 0.61 s; the last two merge into one beat.
    assert result["stats"]["count"] == 3
    parts = [beat["split_part"] for beat in result["beats"]]
    assert [part["index"] for part in parts] == [1, 2, 3]
    assert all(part["of"] == 3 for part in parts)
    last = result["beats"][-1]
    assert last["kind"] == "split"
    assert last["duration_seconds"] == pytest.approx(4.115, abs=0.002)
    assert len(last["text"].split(" ")[-1]) == 4
    assert result["stats"]["above_max"] == 1
    assert_contiguous(result)
    assert_text_preserved(result, status)


def test_final_short_beat_merges_into_previous():
    texts = ["က", "ခ"]
    chunks = make_chunks(texts)
    status = make_status([(0.0, 4.0, 0.2), (4.2, 5.7, 0.2)], texts)

    result = build_beats(chunks, status, target=4.0, min_seconds=3.0, max_seconds=6.0)

    # The 4.2 s beat closes at target; the 1.7 s tail merges because 5.9 <= 6 + 1.
    assert result["stats"]["count"] == 1
    beat = result["beats"][0]
    assert beat["kind"] == "merged"
    assert beat["duration_seconds"] == pytest.approx(5.9, abs=0.001)
    assert beat["sentence_ids"] == ["s001", "s002"]
    assert_contiguous(result)
    assert_text_preserved(result, status)


def test_beats_are_contiguous_with_gaps_belonging_to_preceding_chunk():
    texts = ["က", "ခ", "ဂ"]
    chunks = make_chunks(texts)
    status = make_status([(0.0, 1.0, 0.2), (1.2, 4.0, 0.2), (4.2, 8.0, 0.3)], texts)

    result = build_beats(chunks, status)

    assert_contiguous(result)
    assert_text_preserved(result, status)
    assert result["narration_seconds"] == pytest.approx(8.3, abs=0.001)


def test_mismatched_sentence_ids_are_rejected():
    chunks = make_chunks(["က"])
    status = make_status([(0.0, 3.0, 0.0)], ["က"])
    status["chunks"][0]["sentence_id"] = "s059"

    with pytest.raises(ValueError, match="matching job files"):
        build_beats(chunks, status)


def test_mismatched_counts_are_rejected():
    chunks = make_chunks(["က"])
    status = make_status([(float(index), float(index + 1), 0.0) for index in range(59)], ["က"] * 59)

    with pytest.raises(ValueError, match="sentence counts differ"):
        build_beats(chunks, status)


def test_mismatched_text_is_rejected_ignoring_whitespace_only():
    chunks = make_chunks(["က ခ"])
    status = make_status([(0.0, 3.0, 0.0)], ["ကခ"])

    result = build_beats(chunks, status)
    assert result["beats"][0]["text"] == "က ခ"

    status["chunks"][0]["text"] = "ဂ"
    with pytest.raises(ValueError, match="text differs"):
        build_beats(chunks, status)


def test_missing_or_empty_chunks_are_rejected():
    status = make_status([(0.0, 3.0, 0.0)], ["က"])

    with pytest.raises(ValueError, match="matching job files"):
        build_beats({}, status)

    with pytest.raises(ValueError, match="matching job files"):
        build_beats(None, status)


def test_empty_status_raises():
    chunks = make_chunks(["က"])
    with pytest.raises(ValueError, match="matching job files"):
        build_beats(chunks, {"chunks": []})


def test_build_beats_for_job_rejects_mismatch_without_overwriting(tmp_path, monkeypatch):
    folder = tmp_path / "job-mismatch"
    voice_dir = folder / "voice_job"
    voice_dir.mkdir(parents=True)
    texts = ["က"]
    (voice_dir / "chunks.json").write_text(json.dumps(make_chunks(texts), ensure_ascii=False), encoding="utf-8")
    (voice_dir / "status.json").write_text(
        json.dumps(make_status([(0.0, 3.0, 0.0)] * 59, ["က"] * 59), ensure_ascii=False), encoding="utf-8"
    )
    existing = '{"sentinel": true}'
    (voice_dir / "beats.json").write_text(existing, encoding="utf-8")
    monkeypatch.setattr("app.settings.settings", lambda: {})

    with pytest.raises(ValueError, match="sentence counts differ"):
        build_beats_for_job(folder)

    assert (voice_dir / "beats.json").read_text(encoding="utf-8") == existing


def test_build_beats_for_job_missing_chunks_rejects_without_output(tmp_path):
    folder = tmp_path / "job-nocomp"
    voice_dir = folder / "voice_job"
    voice_dir.mkdir(parents=True)
    (voice_dir / "status.json").write_text(
        json.dumps(make_status([(0.0, 3.0, 0.0)], ["က"]), ensure_ascii=False), encoding="utf-8"
    )

    with pytest.raises(FileNotFoundError, match="matching job files"):
        build_beats_for_job(folder)

    assert not (voice_dir / "beats.json").exists()


def test_build_beats_for_job_writes_beats_json(tmp_path, monkeypatch):
    folder = tmp_path / "job-test"
    voice_dir = folder / "voice_job"
    voice_dir.mkdir(parents=True)
    texts = ["က", "ခ"]
    (voice_dir / "chunks.json").write_text(json.dumps(make_chunks(texts), ensure_ascii=False), encoding="utf-8")
    (voice_dir / "status.json").write_text(
        json.dumps(make_status([(0.0, 3.0, 0.0), (3.0, 6.0, 0.0)], texts), ensure_ascii=False), encoding="utf-8"
    )
    monkeypatch.setattr(
        "app.settings.settings",
        lambda: {"scenes": {"target_seconds": 5, "min_seconds": 3, "max_seconds": 7}},
    )

    result = build_beats_for_job(folder)

    path = voice_dir / "beats.json"
    assert path.is_file()
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved == result
    assert saved["job_id"] == "job-test"
    assert saved["target_seconds"] == 5.0
    assert saved["min_seconds"] == 3.0
    assert saved["max_seconds"] == 7.0
    assert saved["warnings"] == []
    assert saved["beats"][0]["sentence_ids"][0] == "s001"
    assert "က" in saved["beats"][0]["text"]


def test_build_beats_for_job_missing_status_raises(tmp_path):
    voice_dir = tmp_path / "voice_job"
    voice_dir.mkdir()
    (voice_dir / "chunks.json").write_text(json.dumps(make_chunks(["က"]), ensure_ascii=False), encoding="utf-8")
    with pytest.raises(FileNotFoundError, match="status.json"):
        build_beats_for_job(tmp_path)


def test_build_beats_for_job_falls_back_to_folder_name(tmp_path, monkeypatch):
    folder = tmp_path / "fallback-job"
    voice_dir = folder / "voice_job"
    voice_dir.mkdir(parents=True)
    chunks = make_chunks(["က"])
    chunks["job_id"] = ""
    (voice_dir / "chunks.json").write_text(json.dumps(chunks, ensure_ascii=False), encoding="utf-8")
    status = make_status([(0.0, 3.0, 0.0)], ["က"])
    status["job_id"] = ""
    (voice_dir / "status.json").write_text(json.dumps(status, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr("app.settings.settings", lambda: {})

    result = build_beats_for_job(folder)

    assert result["job_id"] == "fallback-job"
    assert result["target_seconds"] == beats.DEFAULT_TARGET
