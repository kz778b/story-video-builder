"""Caption-first resource digger.

Reads the source-channel video lists already cached by the seed bank,
downloads each video's original English caption track (creator subtitles
first, auto captions as fallback) with yt-dlp, and caches the transcript
text under app/resource-bank/. No model calls, no cost.

Rules learned from the 2026-12-19 test:
- Request exact languages only (en, en-orig). Asking for en.* also pulls
  machine-translated tracks and triggers YouTube rate limits.
- Dig slowly, one video at a time, with a pause between videos.
- Cache every transcript; never dig the same video twice.
- On HTTP 429, stop the whole run and report; do not retry around it.

Run from the repo folder:
    python -m app.resource_digger --limit 20
    python -m app.resource_digger --status
"""
from __future__ import annotations

import argparse
import html
import json
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

APP_DIR = Path(__file__).resolve().parent
SEED_BANK_DIR = APP_DIR / "seed-bank"
CHANNEL_CACHE_DIR = SEED_BANK_DIR / "channel-cache"
RESOURCE_DIR = APP_DIR / "resource-bank"
TRANSCRIPT_DIR = RESOURCE_DIR / "transcripts"
INDEX_PATH = RESOURCE_DIR / "index.json"

CAPTION_LANGS = ["en", "en-orig"]
DEFAULT_PAUSE_SECONDS = 4.0
MIN_WORDS = 80  # shorter than this is not usable resource material


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def load_index() -> dict[str, Any]:
    value = _safe_json(INDEX_PATH)
    if value and isinstance(value.get("videos"), dict):
        return value
    return {"updated_at": None, "videos": {}}


def save_index(index: dict[str, Any]) -> None:
    RESOURCE_DIR.mkdir(parents=True, exist_ok=True)
    index["updated_at"] = utc_now()
    INDEX_PATH.write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def known_seed_ids() -> set[str]:
    data = _safe_json(SEED_BANK_DIR / "seeds.json") or {}
    return {str(s.get("source_video_id")) for s in data.get("seeds", []) if s.get("source_video_id")}


def collect_videos() -> list[dict[str, Any]]:
    """All videos from cached channel lists, de-duplicated, best first."""
    videos: dict[str, dict[str, Any]] = {}
    if not CHANNEL_CACHE_DIR.exists():
        return []
    for path in sorted(CHANNEL_CACHE_DIR.glob("*.json")):
        data = _safe_json(path) or {}
        for video in data.get("videos", []):
            video_id = str(video.get("video_id") or "")
            if not video_id or video_id in videos:
                continue
            videos[video_id] = {
                "video_id": video_id,
                "title": video.get("title", ""),
                "channel": video.get("channel") or data.get("channel", ""),
                "bucket": video.get("bucket") or data.get("bucket"),
                "duration_seconds": int(video.get("duration_seconds") or 0),
                "view_count": int(video.get("view_count") or 0),
                "published_at": video.get("published_at", ""),
                "url": video.get("url") or f"https://www.youtube.com/watch?v={video_id}",
            }
    # Balance across buckets and channels: most-viewed-first alone digs one
    # giant channel (OverSimplified) for hours and starves other buckets.
    # Round-robin buckets, and inside a bucket round-robin channels,
    # keeping most-viewed-first within each channel.
    by_bucket: dict[Any, dict[str, list[dict[str, Any]]]] = {}
    for video in videos.values():
        by_bucket.setdefault(video["bucket"], {}).setdefault(video["channel"], []).append(video)
    for channels in by_bucket.values():
        for items in channels.values():
            items.sort(key=lambda v: (v["view_count"], v["published_at"]), reverse=True)
    ordered: list[dict[str, Any]] = []
    buckets = sorted(by_bucket, key=lambda b: (b is None, b))
    while True:
        progressed = False
        for bucket in buckets:
            channels = by_bucket[bucket]
            # channel whose next video has the most views goes first this round
            ready = [(items[0]["view_count"], name) for name, items in channels.items() if items]
            if not ready:
                continue
            progressed = True
            ordered.append(channels[max(ready)[1]].pop(0))
        if not progressed:
            return ordered


