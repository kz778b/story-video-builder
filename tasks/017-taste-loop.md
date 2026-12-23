# Task 017 — Taste loop: research anchors, taste judge, auto-revise

Goal: after this task, a script run must come out at or near the
owner's taste automatically. The owner stated their taste; the
system revises until it reaches it (bounded), instead of the owner
rating 5/10 and asking for manual fixes.

## Taste profile (embed verbatim in prompts where noted)
1. Concrete anchors everywhere: named person, year, place, number.
   Vague "scientists found" is a defect.
2. Abstract ideas shown as concrete object/scene; technical term
   kept, immediately followed by plain image/example.
3. Cause-effect chain, escalating layers; each section answers the
   previous question and raises a deeper one. No repetition/filler.
4. Speaking style is TBH Labs: natural spoken Burmese, light humour
   and occasional slang sparse, lively, short/medium sentences,
   never bookish essay voice.
5. Viewer inside it: second-person scenes, direct address,
   Myanmar-life texture where natural.
6. Root-cause reveal + reframe ending; viewer sees topic/life
   differently.
7. Honest limits; uncertainty plain, energy kept.

## Changes

### A. Idea judges (champions)
Add to judge prompts: anchor potential — can this topic supply
named people/years/places/numbers and concrete scenes for a full
script? A topic with no anchor potential is weak even if curious.
Keep existing slim criteria and thresholds unchanged.

### B. Research pack
- Search questions must include anchor-seeking questions
  (who/when/where/how many) for the main mechanism and evidence.
- Pack prompt: for each evidence item keep named_people, year,
  institution_or_place, what_they_found (existing), plus concrete
  detail/scene/object from the source when present; "not in source"
  otherwise, never invent.
- Outline prompt: sections form a question→answer→deeper-question
  chain, each section lists its anchors and concrete scene.
  Keep outline as its own stage.

### C. Draft
Keep Task 011 style + TBH Labs spoken style (existing prompt fix).
Draft must use pack anchors and concrete scenes where provided.

### D. Replace critique with taste judge + auto-revise loop
- Remove the separate critique stage and the manual second-round
  button. One judge does scoring + defect list.
- Taste judge (DeepSeek role, existing critique model settings:
  reasoning cap 8000, max_tokens 24000) receives: taste profile
  above, pack anchors list, draft text. Outputs structured:
  score 0-10, defects [{quote, rule, fix}], strengths [..].
  Scoring guide: 9-10 anchors dense/chain/light/reframe;
  7-8 publishable minor patches; 5-6 correct but bookish/vague;
  3-4 drags/repeats/lecture; 0-2 wrong angle/invented.
  Rules: deduct missing named reference ONLY if pack provides it;
  do not deduct absent humour alone; deduct bookish/heavy/dragging
  sentences, unexplained terms, repetition, uncertainty-as-fact,
  forbidden source structure (keep existing fact checks inside
  judge defects).
- Loop: judge draft. If score >= 7, done. If < 7, Gemini targeted
  revision using defects (preserve strengths), judge again.
  Max 2 revision rounds. Stop early at >=7. Keep every version
  with its score; recommend highest-scoring version; any version
  sendable to job in one click (existing behaviour).
- Cost guard: show estimate before run including worst case
  (draft + up to 3 judge + 2 revision calls); hard stop at max
  rounds, never auto-regenerate draft from scratch.
- Unparseable judge output: keep raw, treat as no score, do one
  revision from raw text if available, never discard versions.
- UI: show score per version, defect list, loop progress live,
  fresh errors only.

### E. Tests
Offline stub tests: judge parse/score, loop stops at >=7, loop
caps at 2 revisions, highest version recommended, anchor question
in research prompt, judge anchor-potential line, no critique
stage/manual button remains, versions never discarded.
Run existing offline tests, commit, push, report. No live calls.

### Addendum
Taste judge inputs must also include pack uncertainties, forbidden
source structure, and target length; judge must flag weak hook and
length outside 9,500–12,500 chars. Revision may use only pack
facts/anchors, never invent a named reference to raise score,
uncertainties never as fact. On mid-loop judge/revision failure
keep all scored versions, show fresh error, highest remains
sendable, resume without regenerating draft or re-judging a scored
version. If still <7 after 2 revisions, UI says plainly target not
reached, recommends highest, stops. Preserve research version id
recording. Offline tests for these.
