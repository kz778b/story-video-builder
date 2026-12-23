# Task 013 — Seed bank: source-channel video lists + seed extraction

Stage 2 of the paid design. Task 012 (OpenRouter route + cost counter) is
merged. This task builds ONLY the seed bank. No judges, no candidate
generation, no research pack, no script changes yet.

## Purpose

A seed is a raw ingredient, not a finished idea: a question, what viewers
assume, the real mechanism, and why it matters — extracted from a source
channel's video and cached, so the video is never re-watched.

## 1. Source channel config (owner-editable, not hardcoded in logic)

Buckets and channels (names as approved by owner). Each entry: bucket,
channel name, YouTube handle, usage note. Where a handle is not listed
here, resolve it once via the YouTube API and record it in the config;
if a channel cannot be resolved confidently, report it in the summary —
do not silently substitute a different channel.

- Bucket 1 (body, mind, death): Kurzgesagt, Ancestral Quirks, MinuteEarth,
  BrainCraft, Chubbyemu, PBS Eons, SciShow.
- Bucket 2 (people controlling/manipulating each other): Sprouts,
  ColdFusion, LEMMiNO, Charisma on Command (small-use: facts only, never
  its angle), How Money Works (Bucket 2 facts only, not money/work
  topics), Internet Historian, Barely Sociable, Wendover Productions
  (Bucket 2 facts only).
- Bucket 3 (past determining present): History Matters, Knowledgia,
  Feature History, Asianometry, OverSimplified, Untold Asia,
  Fall of Civilizations, Simple History, Invicta.
- Bucket 5 (other lives, life-course): Asian Boss, Voices of the Past,
  Townsends, Cults to Consciousness, Matt and Julia, Peter Santenello,
  CNA Insider, Liberty in North Korea, DW Documentary, Absolute History,
  Modern History TV, Linfamy; small-use fact-only: Weird History,
  The Armchair Historian, toldinstone, Tasting History; SandRhoman
  History (Soldiers' Lives subset only).
- Bucket 6 (unknown world, capped wildcard): Astrum, Isaac Arthur,
  Astrum Earth, ScienceClic, Vsauce, CGP Grey, TED-Ed, PBS Space Time;
  small-use: Natural World Facts, SmarterEveryDay, Rational Animations.
  Kurzgesagt is cross-tagged from Bucket 1.

Source channels supply facts only. The tool must build its own story and
angle later; never store or reuse a source's structure, examples order,
or conclusion.

## 2. Video list pull (YouTube Data API)

- Key from env `YOUTUBE_API_KEY`, never logged or displayed. Missing key
  gives a plain Burmese error telling the owner what to set.
- For each configured channel, pull its uploads playlist: title, video
  id, duration, view count, published date. Cache the list on disk so
  re-running does not re-spend quota.
- NO keyword search for discovery. Keyword search is reserved for a
  later Myanmar-duplicate check and is out of scope here.

## 3. Selection for initial fill (cap 60 videos)

- Bucket 1/2/3/5: 13 videos each. Bucket 6: 8. Total 60. Hard cap —
  the tool must refuse to extract beyond the cap in one fill run.
- Prefer high view count mixed with recency; at most 2 videos per
  channel in the initial fill; skip videos longer than 20 minutes.
- Show the selected 60 (bucket, channel, title, views, duration) in the
  UI BEFORE any extraction call, with an explicit owner confirm button.
  No extraction happens without that confirm. Estimated extraction cost
  (~2 cents per 10-minute video on Flash-Lite, ~$1.20 total) is shown
  next to the confirm button, labelled as an estimate.

## 4. Seed extraction

- Model: the `extraction` role from Task 012
  (`google/gemini-3.5-flash-lite`), Gemini AI-Studio-first route with
  OpenRouter fallback, low media resolution locked.
- Input: the public YouTube URL. One call per video.
- Output seed fields (structured): bucket, source channel, source video
  id + title, question, viewer's assumed answer, real mechanism,
  impact (what changes for the viewer if they know this), key facts
  (3–6, facts only), status (`unused` initially).
- If extraction fails or returns unusable output for a video, record the
  failure plainly and continue with the rest; do not retry a possibly
  billed call automatically. Every call goes through the Task 012 cost
  log with role `extraction`.
- Seeds persist on disk (JSON is fine) and survive restart. A video
  already extracted is never extracted again.

## 5. UI (plain Burmese)

- Seed bank page or section: counts per bucket (extracted / failed /
  unused), the pre-extraction selection list with confirm, and a
  readable seed list (question + mechanism + impact + source title).
- Existing pages and flows unchanged.

## Out of scope

Judges, candidate generation, champion/reserve/waiting flow, research
pack, outline, script writer behaviour, voice, Visual Bible, Flow
prompts, validator, assemble, Task 006.

## Tests (offline/stub only — no live API or model call)

- Stubbed YouTube responses: list pull + cache, selection respects
  per-bucket caps, per-channel cap, duration skip, 60 hard cap.
- Stubbed extraction: seed saved with all fields, failure recorded and
  run continues, already-extracted video skipped, cost log entry
  written, no extraction without owner confirm.
- Missing `YOUTUBE_API_KEY` gives the Burmese error.
- Full existing suite passes; stub must prove zero network in tests.

## Acceptance

- Channel config editable in one place; unresolved channels reported,
  not substituted.
- Selection list shown before spending; hard cap 60 enforced.
- Seeds cached with status; failures visible; cost logged per call.
- Plain summary: files changed, test count, unresolved channels if any,
  and owner live-test steps (set `YOUTUBE_API_KEY`, open seed page,
  review the 60, confirm extraction, check actual cost vs estimate).
- Commit and push.