def parse_srv1(raw: bytes) -> str:
    """srv1 caption XML -> plain transcript text, each line once."""
    root = ET.fromstring(raw)
    lines = []
    for node in root.iter("text"):
        text = html.unescape("".join(node.itertext())).strip()
        text = re.sub(r"\s+", " ", text)
        if text:
            lines.append(text)
    return " ".join(lines)


class RateLimited(RuntimeError):
    pass


class BotCheck(RuntimeError):
    """YouTube wants sign-in proof; stop the run, never mark no_caption."""
    pass


def fetch_caption(video_id: str, *, cookies_browser: str | None = None,
                  cookies_file: str | None = None) -> tuple[str, str] | None:
    """Return (transcript, caption_kind) or None when no English caption.

    Raises RateLimited on HTTP 429 so the caller stops the run.
    """
    try:
        from yt_dlp import YoutubeDL
        from yt_dlp.utils import DownloadError
    except ImportError as exc:
        raise RuntimeError("yt-dlp မရှိသေးပါ။ pip install yt-dlp အရင် run ပေးပါ။") from exc

    options = {
        "skip_download": True,
        "writesubtitles": True,
        "writeautomaticsub": True,
        "subtitleslangs": CAPTION_LANGS,
        "subtitlesformat": "srv1",
        "quiet": True,
        "no_warnings": True,
        "socket_timeout": 30,
    }
    if cookies_browser:
        options["cookiesfrombrowser"] = (cookies_browser,)
    if cookies_file:
        options["cookiefile"] = cookies_file
    try:
        from yt_dlp.networking.impersonate import ImpersonateTarget
        options["impersonate"] = ImpersonateTarget("chrome")
    except Exception:
        pass  # curl_cffi not installed; plain requests still work
    url = f"https://www.youtube.com/watch?v={video_id}"
    try:
        with YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
    except DownloadError as exc:
        message = str(exc)
        if "429" in message:
            raise RateLimited(message) from exc
        if "cookie" in message.lower() or "DPAPI" in message:
            raise BotCheck(message) from exc
        if "not a bot" in message or "Sign in to confirm" in message:
            raise BotCheck(message) from exc
        return None
    if not info:
        return None

    # Creator subtitles beat auto captions; exact English only.
    for kind, tracks in (("manual", info.get("subtitles") or {}),
                         ("auto", info.get("automatic_captions") or {})):
        for lang in CAPTION_LANGS:
            for track in tracks.get(lang, []):
                if track.get("ext") != "srv1" or not track.get("url"):
                    continue
                raw = _download(track["url"])
                if raw is None:
                    continue
                text = parse_srv1(raw)
                if len(text.split()) >= MIN_WORDS:
                    return text, kind
                return None  # caption exists but too short to use
    return None


def _download(url: str) -> bytes | None:
    import urllib.error
    import urllib.request

    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            raise RateLimited(f"HTTP 429 fetching caption") from exc
        return None
    except OSError:
        return None


