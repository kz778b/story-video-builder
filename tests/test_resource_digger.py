from app import resource_digger as rd


def test_parse_srv1_plain_text():
    raw = (b'<?xml version="1.0" encoding="utf-8"?><transcript>'
           b'<text start="0" dur="2">Hello &amp; welcome</text>'
           b'<text start="2" dur="2">to the   show</text></transcript>')
    assert rd.parse_srv1(raw) == "Hello & welcome to the show"


def _video(video_id, views):
    return {"video_id": video_id, "title": video_id, "channel": "C", "bucket": 1,
            "duration_seconds": 600, "view_count": views, "published_at": "", "url": ""}


def test_dig_caches_and_stops_on_rate_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(rd, "RESOURCE_DIR", tmp_path)
    monkeypatch.setattr(rd, "TRANSCRIPT_DIR", tmp_path / "transcripts")
    monkeypatch.setattr(rd, "INDEX_PATH", tmp_path / "index.json")
    monkeypatch.setattr(rd, "collect_videos",
                        lambda: [_video("a", 9), _video("b", 8), _video("c", 7)])
    monkeypatch.setattr(rd, "known_seed_ids", lambda: set())

    def fake(video_id):
        if video_id == "a":
            return "word " * 200, "auto"
        if video_id == "b":
            return None
        raise rd.RateLimited("429")

    result = rd.dig(limit=10, pause=0, fetcher=fake, sleep=lambda _: None)
    assert result["dug"] == 1 and result["no_caption"] == 1 and result["rate_limited"]
    assert (tmp_path / "transcripts" / "a.txt").exists()

    # Resume digs only what is left; checked videos are never re-dug.
    result = rd.dig(limit=10, pause=0,
                    fetcher=lambda _: ("word " * 200, "manual"), sleep=lambda _: None)
    assert result["queued"] == 1 and result["dug"] == 1
