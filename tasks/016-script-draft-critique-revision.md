# Task 016 — Script Draft, Critique, Revision (stage 5)

## Goal
From a completed research pack + outline (Task 015), produce a
~10-minute Burmese narration script the owner can send straight into
the existing voice/image pipeline. One button, visible progress,
every version kept, plain Burmese UI.

## Scope — stage 5 only
Do NOT build: voice, image prompts, assemble, Task 006 changes.
Do NOT change: champion generation/judges, seed bank, research stage,
own-script path. The existing direct script-writer path must keep
working unchanged.
Do NOT change the approved Task 011 writing style. Reuse the existing
script-writer style prompt/instructions exactly as they are; this task
adds a new input (pack + outline) and a critique/revision loop around
that same style, nothing else.

## Input
- Latest complete research version for the chosen idea (pack +
  outline + uncertainties + forbidden list). If none exists, UI says
  so plainly in Burmese and offers no run button.
- The champion card (title, hook, changed view, bucket).

## Pipeline — exactly these calls, no more
1. Draft: ONE call, role `draft`
   (google/gemini-3.8-flash, existing routing: AI Studio first,
   OpenRouter fallback; existing cost log).
   Input: outline + pack evidence + uncertainties + forbidden list.
   Rules for the draft prompt:
   - Follow the outline's sections, turns and target lengths;
     total ~11,000 Burmese characters (accept 9,500–12,500).
   - Use ONLY facts in the pack evidence. Claims listed under
     uncertainties must NOT be stated as fact; where a number
     conflicts, use the sourced range or say it is uncertain.
   - Respect the forbidden list: own story/angle/example order,
     never the source's structure.
   - Hook must put the viewer inside a concrete scene in the first
     30 seconds; big question within the first minute; mid-turn and
     ending takeaway as outlined; no moral lecture, no CTA.
   - Plain spoken Burmese narration, second person where natural.
2. Critique: ONE call, role `critique`
   (deepseek/deepseek-v4.1-flash-1214 via OpenRouter).
   Input: draft + pack + outline. Output structured critique:
   - Weak hook / slow opening (with the exact lines)
   - Sections that repeat, drag, or do not escalate
   - Facts not supported by pack evidence (quote the line)
   - Uncertainty claims stated as fact
   - Forbidden structure/angle copied
   - Length problems per section vs target
   - Concrete fix instruction per issue (what to change, not a
     rewrite). If an area is fine, say so briefly.
   Critique is advice for revision, NOT a pass/fail gate. Never
   discard the draft.
3. Revision: ONE call, role `revision` (google/gemini-3.8-flash,
   same routing as draft). Input: draft + critique + pack.
   Targeted revision only: fix the critiqued issues, keep everything
   else (style, structure, good lines) unchanged. Same length band.
4. Optional second round: owner may press "နောက်တစ်ကြိမ်
   စစ်ဆေးပြင်ဆင်မယ်" to run critique+revision once more on the
   latest version. Maximum 2 critique/revision rounds total.
   Never automatic.

Total model calls per run: 3 (draft, critique, revision).
Estimated cost: show estimate BEFORE running (from configured
prices), actual cost after, from the Task 012 cost log.
No automatic retry of a possibly-billed call without recording it;
zero-cost empty-response retry once is allowed (Task 015 lesson).
No automatic re-run on failure — owner presses again manually.

## Model-call robustness (lessons from Task 015 live failures)
- DeepSeek critique: max_tokens 24000, reasoning capped at 8000
  (reasoning: {"max_tokens": 8000}); reasoning stays ON.
- Gemini draft/revision: generous output budget for ~11,000 Burmese
  chars; thinking budget per existing script settings.
- Every call: timeout, finish_reason/usage/reasoning-token
  diagnostics persisted, plain Burmese failure message with detail,
  resume from the failed step reusing completed steps (a critique
  failure must not re-spend the draft).

## Persistence
- Save under the chosen idea id (e.g. ideas/scripts/<idea_id>.json),
  versioned and append-only: draft v1, critique, revision v2,
  optional round-2 critique/revision v3. Never overwrite/delete.
  Owner can view and copy any version; character count shown.
- Partial failure keeps completed steps; UI shows exactly which
  step failed, in plain Burmese, with resume button.

## UI (plain Burmese, effortless)
- Page/section reachable from /research and /champions: chosen idea
  title, research version used, "Script ရေးမယ်" button with cost
  estimate, live progress (draft ရေး / စစ်ဆေး / ပြင်ဆင်), then
  draft, critique summary, revised script readable in page, actual
  cost, version list with copy button per version.
- Final revised script must be sendable into the existing pipeline
  with one click (creates the same job/input the own-script path
  uses) — no manual copy-paste of files, no re-insertion.
- Progress real and persisted, stale-state recovery, stale errors
  clear on new run, polling stops when idle.

## Tests
- Offline/stub tests only, zero network: fake model responses for
  draft/critique/revision incl. non-stub wiring test with fake
  provider; critique parsing tolerant (list/fence/alternate fields);
  length-band check; resume-after-failure reuses completed steps;
  max 2 rounds enforced; version append-only; cost estimate/actual
  recorded; missing research version shows plain Burmese message.
- Full existing suite must pass.

## Delivery
Plan first, then implement. Commit and push to master. Report:
files changed, test count, model ids/routes used, owner live-test
steps. Never print or commit any API key or owner data
(ideas/, champions/, seed-bank, cost logs, .env).
