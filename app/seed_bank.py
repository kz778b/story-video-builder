from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .llm import LLM
from .settings import settings

API_ROOT = "https://www.googleapis.com/youtube/v3"
BUCKET_LIMITS = {1: 13, 2: 13, 3: 13, 5: 13, 6: 8}
MAX_SELECTED = 60
MAX_DURATION_SECONDS = 20 * 60
SEED_FIELDS = ("bucket", "source_channel", "source_video_id", "source_title", "question",
               "assumed_answer", "mechanism", "impact", "key_facts", "status")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def parse_duration(value: str) -> int:
    match = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", str(value or ""))
    if not match:
        return 0
    hours, minutes, seconds = (int(part or 0) for part in match.groups())
    return hours * 3600 + minutes * 60 + seconds


def _safe_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else None
    except (OSError, ValueError, UnicodeDecodeError):
        return None


class SeedBankError(RuntimeError):
    pass


class YouTubeClient:
    def __init__(self, api_key: str | None, *, opener: Callable[..., Any] | None = None,
                 stub_mode: bool = False):
        self.api_key = api_key
        self.opener = opener or urlopen
        self.stub_mode = stub_mode

    def _request(self, resource: str, params: dict[str, Any]) -> dict[str, Any]:
        if self.stub_mode:
            return {}
        if not self.api_key:
            raise SeedBankError("YOUTUBE_API_KEY မတွေ့ပါ။ .env ထဲတွင် YOUTUBE_API_KEY ထည့်ပါ။")
        query = urlencode({key: value for key, value in {**params, "key": self.api_key}.items() if value is not None})
        request = Request(f"{API_ROOT}/{resource}?{query}", headers={"Accept": "application/json"})
        try:
            with self.opener(request, timeout=30) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            reason, message = "unknown", str(exc.reason or "HTTP error")
            try:
                payload = json.loads(exc.read().decode("utf-8"))
                errors = payload.get("error", {}).get("errors", []) if isinstance(payload, dict) else []
                if errors and isinstance(errors[0], dict):
                    reason = str(errors[0].get("reason") or reason)
                if isinstance(payload, dict):
                    message = str(payload.get("error", {}).get("message") or message)
            except (OSError, UnicodeDecodeError, ValueError, json.JSONDecodeError):
                pass
            raise SeedBankError(f"YouTube API HTTP {exc.code}: reason={reason}; message={message}") from exc
        except Exception as exc:
            raise SeedBankError(f"YouTube API ခေါ်ဆိုမှု မအောင်မြင်ပါ: {type(exc).__name__}") from exc
        if isinstance(payload, dict) and payload.get("error"):
            message = payload["error"].get("message", "YouTube API error")
            raise SeedBankError(str(message))
        return payload if isinstance(payload, dict) else {}

    def list_channel_videos(self, channel: dict[str, Any]) -> dict[str, Any]:
        name = str(channel.get("name", ""))
        if self.stub_mode:
            videos = []
            for index in range(4):
                videos.append({"video_id": f"stub-{channel.get('bucket')}-{index}-{re.sub(r'[^a-z0-9]', '', name.lower())[:8]}",
                               "title": f"{name} offline video {index + 1}", "duration_seconds": 600 + index,
                               "duration_iso": f"PT{10 + index}M", "view_count": 100000 - index * 1000,
                               "published_at": f"2026-01-{index + 1:02d}T00:00:00Z", "channel": name,
                               "bucket": channel.get("bucket"), "url": ""})
            return {"channel": name, "videos": videos, "resolved": True, "cached": False}
        channel_id = channel.get("channel_id")
        if not channel_id and channel.get("handle"):
            data = self._request("channels", {"part": "contentDetails,snippet", "forHandle": channel["handle"]})
            items = data.get("items") or []
            channel_id = items[0].get("id") if items else None
            if items:
                channel_id = str(channel_id)
        if not channel_id:
            return {"channel": name, "videos": [], "resolved": False, "error": "Channel handle/ID မသတ်မှတ်ရသေးပါ။"}
        channel_data = self._request("channels", {"part": "contentDetails", "id": channel_id})
        items = channel_data.get("items") or []
        uploads = items[0].get("contentDetails", {}).get("relatedPlaylists", {}).get("uploads") if items else None
        if not uploads:
            return {"channel": name, "videos": [], "resolved": False, "error": "Uploads playlist မတွေ့ပါ။"}
        playlist = self._request("playlistItems", {"part": "contentDetails,snippet", "playlistId": uploads, "maxResults": 50})
        ids = [item.get("contentDetails", {}).get("videoId") for item in playlist.get("items", [])]
        ids = [item for item in ids if item]
        details = self._request("videos", {"part": "snippet,contentDetails,statistics", "id": ",".join(ids)}) if ids else {}
        videos = []
        for item in details.get("items", []):
            snippet, content, stats = item.get("snippet", {}), item.get("contentDetails", {}), item.get("statistics", {})
            videos.append({"video_id": item.get("id", ""), "title": snippet.get("title", ""),
                           "duration_iso": content.get("duration", ""), "duration_seconds": parse_duration(content.get("duration", "")),
                           "view_count": int(stats.get("viewCount", 0) or 0), "published_at": snippet.get("publishedAt", ""),
                           "channel": name, "bucket": channel.get("bucket"), "url": f"https://www.youtube.com/watch?v={item.get('id', '')}"})
        return {"channel": name, "channel_id": channel_id, "videos": videos, "resolved": True, "cached": False}


