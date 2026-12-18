from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

BUCKETS = (1, 2, 3, 5, 6)
CANDIDATES_PER_BUCKET = 4
JUDGE_ROLES = ("viewer_judge", "editor_judge", "skeptic_judge")
ROUND_ESTIMATE_USD = 0.20
STALE_ROUND_SECONDS = 10 * 60

CANDIDATE_FIELDS = (
    "title_my", "hook_my", "assumed_answer", "mechanism", "layers",
    "concrete_example", "changed_view", "source_seed_ids",
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return default


def _write(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def validate_candidate(value: Any, bucket: int | None = None) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("candidate must be an object")
    result = {field: value.get(field) for field in CANDIDATE_FIELDS}
    for field in ("title_my", "hook_my", "assumed_answer", "mechanism", "concrete_example", "changed_view"):
        result[field] = _text(result[field])
        if not result[field]:
            raise ValueError(f"missing candidate field: {field}")
    if not isinstance(result["layers"], list) or not 4 <= len(result["layers"]) <= 5:
        raise ValueError("candidate must have 4 to 5 layers")
    result["layers"] = [_text(item) for item in result["layers"]]
    if any(not item for item in result["layers"]):
        raise ValueError("candidate layers must be non-empty")
    if not isinstance(result["source_seed_ids"], list) or not result["source_seed_ids"]:
        raise ValueError("candidate must name source seed ids")
    result["source_seed_ids"] = [str(item) for item in result["source_seed_ids"] if str(item)]
    if bucket == 3 and not (_text(value.get("named_place_event")) and _text(value.get("when"))):
        raise ValueError("bucket 3 requires a named place/event and when")
    if bucket == 5:
        milestones = value.get("life_course_milestones")
        if not isinstance(milestones, list) or len(milestones) < 3 or not value.get("viewer_life_comparisons"):
            raise ValueError("bucket 5 requires life-course milestones and viewer comparisons")
        if not value.get("past_or_controlled_society"):
            raise ValueError("bucket 5 requires a past or controlled society")
    if bucket == 6:
        scenes = value.get("room_scale_scenes")
        if not isinstance(scenes, list) or len(scenes) < 3 or not value.get("real_anchor"):
            raise ValueError("bucket 6 requires 3 room-scale scenes and a real anchor")
        if not (value.get("unknown_place_or_world") or value.get("changed_world_rule")):
            raise ValueError("bucket 6 requires an unknown world or changed rule")
    return result | {key: value[key] for key in ("named_place_event", "when", "life_course_milestones", "viewer_life_comparisons", "past_or_controlled_society", "room_scale_scenes", "real_anchor", "unknown_place_or_world", "changed_world_rule") if key in value}


def _stub_candidate(bucket: int, index: int, seed: dict[str, Any]) -> dict[str, Any]:
    seed_id = str(seed.get("source_video_id", f"stub-{bucket}-{index}"))
    title = f"Bucket {bucket} အံ့ဩစရာ အကြောင်း {index + 1}"
    candidate: dict[str, Any] = {
        "bucket": bucket, "candidate_id": f"b{bucket}-c{index + 1}",
        "title_my": title, "hook_my": "ခင်ဗျားထင်ထားတာနဲ့ တကယ်ဖြစ်နေတာ မတူနိုင်ဘူးနော်။",
        "assumed_answer": "လူအများထင်ထားသလို အလွယ်တကူဖြစ်တာ မဟုတ်ပါ။",
        "mechanism": "အခြေအနေ၊ အလေ့အကျင့်နဲ့ အကြောင်းရင်းတွေ ဆက်စပ်ပြီး ဖြစ်လာတဲ့ mechanism ပါ။",
        "layers": [f"မေးခွန်းအသစ် {n}: ဒီအချက်က ဘာကြောင့်ဖြစ်တာလဲ?" for n in range(1, 5)],
        "concrete_example": "လက်တွေ့စမ်းသပ်မှုနဲ့ တိကျတဲ့ ဖြစ်ရပ်တစ်ခုကို နှိုင်းယှဉ်ပြမယ်။",
        "changed_view": "အရင်က ရိုးရိုးကံကြမ္မာလို့ထင် → အခုတော့ အကြောင်းရင်းဆက်စပ်မှုကို မြင်လာမယ်။",
        "source_seed_ids": [seed_id], "named_place_event": "ရန်ကုန်ဖြစ်ရပ်", "when": "၁၉၄၂ ခုနှစ်",
        "life_course_milestones": ["မွေးဖွားချိန်", "လူငယ်ဘဝ", "အသက်ကြီးချိန်"],
        "viewer_life_comparisons": "ခင်ဗျားဘဝအဆင့်တွေနဲ့ အခါအားလျော်စွာ နှိုင်းမယ်။",
        "past_or_controlled_society": "အတိတ်က ထိန်းချုပ်ထားသော လူ့အဖွဲ့အစည်း",
        "room_scale_scenes": ["အခန်းတစ်ခန်း", "စမ်းသပ်ခန်း", "ဘူတာရုံအတွင်း"],
        "real_anchor": "တိုင်းတာထားတဲ့ စမ်းသပ်ချက်တစ်ခု", "unknown_place_or_world": "မသိသေးတဲ့ကမ္ဘာထဲ ဝင်မယ်",
        "changed_world_rule": "ကမ္ဘာ့စည်းမျဉ်းတစ်ခု ပြောင်းသွားမယ်",
    }
    return candidate


def judge_candidates(candidates: list[dict[str, Any]], judge_results: dict[str, list[dict[str, Any]]] | None = None, required_votes: int = 3) -> list[dict[str, Any]]:
    judge_results = judge_results or {}
    by_id: dict[str, dict[str, Any]] = {}
    for candidate in candidates:
        cid = str(candidate["candidate_id"])
        votes: dict[str, dict[str, Any]] = {}
        for role in JUDGE_ROLES:
            item = next((row for row in judge_results.get(role, []) if str(row.get("candidate_id")) == cid), None)
            if item:
                votes[role] = {"decision": item.get("decision", "waiting"), "weakest_point": _text(item.get("weakest_point"))}
        passes = sum(item.get("decision") == "pass" for item in votes.values())
        rejects = sum(item.get("decision") == "reject" for item in votes.values())
        status = "champion" if len(votes) == required_votes and passes == required_votes else "waiting" if passes >= 1 else "rejected"
        by_id[cid] = {**candidate, "judge_votes": votes, "passes": passes, "rejects": rejects,
                      "status": status, "dissent": [item["weakest_point"] for item in votes.values() if item.get("decision") != "pass" and item.get("weakest_point")]}
    return list(by_id.values())


def select_champions(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    shown: list[dict[str, Any]] = []
    for bucket in BUCKETS:
        pool = [card for card in cards if int(card.get("bucket", 0)) == bucket and card.get("status") == "champion"]
        if pool:
            shown.append(sorted(pool, key=lambda card: (-int(card.get("passes", 0)), int(card.get("rejects", 0)), -int(bool(card.get("judge_votes", {}).get("editor_judge", {}).get("decision") == "pass"))))[0])
    return shown


class ChampionService:
    def __init__(self, root: Path, config: dict[str, Any], *, llm_factory: Callable[..., Any] | None = None):
        self.root = Path(root)
        self.config = config
        self.base = self.root / str(config.get("champions", {}).get("path", "champions"))
        self.state_path = self.base / "state.json"
        self.llm_factory = llm_factory

    def state(self) -> dict[str, Any]:
        return _read(self.state_path, {"rounds": [], "reserve": [], "waiting": [], "rejected": [], "progress": {"state": "idle", "running": False}})

    def is_running(self) -> bool:
        progress = self.state().get("progress", {})
        if not progress.get("running"):
            return False
        stamp = progress.get("updated_at")
        try:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(str(stamp))).total_seconds()
        except (TypeError, ValueError):
            age = STALE_ROUND_SECONDS + 1
        return age <= STALE_ROUND_SECONDS

    def recover_stale(self) -> bool:
        state = self.state()
        if not state.get("progress", {}).get("running") or self.is_running():
            return False
        state["progress"] = {**state.get("progress", {}), "running": False, "state": "stale", "message_my": "အရင် round ပြတ်တောက်သွားပါသည်။ Round အသစ် စနိုင်ပါပြီ။", "updated_at": utc_now()}
        self._save(state)
        return True

    def _llm(self):
        from .llm import LLM
        from .idea_engine.store import IdeaStore
        return LLM(IdeaStore(self.base), config=self.config, provider=self.llm_factory() if self.llm_factory else None)

    def _generate_bucket(self, bucket: int, seeds: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if self.config.get("stub_mode", True):
            return [_stub_candidate(bucket, index, seeds[index % len(seeds)] if seeds else {}) for index in range(CANDIDATES_PER_BUCKET)]
        prompt = (f"Generate exactly 4 original Burmese story candidate cards for bucket {bucket}. Use only the supplied seeds as factual ingredients; build a new angle and do not copy source structure, order, or conclusion. "
                  'Return JSON object {"candidates":[...]} with title_my, hook_my, assumed_answer, mechanism, layers (4 or 5 escalating strings), concrete_example, changed_view, and source_seed_ids as an array of the exact supplied source_video_id values. Do not omit source_seed_ids. Apply all bucket rules from the task.\nSUPPLIED SEEDS (use these IDs):\n' + json.dumps(seeds, ensure_ascii=False))
        result = self._llm().generate(f"champions-bucket-{bucket}", "champion_generation", prompt, json_mode=True, job_type="candidate", retry_empty=False, timeout_seconds=120)
        parsed = json.loads(result.text)
        values = parsed.get("candidates") if isinstance(parsed, dict) else parsed
        if not isinstance(values, list) or len(values) != CANDIDATES_PER_BUCKET:
            raise ValueError(f"bucket {bucket} candidate count is invalid")
        fallback_ids = [str(seed.get("source_video_id")) for seed in seeds if seed.get("source_video_id")]
        normalized = []
        for index, value in enumerate(values):
            value = dict(value)
            raw_ids = value.get("source_seed_ids") or value.get("seed_ids") or value.get("source_seeds")
            value["source_seed_ids"] = [str(item) for item in raw_ids] if isinstance(raw_ids, list) and raw_ids else fallback_ids
            normalized.append(validate_candidate(value, bucket) | {"bucket": bucket, "candidate_id": f"b{bucket}-c{index + 1}"})
        return normalized

    def _judge(self, role: str, cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
        if self.config.get("stub_mode", True):
            return [{"candidate_id": card["candidate_id"], "decision": "pass" if (index + len(role)) % 3 else "reject", "weakest_point": "အလွှာတစ်ခု ထပ်မံတိကျစေရန်လိုသည်။"} for index, card in enumerate(cards)]
        prompt = ('Judge all candidate cards independently. Return JSON {"judgments":[{"candidate_id":string,"decision":"pass"|"waiting"|"reject","weakest_point":string]}. Do not score numerically.\n' + json.dumps(cards, ensure_ascii=False))
        result = self._llm().generate(f"champions-judge-{role}", "champion_judge", prompt, json_mode=True, job_type=role, retry_empty=False, timeout_seconds=120)
        parsed = json.loads(result.text)
        values = parsed.get("judgments") if isinstance(parsed, dict) else parsed
        if not isinstance(values, list):
            raise ValueError("judge response is invalid")
        return values


    def estimate(self) -> dict[str, Any]:
        return {"estimated_cost_usd": ROUND_ESTIMATE_USD, "generation_calls": 5, "judge_calls": 3}

    def _save(self, state: dict[str, Any]) -> None:
        _write(self.state_path, state)

    def run_round(self) -> dict[str, Any]:
        state = self.state()
        progress = {"state": "generating", "running": True, "message_my": "အကြံကတ်များ ထုတ်နေသည်…", "updated_at": utc_now()}
        state["progress"] = progress
        self._save(state)
        seeds_data = _read(self.root / "seed-bank" / "seeds.json", {"seeds": []})
        unused = [item for item in seeds_data.get("seeds", []) if item.get("status") == "unused" and not item.get("cooldown_until")]
        reserve_pool = []
        for item in state.get("reserve", []):
            if int(item.get("non_selection_count", 0)) >= 3:
                state.setdefault("waiting", []).append({**item, "status": "waiting", "reason": "၃ ကြိမ် မရွေးချယ်ခံရပါ။"})
            else:
                reserve_pool.append({**item, "_reserve": True})
        state["reserve"] = []
        reserve_cards = list(reserve_pool)
        cards: list[dict[str, Any]] = list(reserve_cards)
        fresh_by_bucket: dict[int, list[dict[str, Any]]] = {}
        for bucket in BUCKETS:
            bucket_seeds = [item for item in unused if str(item.get("bucket")) == str(bucket)][:4]
            if bucket == 6 and self._bucket6_capped(state):
                continue
            fresh_by_bucket[bucket] = bucket_seeds
        generated_by_bucket: dict[int, list[dict[str, Any]]] = {}
        generation_failures: list[dict[str, str]] = []
        def generate_one(bucket: int, bucket_seeds: list[dict[str, Any]]):
            if self.config.get("stub_mode", True):
                return [_stub_candidate(bucket, index, bucket_seeds[index % len(bucket_seeds)] if bucket_seeds else {}) for index in range(CANDIDATES_PER_BUCKET)]
            return self._generate_bucket(bucket, bucket_seeds)
        with ThreadPoolExecutor(max_workers=len(fresh_by_bucket) or 1) as pool:
            futures = {pool.submit(generate_one, bucket, seeds): bucket for bucket, seeds in fresh_by_bucket.items()}
            for future in as_completed(futures):
                bucket = futures[future]
                try:
                    generated_by_bucket[bucket] = future.result(timeout=120)
                except Exception as exc:
                    generation_failures.append({"bucket": str(bucket), "error": f"{type(exc).__name__}: {exc}"})
        for bucket, generated in generated_by_bucket.items():
            cards.extend(validate_candidate(item, bucket) | {"bucket": bucket, "candidate_id": f"b{bucket}-c{index + 1}"} for index, item in enumerate(generated))
        state["generated_candidates"] = [dict(card) for card in cards if not card.get("_reserve")]
        state["generation_failures"] = generation_failures
        self._save({**state, "progress": progress})
        progress.update({"state": "judging", "message_my": "Judge panel က စစ်ဆေးနေသည်…", "updated_at": utc_now()})
        self._save({**state, "progress": progress})
        judge_results: dict[str, list[dict[str, Any]]] = {}
        judge_failures: list[dict[str, str]] = []
        fresh_cards = [card for card in cards if not card.get("_reserve")]
        for card in fresh_cards:
            card.pop("_reserve", None)
        with ThreadPoolExecutor(max_workers=len(JUDGE_ROLES)) as pool:
            futures = {pool.submit(self._judge, role, fresh_cards): role for role in JUDGE_ROLES}
            for future in as_completed(futures):
                role = futures[future]
                try:
                    judge_results[role] = future.result(timeout=120)
                except Exception as exc:
                    judge_failures.append({"role": role, "error": f"{type(exc).__name__}: {exc}"})
        if fresh_cards and len(judge_results) < 2:
            raise ValueError("Judge panel မှ အနည်းဆုံး judge နှစ်ဦး၏ အဖြေလိုအပ်ပါသည်။")
        judged_fresh = judge_candidates(fresh_cards, judge_results, required_votes=len(judge_results)) if fresh_cards else []
        judged = list(reserve_cards) + judged_fresh
        for card in judged:
            if card in reserve_cards:
                card["status"] = "champion"
                card.setdefault("judge_votes", {})
                card["passes"] = sum(v.get("decision") == "pass" for v in card["judge_votes"].values())
                card["rejects"] = sum(v.get("decision") == "reject" for v in card["judge_votes"].values())
                card["dissent"] = [v.get("weakest_point") for v in card["judge_votes"].values() if v.get("decision") != "pass" and v.get("weakest_point")]

        shown = select_champions(judged)
        round_record = {"id": f"round-{len(state['rounds']) + 1}-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}", "created_at": utc_now(), "cards": judged, "shown": shown, "actual_cost_usd": 0.0, "estimated_cost_usd": ROUND_ESTIMATE_USD, "judge_failures": judge_failures, "generation_failures": generation_failures, "degraded": bool(judge_failures or generation_failures)}
        state["rounds"].append(round_record)
        state["reserve"].extend([{**card, "non_selection_count": int(card.get("non_selection_count", 0)) + 1} for card in shown])
        state["progress"] = {"state": "complete", "running": False, "message_my": "ပြီးပါပြီ။", "updated_at": utc_now()}
        self._save(state)
        return {**round_record, "reserve_count": len(state["reserve"]), "progress": state["progress"], "judge_failures": judge_failures}

    def _bucket6_capped(self, state: dict[str, Any]) -> bool:
        month = datetime.now(timezone.utc).strftime("%Y-%m")
        return sum(1 for item in state.get("rounds", []) if str(item.get("bucket6_selected_month", "")) == month) >= 2

    def choose(self, candidate_id: str) -> dict[str, Any]:
        state = self.state()
        current = state.get("rounds", [])[-1] if state.get("rounds") else None
        if not current:
            raise ValueError("ရွေးချယ်ရန် champion မရှိသေးပါ။")
        chosen = next((card for card in current.get("shown", []) if card.get("candidate_id") == candidate_id), None)
        if not chosen:
            raise ValueError("ရွေးချယ်ထားသော champion မတွေ့ပါ။")
        chosen["chosen_at"] = utc_now()
        current["chosen"] = chosen
        state["reserve"] = [item for item in state.get("reserve", []) if item.get("candidate_id") != candidate_id]
        state["last_choice"] = {"candidate_id": candidate_id, "chosen_at": chosen["chosen_at"]}
        self._save(state)
        return chosen
