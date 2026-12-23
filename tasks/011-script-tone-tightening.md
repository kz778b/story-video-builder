# Task 011 (DRAFT — do not run until owner approves) — Script writer tone tightening

## Why (first live script, 2026-12-16 evening)

Task 010 works: chosen idea → direct Burmese script, saved/versioned.
First live script (rural-vs-city / "တောသား" shame topic) reviewed
honestly with owner. Strengths to KEEP: scene hook (shopping-centre
entrance, slipper sound, one glance), ခင်ဗျား second person, Myanmar
context (ပုဆိုး, လက်ဖက်ရည်, ကားဂိတ်), ending returns to opening scene.

Weaknesses to fix in the GENERATION PROMPT (general rules, never tuned
to this one topic/script — owner rule):

1. Too literary (စာရေးဟန်), not spoken (စကားပြောဟန်). Bookish phrasing
   throughout; almost no spoken particles (နော် / ပေါ့ / ဗျ / သိလား /
   လေ). Reference tone is a friend talking, light even on heavy topics.
2. Sentences too long: roughly 20–30 words each. Reference scripts
   average ~7–10 words/sentence, ~110–185 sentences per script. Long
   sentences hurt voice breathing and make one image beat carry too
   much narration.
3. No science layer: no named psychology concept or experiment
   (e.g. for that topic: spotlight effect, social comparison). This is
   a psychology/history channel — every script needs at least one named
   concept/experiment/historical mechanism explained through a scene,
   not as a definition. (Owner rules unchanged: no fact-checking
   system, no citations; model knowledge is fine, hearsay acceptable.)
4. Repetition/stretch in the middle: same scene/props (lift, slipper
   sound, glances) recycled several times instead of escalating layers.
5. Ending lectures ("why should you be ashamed…") instead of a quiet
   reflective line or a question left with the viewer. No moral summary.
6. One foreign-script glitch slipped in (Korean characters inside a
   Burmese word). Output must be Myanmar script + occasional English
   terms/numbers only.

## Owner decisions that still stand (do not re-litigate)

- Direct idea → script; source pack stays optional/unused, never gates.
- NO topic avoidance, NO fact-checking system, no citations in output.
- Own-script paste path never removed. UI plain Burmese, no JSON.
- Quota: quality route only for script (`job_type="quality"`, never
  hardcode model id); at most 2 quality calls per generation, and the
  second ONLY for truncation/malformation repair — do NOT add a
  rewrite/polish pass. Tone must come from the one draft prompt.
- Do not call the live model to test this task. Offline/stub/fake
  adapter tests only.

## Changes (prompt + light validation only)

### A. Rewrite the script-generation prompt rules
Keep Task 010 structure (hook scene → why → escalating layers →
twist → reflective ending, ခင်ဗျား, curiosity loops, ဒါပေမဲ့ pivots,
Myanmar scenes, paragraphs only, no markdown/headings/stage
directions), and make these explicit, with short Burmese examples of
the STYLE (original examples, never copy reference scripts):

- Spoken register: write as if telling a friend aloud. Use spoken
  particles naturally (နော်, ပေါ့, ဗျ, သိလား, လေ) several times per
  script; ban essay/bookish connectors and stacked descriptive
  clauses. If a sentence would not be said aloud in a tea shop,
  rewrite it shorter.
- Sentence length: most sentences 5–12 words, hard aim: no sentence
  over ~18 words; one idea per sentence; short punch sentence after
  any longer one. Target sentence counts scale with length choice
  (တို ~70–90, ပုံမှန် ~120–160, ရှည် ~150–190 sentences) while keeping
  the existing character targets.
- Rhetorical questions: 9–17 per full script (scale for တို), spread
  through the script, not clustered.
- Science/history layer REQUIRED: name at least one real concept,
  experiment, or historical mechanism relevant to the idea and explain
  it through the protagonist's scene (what it predicts the viewer
  feels/does), in spoken words. No definition-first, no citation list.
- No scene recycling: each paragraph must add a new layer, place, or
  fact; the opening scene may return ONCE at the end, changed. Same
  prop/sound/image at most twice in the whole script.
- Ending: final 2–4 sentences return to opening scene OR leave one
  quiet question with the viewer. No lecture, no moral, no summary of
  lessons, no CTA.
- Script purity: Myanmar Unicode only, plus occasional English terms
  (concept names) and digits. Never any other writing system.

### B. Validation/warnings (no extra model calls)
- Keep existing validation (non-empty, Burmese, no markdown).
- Add a foreign-script check: characters from other writing systems
  (e.g. Hangul, Han, Cyrillic, Thai) → treat as malformed; if it is a
  tiny glitch (a few characters), strip/repair deterministically
  rather than burning the repair call; only use the one repair call
  when the text is substantially malformed/truncated.
- Compute and store/show simple stats already shown (chars, sentences)
  plus average words per sentence, so owner can see pacing at a
  glance. Plain Burmese label, e.g. "တစ်ဝါကျ ပျမ်းမျှ စာလုံး".
  Warn (do not fail) when average sentence length is far above target.

### C. Tests (offline only)
- Prompt-content test: generation prompt contains the spoken-register,
  sentence-length, science-layer, no-recycling, ending, and
  script-purity rules (assert key phrases, not whole prompt).
- Foreign-script fixture: Burmese text with a few Hangul characters is
  cleaned/flagged per B without any model call; clean Burmese +
  English concept name passes untouched.
- Stats test: sentence/word-average computed correctly on a fixture.
- Existing call-count tests still pass: ≤2 quality calls, no new
  polish/rewrite call, stub mode zero network.
- Full offline suite passes; tests only in temp dirs.

## Scope
Script-writer prompt/validation/stats + tests only. Do not change
idea engine, source pack, routing design, voice, Visual Bible, Flow
prompts, validator, assemble, or Task 006. No new keys/services.

## Acceptance
1. Prompt encodes all rules in A; summary quotes the new rule lines.
2. Foreign-script glitch handled offline; stats shown in UI.
3. Call budget unchanged (≤2 quality, repair only if malformed).
4. Full offline suite passes; no live model call made.
5. Plain summary: files changed, test count, and owner live-test steps
   (VPN on → choose a NEW idea → ပုံမှန် → Script ရေးပေး once → check
   spoken particles, short sentences, named concept, ending).

Commit and push when done.
