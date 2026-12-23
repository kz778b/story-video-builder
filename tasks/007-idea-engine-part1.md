# Task 007 (Part 1 of 3) — Idea Engine module

## Background (owner decisions, do not re-litigate)

The owner wants a tool that (1) generates video ideas and (2) writes
scripts in a specific tone/pacing, inside the existing app as a
SEPARATE MODULE — its own room, not tangled into the existing
voice/prompt pipeline. The only connection: a finished script flows
into the existing job creation. The existing "paste your own script"
path must NEVER be removed or broken.

Owner rules for the idea engine:
- Ideas mine proven international content topics/formats and localize
  them for a Myanmar audience. There is a huge pool Myanmar YouTubers
  have not done; no avoid-list is needed.
- Every idea starts from a human being's feelings/behaviour. That is
  what makes it automatically fit stickman animation (a character, a
  place, a situation). Do NOT add a post-generation stickman-fit
  filter; bake the rule into the generation instructions.
- NO topic avoidance. Show everything, including sensitive topics.
  The owner decides what to use. Do not add safety/topic filtering
  beyond what the model itself does.
- NO fact-checking system anywhere in this tool. The owner makes
  entertainment; curiosity flow matters, not verified facts.

This is Part 1 of 3. Part 2 (later task): source pack with deep fetch
from open-access APIs. Part 3 (later task): script writer in the
owner's tone/pacing profile. Build Part 1 so Parts 2–3 can attach
cleanly, but do not build them now.

## What to build

### A. New module, isolated

- New package/module, e.g. `app/idea_engine/` (or `app/ideas.py` if
  that fits the codebase better — your call, but keep it separate from
  pipeline/flow_prompts code). It must not import from or modify the
  voice/prompt pipeline, and the pipeline must not depend on it.
- Reuse the existing Gemini adapter/config (same API key, same stub
  mode). Do not add a second key or config system.
- Model choice: use the cheap/high-quota model for idea generation
  (Flash-Lite class) if the existing config distinguishes models;
  otherwise use the configured model. Owner target: ~20 videos/month
  within free/near-free quota.

### B. Idea generation

- Input: optional owner hint (a word, theme, or empty = surprise me),
  and a count (default 10).
- Generation instructions must encode the owner rules above:
  - Start from a human's feelings/behaviour; a character in a place
    in a situation.
  - Mine international proven formats (psychology, history, what-if,
    life-course) and localize examples/settings for Myanmar viewers.
  - Question-form Burmese titles that create curiosity.
  - No topic avoidance.
- Use Gemini with Google Search grounding (`google_search` tool) when
  in live mode, so ideas can draw on current international content
  rather than model memory alone. In stub mode, return deterministic
  sample ideas offline. If grounding is unavailable on the configured
  model, fall back to plain generation and report that in the result
  metadata (do not fail the request).
- Output per idea (structured, e.g. JSON from the model, validated):
  - `title_my` — Burmese question-form title
  - `hook_my` — one Burmese hook sentence (relatable scene or paradox)
  - `angle_my` — 1–2 Burmese sentences: what the video explores
  - `why_it_works_my` — one Burmese sentence: the curiosity driver
  - `setting_my` — place/era/costume hint for stickman visuals
- Persist generated idea batches to disk (e.g. under a new
  `ideas/` folder next to `jobs/`, NOT inside jobs) with timestamp and
  hint, so ideas survive restarts and Part 2 can reference an idea by
  id. Each idea gets a stable id.

### C. UI

- A separate "Ideas" section/page in the web UI, visually distinct
  from the job flow. Burmese labels (Myanmar Unicode), plain language,
  no JSON shown to the owner.
- Controls: optional hint text box, "Idea ထုတ်ပေး" button, loading
  state, error message in Burmese on failure with retry.
- Idea cards: title, hook, angle, why-it-works, setting. A
  "ဒါကို ရွေးမယ်" (choose this) button per card that marks the idea
  as chosen (persisted) — Part 2 will build on the chosen idea. For
  now choosing just records the choice and shows it clearly.
- Past batches remain viewable (simple list, newest first).
- The existing job UI and flow must be unchanged.

### D. API

- Endpoints for: generate batch, list batches/ideas, choose idea.
  Follow existing API conventions in `app/main.py`.
- Live generation follows the existing confirm behaviour for paid
  calls if the UI has one; stub mode fully offline.

## Scope

- New module + UI section + endpoints + tests.
- Do not change: prompt style/assembly, validator, Visual Bible, voice,
  assemble, existing job flow, Task 006 items (serial-number .txt,
  hiding assemble) — those are explicitly postponed by the owner.

## Acceptance criteria

1. In stub mode, generating ideas returns 10 structured ideas with all
   fields, persisted to disk, listed in the UI, fully offline (tests).
2. Choosing an idea persists across restart (test).
3. Existing job flow untouched: full existing test suite still passes,
   own-script job creation still works.
4. Live mode uses Google Search grounding when available, with
   graceful fallback + metadata note when not (code + unit test with a
   fake adapter; do not call the real API in tests).
5. Generation instructions in code visibly encode the owner rules
   (human feelings/behaviour start, localize international formats,
   question-form Burmese titles, no topic avoidance, no fact-check).
6. New tests for the module; full suite passes. Tests must not write
   into the owner's real `jobs/` or `ideas/` folders (temp dirs, as
   fixed in Task 005).
7. Final summary: files changed, test results, how to try it in the
   UI step by step in plain language, and one sample idea batch from
   stub mode.

## When done

Commit and push. Final summary per criterion 7.
