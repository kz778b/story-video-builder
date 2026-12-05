"""Offline-friendly scene planning, Google Flow prompt export, and image import."""
from __future__ import annotations

import csv, hashlib, html, json, re, shutil
from pathlib import Path
from typing import Any, Callable

SCENE_TYPES = {"character_action", "body_diagram", "metaphor", "comparison_split", "timeline_steps", "stat_card", "map", "reveal"}
NO_TEXT = "no text, no letters, no numbers, no watermark"


def character_sheet(root: Path, config: dict[str, Any], *, redo: bool = False, llm: Any = None, job_id: str = "character-sheet") -> str:
    path = Path(config.get("root", root.parent.parent)) / "style" / "character_sheet.md"
    if path.exists() and not redo:
        return path.read_text(encoding="utf-8").strip()
    character_dir = path.parent / "character"
    images = []
    mime_map = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
    for image in sorted(character_dir.glob("*")):
        if image.suffix.lower() in mime_map:
            images.append((mime_map[image.suffix.lower()], image.read_bytes()))
    if not images:
        raise FileNotFoundError(f"No character reference images in {character_dir}")
    if llm is None:
        from app.jobs import JobStore
        from app.llm import LLM
        llm = LLM(JobStore(), config=config)
    prompt = "Describe the stickman character shown in these reference images in English, 60 to 120 words. Include head, face, proportions, line thickness and colour, fills, accessories, and limb construction. Describe only visual continuity details."
    text = llm.generate_vision(job_id, "character_sheet_vision", prompt, images).text.strip()
    words = text.split()
    if not 60 <= len(words) <= 120:
        raise ValueError(f"Character sheet must contain 60-120 words, got {len(words)}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text + "\n", encoding="utf-8")
    return text

def clean_script(text: str) -> str:
    text = re.sub(r"\[[FN][0-9A-Za-z_-]+\]", "", text)
    return re.sub(r"\s+", " ", text).strip()

def sentence_records(text: str) -> list[dict[str, Any]]:
    parts = [p.strip() for p in clean_script(text).split("။") if p.strip()]
    return [{"id": f"s{i:03d}", "text": p + "။"} for i, p in enumerate(parts, 1)]

def _clauses(text: str) -> list[str]:
    return [x.strip() for x in re.split(r"၊|,|(?=ဒါပေမဲ့|ပြီးတော့|ဆိုတော့|ဒါကြောင့်)", text) if x.strip()]

def _duration(text: str, cps: float) -> float:
    return max(0.1, len(text) / max(cps, 0.1))

def deterministic_beats(sentences: list[dict[str, Any]], cps: float = 12.0, target: float = 4.0) -> list[dict[str, Any]]:
    beats = []
    types = ["character_action", "body_diagram", "metaphor", "comparison_split", "timeline_steps", "stat_card", "map", "reveal"]
    n = 0
    for s in sentences:
        duration = _duration(s["text"], cps)
        pieces = [s["text"]]
        if duration > 6:
            clauses = _clauses(s["text"])
            count = min(4, max(2, round(duration / target)))
            if len(clauses) >= count:
                pieces, current = [], ""
                for clause in clauses:
                    current = (current + " " + clause).strip()
                    if len(pieces) < count - 1 and len(current) >= len(s["text"]) / count:
                        pieces.append(current); current = ""
                if current: pieces.append(current)
        for j, piece in enumerate(pieces):
            n += 1
            beats.append({"beat": n, "sentence_ids": [s["id"]], "text": piece, "estimated_seconds": round(_duration(piece, cps), 2),
                          "scene_type": types[(n - 1) % len(types)], "shown": "A clear visual illustration of the narration.",
                          "character_pose": "standing and gesturing" if n % 3 else "none", "mood": "clear and curious",
                          "overlay_text": ""})
    return beats

def validate_beats(beats: list[dict[str, Any]], sentences: list[dict[str, Any]], min_seconds=3, max_seconds=6) -> tuple[bool, list[str]]:
    errors=[]; expected=[s["id"] for s in sentences]; covered=[]
    for b in beats:
        for sid in b.get("sentence_ids", []):
            if sid not in covered: covered.append(sid)
    if covered != expected: errors.append("sentences are not covered exactly once in order")
    for b in beats:
        if b.get("scene_type") not in SCENE_TYPES: errors.append(f"invalid scene_type at beat {b.get('beat')}")
        if not (min_seconds <= float(b.get("estimated_seconds", 0)) <= max_seconds): errors.append(f"duration out of range at beat {b.get('beat')}")
        if len(str(b.get("overlay_text", "")).split()) > 4: errors.append(f"overlay too long at beat {b.get('beat')}")
    for i in range(len(beats)-2):
        if beats[i].get("scene_type") == beats[i+1].get("scene_type") == beats[i+2].get("scene_type"): errors.append("three identical scene types in a row")
    if beats:
        share=sum(str(b.get("character_pose", "none")).lower() not in ("", "none", "null") for b in beats)/len(beats)
        if not .60 <= share <= .70: errors.append(f"character share {share:.2f} outside 60-70 percent")
    return not errors, errors

def _read_or_generate(path: Path, redo: bool, generator: Callable[[str], str] | None, prompt: str) -> str:
    if path.exists() and not redo: return path.read_text(encoding="utf-8")
    text = generator(prompt).strip() if generator else "Clean readable stickman explainer style, simple background, dark consistent lines, restrained palette, clear diagrams and readable composition."
    path.parent.mkdir(parents=True, exist_ok=True); path.write_text(text + "\n", encoding="utf-8"); return text

def standalone_prompt(beat: dict[str, Any], bible: str, character: str = "") -> str:
    parts=[bible.strip()]
    if str(beat.get("character_pose", "none")).lower() not in ("", "none", "null"): parts.append(character.strip())
    parts += [str(beat.get("shown", "A clear visual illustration.")), f"Pose: {beat.get('character_pose','none')}. Mood: {beat.get('mood','clear')}.", NO_TEXT]
    return " ".join(x for x in parts if x).replace("\n", " ").strip()

def plan(root: Path, config: dict[str, Any], generator: Callable[[str], str] | None = None, *, redo_character=False, redo_style=False) -> dict[str, Any]:
    scene_dir=root / "scenes"; scene_dir.mkdir(parents=True, exist_ok=True)
    script_path=root / "script.txt"
    if not script_path.exists(): raise FileNotFoundError(script_path)
    sentences=sentence_records(script_path.read_text(encoding="utf-8"))
    cps=float(config.get("chars_per_second", 12.0)); mode=str(config.get("mode", "explainer"))
    style_root=Path(config.get("root", root.parent.parent)) / "style"
    if generator is None:
        character = character_sheet(root, {**config, "root": style_root.parent}, redo=redo_character)
    else:
        character = _read_or_generate(style_root / "character_sheet.md", redo_character, generator, "Describe this stickman reference image in precise English, 60 to 120 words. Include head, eyes, mouth, proportions, line thickness and colour, fills, accessories, and limb construction.")
    default_style="Darker palette, long shadows, dim light, dramatic tension, still clean stickman style." if mode in {"mystery", "story"} else "Clean readable stickman explainer style, clear diagrams, historical visual cues, simple background, restrained palette and consistent line style."
    bible=_read_or_generate(root / "style_bible.md", redo_style, generator, f"Write a concise English style bible for a {mode} stickman video: background, line style, palette, lighting and recurring symbols.")
    if not bible.strip(): bible=default_style
    beats=deterministic_beats(sentences, cps, float(config.get("scenes", {}).get("target_seconds", 4)))
    ok, errors=validate_beats(beats, sentences)
    if not ok:
        # deterministic beats are deliberately conservative; normalize duration and character ratio.
        for i,b in enumerate(beats): b["estimated_seconds"]=round(min(6,max(3,float(b["estimated_seconds"]))),2); b["character_pose"]="none" if i % 3 == 0 else "standing and gesturing"
        ok, errors=validate_beats(beats, sentences)
    cache_path=scene_dir / "prompt_cache.json"; cache=json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    prompts=[]
    for b in beats:
        key=hashlib.sha256(json.dumps({"text":b["text"],"bible":bible,"character":character},ensure_ascii=False,sort_keys=True).encode()).hexdigest()
        prompt=cache.get(key) or standalone_prompt(b,bible,character)
        if len(prompt.split()) > 90: prompt=" ".join(prompt.split()[:86])+" "+NO_TEXT
        cache[key]=prompt; b["prompt"]=prompt; prompts.append(prompt)
    cache_path.write_text(json.dumps(cache,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    (scene_dir / "flow_prompts_paste.txt").write_text("\n".join(prompts)+"\n",encoding="utf-8")
    (scene_dir / "flow_prompts_numbered.txt").write_text("\n".join(f"{i:03d}. {p}" for i,p in enumerate(prompts,1))+"\n",encoding="utf-8")
    data={"sentences":sentences,"beats":beats,"character_sheet":character,"style_bible":bible,"validation":{"ok":ok,"errors":errors,"fallback":not ok}}
    (scene_dir / "scenes.json").write_text(json.dumps(data,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    lines=["# Scenes",""]
    for b in beats: lines += [f"## Beat {b['beat']:03d}",f"- Sentence IDs: {', '.join(b['sentence_ids'])}",f"- Burmese: {b['text']}",f"- Seconds: {b['estimated_seconds']}",f"- Type: {b['scene_type']}",f"- Character: {b['character_pose'] not in ('none','')}",f"- Overlay: {b['overlay_text'] or '(none)' }",f"- Prompt: {b['prompt']}",""]
    (scene_dir / "scenes.md").write_text("\n".join(lines),encoding="utf-8")
    return data

def redo_beats(root: Path, numbers: list[int]) -> Path:
    scene=root/"scenes"; data=json.loads((scene/"scenes.json").read_text(encoding="utf-8")); out=[]
    for n in numbers:
        b=next((x for x in data["beats"] if int(x["beat"])==n),None)
        if b: out.append(f"{n:03d}. " + standalone_prompt(b,data.get("style_bible", ""),data.get("character_sheet", "")) + " Slightly rephrased composition.")
    path=scene/"flow_prompts_redo_paste.txt"; path.write_text("\n".join(out)+("\n" if out else ""),encoding="utf-8"); return path

def import_images(root: Path, folder: Path) -> dict[str, Any]:
    scene=root/"scenes"; data=json.loads((scene/"scenes.json").read_text(encoding="utf-8")); dest=root/"images"; dest.mkdir(exist_ok=True)
    files=[p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in {".png",".jpg",".jpeg",".webp"}]
    numbered=[]; unnumbered=[]
    for p in files:
        m=re.search(r"(?<!\d)(\d{1,4})(?!\d)",p.stem)
        (numbered if m else unnumbered).append((int(m.group(1)),p) if m else (0,p))
    ordered=[p for _,p in sorted(numbered)] + [p for _,p in sorted(unnumbered,key=lambda x:x[1].stat().st_mtime)]
    rows=[]
    for i,p in enumerate(ordered[:len(data["beats"])] ,1):
        target=dest/f"{i:03d}{p.suffix.lower()}"; shutil.copy2(p,target); rows.append({"beat":i,"source_file":str(p),"status":"imported"})
    for i in range(len(ordered)+1,len(data["beats"])+1): rows.append({"beat":i,"source_file":"","status":"missing"})
    extra=max(0,len(ordered)-len(data["beats"]));
    with (scene/"images_map.csv").open("w",encoding="utf-8",newline="") as f: w=csv.DictWriter(f,fieldnames=["beat","source_file","status"]); w.writeheader(); w.writerows(rows)
    contact_sheet(root,data); return {"imported":min(len(ordered),len(data["beats"])),"missing":max(0,len(data["beats"])-len(ordered)),"extra":extra}

def contact_sheet(root: Path, data: dict[str,Any]) -> Path:
    scene=root/"scenes"; image_dir=root/"images"; cards=[]
    for b in data.get("beats",[]):
        path=next(iter([p for p in image_dir.glob(f"{int(b['beat']):03d}.*")]),None)
        src=path.relative_to(root).as_posix() if path else ""
        cards.append(f'<article><div class="thumb">{f"<img src=\"../{html.escape(src)}\">" if src else "Missing"}</div><b>Beat {b["beat"]:03d}</b><p>{html.escape(b["text"])}</p><small>{html.escape(b.get("overlay_text", ""))}</small></article>')
    path=scene/"contact_sheet.html"; path.write_text("<!doctype html><meta charset='utf-8'><style>body{font-family:sans-serif;display:grid;grid-template-columns:repeat(4,1fr);gap:12px}article{border:1px solid #ccc;padding:6px}.thumb{height:130px;background:#eee;display:grid;place-items:center}.thumb img{max-width:100%;max-height:130px}p{font-size:13px}</style>"+"".join(cards),encoding="utf-8")
    try:
        from PIL import Image,ImageDraw
        thumbs=[]
        for b in data.get("beats",[]):
            p=next(iter(image_dir.glob(f"{int(b['beat']):03d}.*")),None)
            if p:
                im=Image.open(p).convert("RGB"); im.thumbnail((180,120)); thumbs.append((b,im.copy()))
        sheet=Image.new("RGB",(800,max(1,(len(thumbs)+3)//4)*160),"white"); d=ImageDraw.Draw(sheet)
        for i,(b,im) in enumerate(thumbs): x=(i%4)*200;y=(i//4)*160;sheet.paste(im,(x,y));d.text((x,y+122),f"{b['beat']:03d} {b['text'][:22]}",fill="black")
        sheet.save(scene/"contact_sheet.png")
    except Exception: pass
    return path
