from pathlib import Path
from types import SimpleNamespace

import scene_planner


SHEET = "A consistent stickman character has a round head, expressive eyes, a small mouth, thin dark outlines, a compact body, simple articulated arms and legs, restrained flat colours, and minimal shading. Its proportions remain stable across scenes, with clear readable gestures and no decorative clutter. The face remains recognizable, the limbs use clean curves, and accessories stay simple, functional, and visually consistent in every illustration."


def test_character_sheet_calls_vision_once_and_caches(tmp_path):
    character_dir = tmp_path / "style" / "character"
    character_dir.mkdir(parents=True)
    (character_dir / "one.jpg").write_bytes(b"jpg")
    calls = []

    class FakeLLM:
        def generate_vision(self, *args):
            calls.append(args)
            return SimpleNamespace(text=SHEET)

    config = {"root": tmp_path}
    assert scene_planner.character_sheet(tmp_path / "engine", config, llm=FakeLLM()) == SHEET
    assert scene_planner.character_sheet(tmp_path / "engine", config, llm=FakeLLM()) == SHEET
    assert len(calls) == 1
    assert len(calls[0][3]) == 1


def test_character_sheet_redo_replaces_cache(tmp_path):
    character_dir = tmp_path / "style" / "character"
    character_dir.mkdir(parents=True)
    (character_dir / "one.png").write_bytes(b"png")
    (tmp_path / "style" / "character_sheet.md").write_text("old", encoding="utf-8")

    class FakeLLM:
        def generate_vision(self, *args):
            return SimpleNamespace(text=SHEET)

    result = scene_planner.character_sheet(tmp_path / "engine", {"root": tmp_path}, redo=True, llm=FakeLLM())
    assert result == SHEET


def test_sentence_ids_beats_and_four_second_split():
    sentences = scene_planner.sentence_records("ပထမဝါကျ။ ဒုတိယဝါကျ။")
    beats = scene_planner.deterministic_beats(sentences)
    assert [s["id"] for s in sentences] == ["s001", "s002"]
    assert all(b["sentence_ids"] for b in beats)
    long = scene_planner.deterministic_beats(scene_planner.sentence_records("၊".join(["ရှည်သောအပိုင်း"] * 10) + "။"), cps=2, target=4)
    assert len(long) > 1


def test_prompt_validation_and_character_share():
    sentences = scene_planner.sentence_records("ဤဇာတ်လမ်း၏ ပထမအပိုင်းကို သေချာရှင်းပြထားသည်။ ဒုတိယအပိုင်းတွင် အရေးကြီးသော အချက်အလက်များကို ဆက်လက်ဖော်ပြထားသည်။ တတိယအပိုင်းသည် အကြောင်းရင်းနှင့် အကျိုးဆက်ကို ရှင်းလင်းစွာ ပြသသည်။ စတုတ္ထအပိုင်းတွင် ဇာတ်ကောင်၏ လှုပ်ရှားမှုကို ဖော်ပြသည်။ ပဉ္စမအပိုင်းသည် နောက်ဆုံးမေးခွန်းကို ချန်ထားသည်။ ဆဋ္ဌမအပိုင်းတွင် နိဂုံးချုပ်အမြင်ကို ဖော်ပြထားသည်။")
    beats = scene_planner.deterministic_beats(sentences)
    ok, errors = scene_planner.validate_beats(beats, sentences)
    assert ok, errors
    assert .60 <= sum(b["character_pose"] != "none" for b in beats) / len(beats) <= .70
    prompt = scene_planner.standalone_prompt(beats[0], "style bible", "character sheet")
    assert "aspect ratio" not in prompt.lower()
    assert prompt.endswith(scene_planner.NO_TEXT)


def test_import_number_timestamp_and_contact_sheet(tmp_path):
    root = tmp_path / "engine"
    (root / "scenes").mkdir(parents=True)
    data = {"beats": [{"beat": 1, "text": "တစ်", "overlay_text": ""}, {"beat": 2, "text": "နှစ်", "overlay_text": ""}]}
    (root / "scenes" / "scenes.json").write_text(__import__("json").dumps(data, ensure_ascii=False), encoding="utf-8")
    source = tmp_path / "images"; source.mkdir()
    (source / "10.png").write_bytes(b"a")
    (source / "2.png").write_bytes(b"b")
    result = scene_planner.import_images(root, source)
    assert result["imported"] == 2
    assert (root / "images" / "001.png").exists()
    assert (root / "scenes" / "contact_sheet.html").exists()
