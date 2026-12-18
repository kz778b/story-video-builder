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


def test_missing_key_is_burmese_and_no_network(tmp_path):
    client = YouTubeClient(None, stub_mode=False, opener=lambda *args: pytest.fail("network called"))
    with pytest.raises(SeedBankError, match="YOUTUBE_API_KEY"):
        client.list_channel_videos({"bucket": 1, "name": "No key", "handle": "@missing"})
