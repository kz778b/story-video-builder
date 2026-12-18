import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.seed_bank import BUCKET_LIMITS, SeedBank, SeedBankError, YouTubeClient, parse_duration


def config(tmp_path, channels=None, stub=True):
    return {"stub_mode": stub, "youtube_api_key": None, "seed_bank": {"path": "seed-bank", "channels": channels or [
        {"bucket": 1, "name": "One", "handle": None}, {"bucket": 2, "name": "Two", "handle": None},
        {"bucket": 3, "name": "Three", "handle": None}, {"bucket": 5, "name": "Five", "handle": None},
        {"bucket": 6, "name": "Six", "handle": None}]}}


def test_parse_duration_and_stub_has_no_network(tmp_path):
    called = []
    client = YouTubeClient(None, opener=lambda *args: called.append(args), stub_mode=True)
    result = client.list_channel_videos({"bucket": 1, "name": "Kurzgesagt"})
    assert parse_duration("PT1H2M3S") == 3723
    assert len(result["videos"]) == 4
    assert called == []


def test_cache_reused_and_unresolved_reported(tmp_path):
    channels = [{"bucket": 1, "name": "Unknown", "handle": None}]
    bank = SeedBank(tmp_path, config(tmp_path, channels))
    first = bank.refresh()
    second = bank.refresh()
    assert first["unresolved"] == []
    assert second["cached"] is True
    assert (tmp_path / "seed-bank" / "channel-cache" / "unknown.json").exists()


def test_selection_caps_buckets_channels_and_total(tmp_path):
    channels = [{"bucket": bucket, "name": f"channel-{bucket}-{index}", "handle": None}
                for bucket in BUCKET_LIMITS for index in range(10)]
    bank = SeedBank(tmp_path, config(tmp_path, channels))
    selected = bank.select(bank.refresh())
    assert len(selected["selected"]) == 60
    assert selected["counts"] == {str(bucket): limit for bucket, limit in BUCKET_LIMITS.items()}
    per_channel = {}
    for video in selected["selected"]:
        per_channel[video["channel"]] = per_channel.get(video["channel"], 0) + 1
    assert max(per_channel.values()) <= 2


def test_extraction_requires_confirmation_and_stub_persists(tmp_path):
    bank = SeedBank(tmp_path, config(tmp_path, [{"bucket": 1, "name": "One", "handle": None}]))
    bank.select(bank.refresh())
    with pytest.raises(SeedBankError, match="အရင်အတည်ပြု"):
        bank.extract()
    bank.confirm()
    result = bank.extract()
    assert result["seeds"]
    seed = result["seeds"][0]
    assert seed["status"] == "unused"
    assert 3 <= len(seed["key_facts"]) <= 6
    again = bank.extract()
    assert len(again["seeds"]) == len(result["seeds"])


def test_extraction_accepts_single_item_list_response(tmp_path):
    class Result:
        text = '[{"bucket": 1, "source_channel": "One", "source_video_id": "v1", "source_title": "Title", "question": "Q", "assumed_answer": "A", "mechanism": "M", "impact": "I", "key_facts": ["a", "b", "c"]}]'

    class FakeLLM:
        def __init__(self, *args, **kwargs):
            pass
        def generate(self, *args, **kwargs):
            return Result()

    bank = SeedBank(tmp_path, config(tmp_path, [{"bucket": 1, "name": "One", "handle": None}], stub=False), llm_factory=FakeLLM)
    bank._save_seeds({"seeds": []})
    bank._save_seeds({"seeds": [{"bucket": 1, "source_video_id": "v1", "status": "failed"}]})
    bank.selection_path.write_text(json.dumps({"confirmed": True, "selected": [{"bucket": 1, "channel": "One", "video_id": "v1", "title": "Title", "url": "https://youtube.com/watch?v=v1"}]}), encoding="utf-8")
    result = bank.extract(ids=["v1"])
    assert result["failed"] == []
    assert bank.seeds()["seeds"][0]["status"] == "unused"


def test_extraction_progress_counts_selected_records(tmp_path):
    bank = SeedBank(tmp_path, config(tmp_path, [{"bucket": 1, "name": "One", "handle": None}]))
    bank.selection_path.write_text(json.dumps({"confirmed": True, "selected": [{"video_id": "v1"}, {"video_id": "v2"}]}), encoding="utf-8")
    bank._save_seeds({"seeds": [{"source_video_id": "v1", "status": "unused"}, {"source_video_id": "v2", "status": "failed"}]})
    progress = bank.extraction_progress()
    assert progress == {"total": 2, "completed": 1, "failed": 1, "running": False}


def test_selection_hydrates_bucket_from_cached_channel_wrapper_and_reports_diagnostics(tmp_path):
    bank = SeedBank(tmp_path, config(tmp_path, [{"bucket": 1, "name": "Cached", "handle": None}]))
    listing = {"channels": [{"channel": "Cached", "bucket": 1, "videos": [
        {"video_id": "short", "title": "Short", "duration_seconds": 60, "view_count": 20},
        {"video_id": "long", "title": "Long", "duration_seconds": 21 * 60, "view_count": 100},
    ]}], "unresolved": []}
    result = bank.select(listing)
    assert [item["video_id"] for item in result["selected"]] == ["short"]
    diagnostics = result["selection_diagnostics"]["1"]
    assert diagnostics["fetched"] == 2
    assert diagnostics["duration_passed"] == 1
    assert diagnostics["scored"] == 1
    assert diagnostics["rejected"]["over_20_minutes"] == 1


def test_missing_key_is_burmese_and_no_network(tmp_path):
    client = YouTubeClient(None, stub_mode=False, opener=lambda *args: pytest.fail("network called"))
    with pytest.raises(SeedBankError, match="YOUTUBE_API_KEY"):
        client.list_channel_videos({"bucket": 1, "name": "No key", "handle": "@missing"})
