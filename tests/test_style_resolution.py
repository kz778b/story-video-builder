"""Regression tests for the B1 KeyError at the image_prompts stage.

Root cause (fixed): ``_STYLE_REASONS`` in ``app/story_bible.py`` only had the
five legacy presets, so resolving a B1/A5 job's style reason raised
``KeyError: 'B1'`` in ``_stub`` (line ~299) and in the selected-style
post-processing of ``build_story_bible_for_job`` (line ~496). All style
resolution now goes through the shared resolvers in ``app.story_bible``
(require_style / style_description / style_card_description /
style_reason_my), which raise a clear Burmese error for unknown styles.
"""
import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import main
from app.jobs import JobStore
from app.llm import LLM
from app.main import app
from app.story_bible import (
    PRESET_VERSION,
    PRESENTATION_STYLES,
    STYLE_PRESETS,
    build_story_bible_for_job,
    require_style,
    style_card_description,
    style_description,
    style_reason_my,
)
from app.stages import image_prompts as image_prompts_stage
from test_story_bible import live_payload

SCRIPT = "beat 1. beat 2."
TEXTS = ["beat 1.", "beat 2."]


def _make_job(tmp_path, store, style_id=None):
    state = store.create({"script": SCRIPT})
    folder = tmp_path / "jobs" / state["id"]
    voice = folder / "voice_job"
    voice.mkdir(parents=True, exist_ok=True)
    (voice / "chunks.json").write_text(json.dumps({
        "job_id": state["id"], "voice": "test",
        "chunks": [{"id": f"s{i:03d}", "sentence_id": f"s{i:03d}", "text": text}
                   for i, text in enumerate(TEXTS, 1)],
    }, ensure_ascii=False), encoding="utf-8")
    (voice / "status.json").write_text(json.dumps({
        "job_id": state["id"], "state": "completed",
        "chunks": [{"id": f"s{i:03d}", "sentence_id": f"s{i:03d}", "text": text,
                    "duration_seconds": 1, "start_seconds": i - 1, "end_seconds": i,
                    "pause_after_seconds": 0}
                   for i, text in enumerate(TEXTS, 1)],
    }, ensure_ascii=False), encoding="utf-8")
    if style_id is not None:
        store.save_flow_style(state["id"], style_id, PRESET_VERSION)
    return store.load(state["id"]), folder


class _BibleAdapter:
    """Fake live adapter returning a valid bible for the selected preset."""

    def __init__(self, style_id):
        self.style_id = style_id
        self.prompts = []

    def generate(self, job_id, stage, prompt, **kwargs):
        self.prompts.append(prompt)
        return SimpleNamespace(text=json.dumps(live_payload(self.style_id), ensure_ascii=False))


@pytest.fixture
def web_store(tmp_path, monkeypatch):
    store = JobStore(tmp_path / "jobs")
    monkeypatch.setattr(main, "store", store)
    return store


def _stub_settings(monkeypatch):
    monkeypatch.setattr(image_prompts_stage, "settings", lambda: {
        "stub_mode": True, "model": "stub", "retry": {"max_attempts": 1, "backoff_seconds": 0}})


@pytest.mark.parametrize("style_id,presentation", [("B1", "theory"), ("A5", "history"), ("A2", None)])
def test_same_image_prompts_entry_path_resolves_every_style(tmp_path, monkeypatch, web_store, style_id, presentation):
    """The exact stage entry that raised KeyError('B1') now resolves B1/A5/A2
    through H2 (stub bible), H3 (stub composer) and the webpage payload."""
    if presentation is not None:
        assert PRESENTATION_STYLES[presentation] == style_id
    _stub_settings(monkeypatch)
    job, folder = _make_job(tmp_path, web_store, style_id)

    result = image_prompts_stage.run({**job, "_job_folder": str(folder)}, {})
    assert result["status"] == "completed"

    bible = json.loads((folder / "voice_job" / "story_bible.json").read_text(encoding="utf-8"))
    assert bible["style"]["id"] == style_id
    assert bible["style"]["selection_reason_my"] == style_reason_my(style_id)

    artifact = json.loads((folder / "voice_job" / "flow_prompts.json").read_text(encoding="utf-8"))
    prompt = artifact["batches"][0]["prompts"][0]["prompt"]
    assert prompt.startswith(STYLE_PRESETS[style_id].rstrip(" ."))  # full wording, not the ID
    assert artifact["style_id"] == style_id

    # Webpage consumer: style options carry the shared card description and
    # the selected marker resolves for this job.
    detail = TestClient(app).get(f"/api/jobs/{job['id']}").json()
    assert detail["flow_selected_style"] == style_id
    option = next(o for o in detail["flow_style_options"] if o["id"] == style_id)
    assert option["description"] == style_card_description(style_id) and option["selected"] is True


@pytest.mark.parametrize("style_id", ["B1", "A5", "A2"])
def test_live_h2_selected_style_path_resolves(tmp_path, style_id):
    """Former second crash site: selected-style post-processing after a live
    H2 response (``_STYLE_REASONS[style_preset]``), with a fake adapter."""
    store = JobStore(tmp_path / "jobs")
    job, folder = _make_job(tmp_path, store, style_id)
    adapter = _BibleAdapter(style_id)

    bible = build_story_bible_for_job(folder, adapter=adapter, config={"model": "test-model"},
                                      mode="live", style_preset=style_id)
    assert bible["style"]["id"] == style_id
    assert bible["style"]["selection_reason_my"] == style_reason_my(style_id)
    # H2 request carried the full preset wording and the authoritative line.
    assert STYLE_PRESETS[style_id] in adapter.prompts[0]
    assert f"MUST use exactly {style_id}" in adapter.prompts[0]


def test_unknown_style_is_clear_burmese_error_not_keyerror(tmp_path, monkeypatch, web_store):
    _stub_settings(monkeypatch)
    job, folder = _make_job(tmp_path, web_store, "ZZ")
    with pytest.raises(ValueError) as raised:
        image_prompts_stage.run({**job, "_job_folder": str(folder)}, {})
    assert not isinstance(raised.value, KeyError)
    message = str(raised.value)
    assert "ZZ" in message and "B1" in message and "A5" in message  # lists valid choices
    # No silent style substitution and no partial bible artifact.
    assert not (folder / "voice_job" / "story_bible.json").exists()
    with pytest.raises(ValueError):
        require_style(None)
    assert style_description("B1") == STYLE_PRESETS["B1"]


class _AlwaysDownProvider:
    def generate(self, prompt, **kwargs):
        raise RuntimeError("connection unreachable")


def test_provider_unreachable_surfaces_attempts_message_without_corruption(tmp_path, web_store):
    """Gemini unreachable after the configured attempts surfaces the same
    attempts message and leaves existing artifacts byte-identical."""
    job, folder = _make_job(tmp_path, web_store, "B1")
    bible_path = folder / "voice_job" / "story_bible.json"
    bible_path.write_text('{"sentinel": true}\n', encoding="utf-8")

    llm = LLM(web_store, config={"provider": "gemini", "model": "test-model",
                                 "retry": {"max_attempts": 3, "backoff_seconds": 0}},
              provider=_AlwaysDownProvider())
    with pytest.raises(RuntimeError, match="failed after 3 attempts"):
        build_story_bible_for_job(folder, adapter=llm, config={"model": "test-model"},
                                  mode="live", style_preset="B1")
    assert bible_path.read_text(encoding="utf-8") == '{"sentinel": true}\n'