class SeedBank:
    def __init__(self, root: Path, config: dict[str, Any] | None = None, *, client: YouTubeClient | None = None,
                 llm_factory: Callable[..., Any] | None = None):
        self.root = Path(root)
        self.config = config or settings()
        seed_config = self.config.get("seed_bank") if isinstance(self.config.get("seed_bank"), dict) else {}
        self.base = self.root / str(seed_config.get("path", "seed-bank"))
        self.cache_dir = self.base / "channel-cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.selection_path = self.base / "selection.json"
        self.seeds_path = self.base / "seeds.json"
        self.extraction_progress_path = self.base / "extraction-progress.json"
        self.client = client or YouTubeClient(self.config.get("youtube_api_key"), stub_mode=bool(self.config.get("stub_mode", True)))
        self.llm_factory = llm_factory or LLM

    @property
    def channels(self) -> list[dict[str, Any]]:
        raw = self.config.get("seed_bank", {}).get("channels", [])
        return [dict(item) for item in raw if isinstance(item, dict)]

    def _cache_path(self, channel: dict[str, Any]) -> Path:
        key = re.sub(r"[^a-z0-9]+", "-", str(channel.get("name", "channel")).lower()).strip("-")
        return self.cache_dir / f"{key}.json"

    def refresh(self, *, force: bool = False) -> dict[str, Any]:
        results, unresolved = [], []
        for channel in self.channels:
            path = self._cache_path(channel)
            cached = _safe_json(path) if not force else None
            if cached and isinstance(cached.get("videos"), list):
                result = {**cached, "cached": True}
            else:
                result = self.client.list_channel_videos(channel)
                result.update({"fetched_at": utc_now(), "bucket": channel.get("bucket"), "usage_note": channel.get("usage_note", "")})
                path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            results.append(result)
            if not result.get("resolved"):
                unresolved.append({"channel": result.get("channel"), "error": result.get("error", "မတွေ့ပါ")})
        return {"channels": results, "unresolved": unresolved, "cached": all(bool(item.get("cached")) for item in results) if results else True}

    def select(self, listing: dict[str, Any] | None = None) -> dict[str, Any]:
        listing = listing or self.refresh()
        diagnostics: dict[str, dict[str, Any]] = {str(bucket): {"fetched": 0, "duration_passed": 0,
            "scored": 0, "selected": 0, "rejected": {}} for bucket in BUCKET_LIMITS}
        candidates = []
        for channel_result in listing.get("channels", []):
            channel_name = str(channel_result.get("channel", ""))
            channel_bucket = channel_result.get("bucket")
            for raw_video in channel_result.get("videos", []):
                video = dict(raw_video)
                # Older caches stored bucket/channel only on the channel wrapper.
                # Hydrate those fields before applying selection rules.
                video.setdefault("bucket", channel_bucket)
                video.setdefault("channel", channel_name)
                bucket = str(video.get("bucket", ""))
                if bucket in diagnostics:
                    diagnostics[bucket]["fetched"] += 1
                else:
                    continue
                if int(video.get("duration_seconds", 0) or 0) > MAX_DURATION_SECONDS:
                    diagnostics[bucket]["rejected"]["over_20_minutes"] = diagnostics[bucket]["rejected"].get("over_20_minutes", 0) + 1
                    continue
                diagnostics[bucket]["duration_passed"] += 1
                # The score is deterministic: views dominate, publish time breaks ties.
                video["_selection_score"] = (int(video.get("view_count", 0) or 0), str(video.get("published_at", "")))
                candidates.append(video)
        candidates.sort(key=lambda video: video["_selection_score"], reverse=True)
        for video in candidates:
            bucket = str(video.get("bucket", ""))
            diagnostics[bucket]["scored"] += 1
        selected, per_channel, per_bucket = [], {}, {}
        for video in candidates:
            bucket = int(video.get("bucket", 0) or 0)
            if bucket not in BUCKET_LIMITS or per_bucket.get(bucket, 0) >= BUCKET_LIMITS[bucket]:
                if str(bucket) in diagnostics:
                    rejected = diagnostics[str(bucket)]["rejected"]
                    rejected["bucket_cap"] = rejected.get("bucket_cap", 0) + 1
                continue
            channel = str(video.get("channel", ""))
            if per_channel.get(channel, 0) >= 2:
                rejected = diagnostics[str(bucket)]["rejected"]
                rejected["channel_cap"] = rejected.get("channel_cap", 0) + 1
                continue
            video = dict(video)
            video.pop("_selection_score", None)
            video["url"] = video.get("url") or f"https://www.youtube.com/watch?v={video.get('video_id', '')}"
            selected.append(video)
            per_channel[channel] = per_channel.get(channel, 0) + 1
            per_bucket[bucket] = per_bucket.get(bucket, 0) + 1
            diagnostics[str(bucket)]["selected"] += 1
            if len(selected) >= MAX_SELECTED:
                break
        result = {"created_at": utc_now(), "confirmed": False, "selected": selected,
                  "counts": {str(bucket): per_bucket.get(bucket, 0) for bucket in BUCKET_LIMITS},
                  "selection_diagnostics": diagnostics,
                  "unresolved": listing.get("unresolved", []), "estimated_cost_usd": round(len(selected) * 0.02, 2)}
        self.selection_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return result

    def selection(self) -> dict[str, Any]:
        return _safe_json(self.selection_path) or {"confirmed": False, "selected": [], "counts": {}, "unresolved": []}

    def confirm(self) -> dict[str, Any]:
        selection = self.selection()
        if len(selection.get("selected", [])) > MAX_SELECTED:
            raise SeedBankError("ရွေးချယ်ထားသော video အရေအတွက်သည် ၆၀ ထက် မကျော်ရပါ။")
        selection["confirmed"] = True
        selection["confirmed_at"] = utc_now()
        self.selection_path.write_text(json.dumps(selection, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return selection

    def _save_seeds(self, seeds: dict[str, Any]) -> None:
        self.seeds_path.write_text(json.dumps(seeds, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def _save_extraction_progress(self, *, total: int, completed: int, failed: int, running: bool) -> None:
        progress = {"total": total, "completed": completed, "failed": failed, "running": running, "updated_at": utc_now()}
        self.extraction_progress_path.write_text(json.dumps(progress, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def extraction_progress(self) -> dict[str, Any]:
        progress = _safe_json(self.extraction_progress_path)
        if progress and progress.get("running"):
            return progress
        selected = self.selection().get("selected", [])
        records = self.seeds().get("seeds", [])
        selected_ids = {str(item.get("video_id")) for item in selected}
        extracted_ids = {str(item.get("source_video_id")) for item in records if item.get("status") == "unused"}
        failed = sum(1 for item in records if str(item.get("source_video_id")) in selected_ids and item.get("status") == "failed")
        return {"total": len(selected_ids), "completed": len(selected_ids & extracted_ids), "failed": failed, "running": False}

    def log_usage(self, job_id: str, record: dict[str, Any]) -> None:
        path = self.base / "usage.jsonl"
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({**record, "seed_video_id": job_id}, ensure_ascii=False) + "\n")

    def seeds(self) -> dict[str, Any]:
        value = _safe_json(self.seeds_path)
        return value if value and isinstance(value.get("seeds"), list) else {"seeds": []}

    def extract(self, *, ids: list[str] | None = None) -> dict[str, Any]:
        selection = self.selection()
        if not selection.get("confirmed"):
            raise SeedBankError("Video စာရင်းကို အရင်အတည်ပြုပေးပါ။")
        selected = selection.get("selected", [])
        if len(selected) > MAX_SELECTED:
            raise SeedBankError("ရွေးချယ်ထားသော video အရေအတွက်သည် ၆၀ ထက် မကျော်ရပါ။")
        wanted = set(ids or [str(item.get("video_id")) for item in selected])
        explicit_ids = set(ids or [])
        stored = self.seeds()
        by_id = {str(item.get("source_video_id")): item for item in stored["seeds"]}
        failures = []
        self._save_extraction_progress(total=len(wanted), completed=sum(1 for video_id in wanted if by_id.get(video_id, {}).get("status") == "unused"), failed=0, running=True)
        for video in selected:
            video_id = str(video.get("video_id"))
            if video_id not in wanted or (not explicit_ids and by_id.get(video_id, {}).get("status") == "unused"):
                continue
            if explicit_ids and video_id not in explicit_ids:
                continue
            try:
                if self.config.get("stub_mode", True):
                    seed = {"bucket": video.get("bucket"), "source_channel": video.get("channel"), "source_video_id": video_id,
                            "source_title": video.get("title", ""), "question": f"{video.get('title', '')} မှာ ဘာကြောင့် ဒီလိုဖြစ်တာလဲ?",
                            "assumed_answer": "လူအများထင်ထားသလိုပဲ ဖြစ်မယ်လို့ ယူဆကြသည်။", "mechanism": "အဓိက mechanism ကို နောက်ခံအချက်များက ရှင်းပြသည်။",
                            "impact": "သိရှိပြီးနောက် ကမ္ဘာကို ကြည့်ပုံ ပြောင်းလဲနိုင်သည်။", "key_facts": ["Offline stub fact 1", "Offline stub fact 2", "Offline stub fact 3"], "status": "unused"}
                else:
                    llm = self.llm_factory(self, config=self.config)
                    prompt = ("Extract factual seed material from the supplied YouTube video. Watch/listen to the video itself and do not infer facts from the URL, title, or generic assumptions. Return JSON with bucket, source_channel, "
                              "source_video_id, source_title, question, assumed_answer, mechanism, impact, and key_facts (3 to 6 facts). The question must explain a specific surprising event, mechanism, or human detail from this video.\nVideo URL: " + str(video.get("url")))
                    result = llm.generate(video_id, "seed_extraction", prompt, json_mode=True, job_type="extraction", retry_empty=False, video_url=str(video.get("url") or ""))
                    parsed = json.loads(result.text)
                    if isinstance(parsed, list):
                        objects = [item for item in parsed if isinstance(item, dict)]
                        parsed = next((item for item in objects if str(item.get("source_video_id", "")) == video_id), objects[0] if objects else None)
                    if not isinstance(parsed, dict):
                        raise SeedBankError("Seed output သည် object သို့မဟုတ် list မဟုတ်ပါ။")
                    seed = {field: parsed.get(field) for field in SEED_FIELDS if field != "status"}
                    seed["status"] = "unused"
                if not all(seed.get(field) for field in SEED_FIELDS if field not in {"key_facts", "status"}) or not isinstance(seed.get("key_facts"), list) or not 3 <= len(seed["key_facts"]) <= 6:
                    raise SeedBankError("Seed output မပြည့်စုံပါ။")
                seed["extracted_at"] = utc_now()
                by_id[video_id] = seed
            except Exception as exc:
                failure = {"bucket": video.get("bucket"), "source_channel": video.get("channel"), "source_video_id": video_id,
                           "source_title": video.get("title", ""), "status": "failed", "error": str(exc), "failed_at": utc_now()}
                by_id[video_id] = failure
                failures.append({"video_id": video_id, "error": str(exc)})
            self._save_extraction_progress(total=len(wanted), completed=sum(1 for wanted_id in wanted if by_id.get(wanted_id, {}).get("status") == "unused"), failed=sum(1 for wanted_id in wanted if by_id.get(wanted_id, {}).get("status") == "failed"), running=True)
        stored = {"updated_at": utc_now(), "seeds": list(by_id.values())}
        self._save_seeds(stored)
        self._save_extraction_progress(total=len(wanted), completed=sum(1 for video_id in wanted if by_id.get(video_id, {}).get("status") == "unused"), failed=sum(1 for video_id in wanted if by_id.get(video_id, {}).get("status") == "failed"), running=False)
        return {"seeds": stored["seeds"], "failed": failures}

    def summary(self) -> dict[str, Any]:
        counts = {str(bucket): {"extracted": 0, "failed": 0, "unused": 0} for bucket in BUCKET_LIMITS}
        for seed in self.seeds().get("seeds", []):
            bucket = str(seed.get("bucket"))
            if bucket in counts:
                counts[bucket][str(seed.get("status", "failed"))] = counts[bucket].get(str(seed.get("status", "failed")), 0) + 1
        return {"selection": self.selection(), "counts": counts, "seeds": self.seeds().get("seeds", [])}
