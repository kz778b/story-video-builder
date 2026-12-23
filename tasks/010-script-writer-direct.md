# Task 010 — Script writer (direct from chosen idea, no source pack required)

## Owner decision (2026-12-16, do not re-litigate)

Source-pack live testing hit repeated failures (Flash-Lite thinking
config, Semantic Scholar 429, empty extraction, 404 after extraction).
Owner chose **Option A**: skip the source pack as a required step.
Flow is now:

**Choose idea → write script directly → edit → send to job → voice → prompts**

- The existing source-pack code may stay, but it must NOT block or be
  required for script writing. Do not delete it in this task.
- No NotebookLM / external manual research integration in this task.
- The existing "paste your own script" path must NEVER be removed.
- NO topic avoidance/filtering. Owner decides.
- NO fact-checking system, no citations/source lists in script output.
  Entertainment/curiosity flow matters.
- Owner does not code. UI plain Burmese (Myanmar Unicode), no JSON.
- Quota: script writing uses quality route (`job_type="quality"`),
  never hardcode model id. At most 2 quality calls per generation
  (draft + one continuation/repair only if truncated/malformed).
  Optional grounding/research helper, if used, must be bulk route,
  at most 1 call, plain text (never grounding + JSON together), and
  fail-soft: if it fails, write from the idea anyway, never 502.

## Tone/pacing spec (from 3 owner-supplied reference scripts)

Reference length ~11,000–14,000 chars, ~110–185 sentences. Write
original scripts in that spirit; do not copy reference sentences.

- Second person: viewer is protagonist, addressed as ခင်ဗျား;
  narrator occasionally ကျွန်တော်, friend telling a story, never lecturer.
- Open inside a scene or strange question; never definition/greeting/
  "today we will learn". First 2–3 sentences: "this is about me" +
  a question answered late.
- Curiosity loops: answer small question, open bigger one; frequent
  ဒါပေမဲ့ pivots where obvious explanation is wrong/incomplete.
- Concrete everyday Myanmar scenes (tea shop, bus, family, phone at
  midnight), specific numbers/named experiments from model knowledge
  or grounding notes. Every abstract claim gets a drawable stickman scene.
- One idea per sentence mostly, ending ။; rhetorical questions
  လား။/မလား။; vary rhythm, short punch after longer sentences.
  No headings/bullets/markdown/stage directions/[pause]. Paragraphs only.
- Structure: hook scene → why this happens to you → escalating layers
  (personal → science/history → unexpected twist) → quiet reflective
  ending returning to opening scene. No summary lecture, no CTA.

## Build

### A. Generation
- Input: chosen idea (title, hook, angle, setting) + length choice
  တို ~6,000 / ပုံမှန် ~11,000 (default) / ရှည် ~14,000 chars (±20% band).
- Optional one bulk grounded plain-text research-notes call first;
  fail-soft to no notes. Then one quality call writes full script.
  At most one quality continuation/repair if truncated/malformed.
- Validate: non-empty, mostly Myanmar, no markdown; warn not fail on
  length. Show char + sentence counts.
- Stub mode: deterministic offline Burmese sample, zero network.

### B. Persistence/editing/versions
- Persist under ideas area by idea id: text, length, created time,
  route used, notes-used flag. Editable textarea, save persists,
  regenerate creates new version, old versions viewable/restorable.
- Download .txt UTF-8 narration only.

### C. Send to job
- "Job အသစ်အဖြစ် ပို့မယ်" creates job via SAME internal path as
  paste-your-own-script, inserts current edited script, links to job.
  Reuse logic, do not duplicate.

### D. UI (Ideas room)
- On chosen idea (source pack NOT required): length choice,
  "Script ရေးပေး", loading note in Burmese (slow call), plain error+retry,
  editable textarea, counts, Save, Download, Regenerate with confirm
  (quality quota), versions, send-to-job.
- Existing job UI unchanged. Source-pack UI may remain but must not
  gate script writing.

### E. API
- POST /api/ideas/{idea_id}/script (generate, body length)
- GET /api/ideas/{idea_id}/script
- PUT /api/ideas/{idea_id}/script (save edit)
- POST /api/ideas/{idea_id}/script/send-to-job
- Idea lookup must work for any chosen idea from any batch (regression:
  recent live 404 after successful extraction — ensure script endpoints
  resolve idea ids across batches; add test).

## Scope
Idea-engine additions + Ideas UI + endpoints + tests only. Do not change
prompts/validator/Visual Bible/voice/assemble/Task 006/routing design.
No new keys, no paid services, no fact-checking, no topic filtering.

## Acceptance
1. Stub: script for chosen idea with NO source pack returns plain
   Burmese narration, persisted, editable, offline.
2. Quality route for draft, ≤2 quality calls incl repair (fake adapter
   count test); bulk ≤1 helper call, fail-soft.
3. Edits persist; regenerate keeps old version restorable.
4. Send-to-job via existing path; paste-own-script still works.
5. Full offline suite passes; tests only temp dirs.
6. Plain summary: files, tests, owner steps (VPN on → choose idea →
   Script ရေးပေး → edit → send to job), first ~10 stub sentences.

Commit and push when done.