def dig(limit: int = 20, *, pause: float = DEFAULT_PAUSE_SECONDS,
        cookies_browser: str | None = None, cookies_file: str | None = None,
        fetcher: Callable[..., tuple[str, str] | None] | None = None,
        sleep: Callable[[float], None] = time.sleep) -> dict[str, Any]:
    index = load_index()
    records: dict[str, Any] = index["videos"]
    seeds = known_seed_ids()
    queue = [v for v in collect_videos()
             if v["video_id"] not in records and v["video_id"] not in seeds]
    if fetcher is None:
        fetcher = lambda vid: fetch_caption(vid, cookies_browser=cookies_browser, cookies_file=cookies_file)
    result = {"queued": len(queue), "dug": 0, "no_caption": 0, "failed": 0,
              "rate_limited": False, "bot_check": False, "titles": []}
    TRANSCRIPT_DIR.mkdir(parents=True, exist_ok=True)

    for video in queue[:limit]:
        video_id = video["video_id"]
        try:
            found = fetcher(video_id)
        except RateLimited:
            result["rate_limited"] = True
            break
        except BotCheck:
            result["bot_check"] = True
            break
        except Exception as exc:  # keep digging the rest
            records[video_id] = {**video, "status": "failed", "error": str(exc)[:300],
                                 "checked_at": utc_now()}
            result["failed"] += 1
            save_index(index)
            sleep(pause)
            continue
        if found is None:
            records[video_id] = {**video, "status": "no_caption", "checked_at": utc_now()}
            result["no_caption"] += 1
        else:
            text, kind = found
            path = TRANSCRIPT_DIR / f"{video_id}.txt"
            path.write_text(text + "\n", encoding="utf-8")
            records[video_id] = {**video, "status": "dug", "caption_kind": kind,
                                 "words": len(text.split()),
                                 "transcript": f"transcripts/{video_id}.txt",
                                 "dug_at": utc_now()}
            result["dug"] += 1
            result["titles"].append(f"{video['channel']} — {video['title']} ({len(text.split())} words)")
        save_index(index)
        sleep(pause)
    save_index(index)
    result["bank"] = status(index)
    return result


def status(index: dict[str, Any] | None = None) -> dict[str, Any]:
    index = index or load_index()
    records = index["videos"].values()
    counts = {"dug": 0, "no_caption": 0, "failed": 0}
    words = 0
    for record in records:
        counts[record.get("status", "failed")] = counts.get(record.get("status", "failed"), 0) + 1
        words += int(record.get("words") or 0)
    total = len(collect_videos())
    return {"source_videos": total, "checked": len(index["videos"]),
            "remaining": max(total - len(index["videos"]) - len(known_seed_ids()), 0),
            "words": words, **counts}


def main() -> None:
    parser = argparse.ArgumentParser(description="Caption resource digger")
    parser.add_argument("--limit", type=int, default=20, help="videos to dig this run")
    parser.add_argument("--pause", type=float, default=DEFAULT_PAUSE_SECONDS,
                        help="seconds to wait between videos")
    parser.add_argument("--status", action="store_true", help="show bank status only")
    parser.add_argument("--forget-no-caption", action="store_true",
                        help="clear no_caption marks (e.g. made during a bot-check run)")
    parser.add_argument("--cookies-file", default=None,
                        help="exported cookies.txt file for YouTube sign-in")
    parser.add_argument("--cookies-browser", default=None,
                        help="browser to take YouTube sign-in cookies from, e.g. chrome")
    args = parser.parse_args()
    if args.forget_no_caption:
        index = load_index()
        before = len(index["videos"])
        index["videos"] = {k: v for k, v in index["videos"].items()
                           if v.get("status") != "no_caption"}
        save_index(index)
        print(f"no_caption မှတ်တမ်း {before - len(index['videos'])} ခု ဖျက်ပြီး၊ ပြန်တူးလို့ရပြီ။")
        return
    if args.status:
        print(json.dumps(status(), ensure_ascii=False, indent=2))
        return
    result = dig(limit=args.limit, pause=args.pause, cookies_browser=args.cookies_browser, cookies_file=args.cookies_file)
    for title in result["titles"]:
        print("dug:", title)
    print(json.dumps({k: v for k, v in result.items() if k != "titles"},
                     ensure_ascii=False, indent=2))
    if result["bot_check"]:
        print("YouTube က bot စစ်နေလို့ ရပ်လိုက်တယ်။ Chrome မှာ YouTube sign in "
              "ဝင်ထားပြီး --cookies-browser chrome နဲ့ ပြန် run ပါ။")
    if result["rate_limited"]:
        print("YouTube rate limit ထိသွားလို့ ရပ်လိုက်တယ်။ နောက်မှ ပြန် run ရင် "
              "တူးပြီးသားတွေကို ကျော်ပြီး ဆက်တူးမယ်။")


if __name__ == "__main__":
    main()
