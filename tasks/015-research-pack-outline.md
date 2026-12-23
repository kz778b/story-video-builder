# Task 015 — Research Pack + Outline (stage 4)

## Goal
For a chosen champion idea, build a research pack from real web sources
plus the seed facts, then an outline the script writer (Task 016) will
draft from. The owner must be able to run this with one button, watch
visible progress, and read the pack and outline in plain Burmese UI.

## Scope — stage 4 only
Do NOT build: draft, critique, revision, voice, image prompts.
Do NOT change: script writer style/prompts, champion generation or
judges, seed bank, own-script path, Task 006, assemble.
The existing direct script-writer path must keep working unchanged.

## Input
- The chosen champion card (title, hook, assumed answer, mechanism,
  layers, example, changed view, bucket, source seed ids) as stored
  when the owner chose it. If no champion has been chosen yet, the UI
  says so plainly in Burmese and offers no run button.
- The seed records named by the card's source seed ids (facts only).
- EXA_API_KEY from the repo `.env`. Never log, display, or commit it.
  Missing key = plain Burmese error telling the owner to add
  EXA_API_KEY to `.env`; no crash, no stack trace in UI.

## Pipeline — exactly these calls, no more
1. Research questions: ONE call, role `research`
   (deepseek/deepseek-v4.1-flash-1214 via OpenRouter, existing Task 012
   routing + cost log). Input: champion card + seed facts. Output:
   3–5 concrete search questions in English that would verify/extend
   the mechanism, the example, and the numbers on the card. Questions
   must target primary or reputable sources (papers, institutions,
   established reporting), not listicles.
2. Web search: Exa API direct (https://api.exa.ai/search), NOT
   OpenRouter web search. One Exa search per question (3–5 searches).
   Request full page text (contents), not highlights only. Keep the
   best 3–5 pages total across all questions, deduplicated by URL.
   Cap stored text per page (e.g. 20,000 chars) so one huge page
   cannot blow up the next call. Record for each kept page: title,
   URL, which question found it.
   - If Exa fails (auth, quota, network): record the failure plainly,
     continue with seed facts only, and mark the pack clearly in the
     UI as "web search failed — seed facts only". Never silently
     pretend web research happened.
3. Research pack: ONE call, role `research`. Input: champion card,
   seed facts, kept page texts with URLs. Output structured pack:
   - Main question the video answers
   - Viewer's assumed answer
   - Real mechanism (named concept where one exists)
   - 3–5 evidence items, each: the fact, why it matters for the
     story, and its source (page URL or "seed")
   - Layer map: 4–5 layers, each layer's question and the evidence
     item(s) that answer it
   - Myanmar connection (one concrete link to viewer life, or
     explicitly "none found" — never invent one)
   - Uncertainties: claims on the card the sources did NOT support,
     numbers that conflict, animal/ex-vivo vs human limits, etc.
     Unsupported card claims must be listed here, not repeated as
     fact in evidence.
   - Forbidden: source angle/structure/examples order that must not
     be copied (facts only, rebuild own story)
   Rules: use ONLY facts present in seed records or kept pages.
   Do not invent numbers, dates, names, or events. If a card claim
   has no source, it goes to Uncertainties.
4. Outline: ONE call, role `outline`
   (deepseek/deepseek-v4.1-flash-1214 via OpenRouter). Input: research
   pack only (not raw pages). Output:
   - Hook scene (first 30 seconds, concrete, viewer inside it)
   - The big question stated within the first minute
   - 4–5 sections matching the layer map; each section: its
     question, the evidence it uses, the turn that opens the next
     section, target length in characters for a ~11,000-char script
   - Mid-video turn (the moment the assumed answer breaks)
   - Ending takeaway (concrete before → after belief, no moral
     lecture, no CTA)
   Outline must not introduce facts absent from the pack.

Total model calls per run: 3 (questions, pack, outline).
Total Exa searches per run: 3–5 (free tier).
Estimated cost: under $0.05 per run (DeepSeek is cheap; Exa free).
Show the estimate BEFORE running and the actual cost after, from the
Task 012 usage log. No automatic retry of a possibly-billed call
without recording it. No automatic re-run on failure — the owner
presses the button again manually.

## Persistence
- Save pack + outline + kept-page list + failures + cost under the
  chosen idea's id (e.g. ideas/research/<idea_id>.json), versioned:
  re-running creates a new version, never overwrites or deletes the
  old one. The owner can view previous versions.
- A run that fails partway keeps whatever completed (e.g. questions
  and pages saved even if the pack call fails) so paid work is never
  discarded. UI shows exactly which step failed, in plain Burmese.

## UI (plain Burmese, effortless)
- One page or section reachable from /champions and /ideas showing:
  chosen idea title, "Research လုပ်မယ်" button with cost estimate,
  live progress (which step: မေးခွန်းထုတ် / web ရှာ / pack ဆောက် /
  outline ဆွဲ, with counts), then the pack and outline readable in
  the page, source URLs listed, uncertainties clearly marked,
  actual cost, version list.
- Progress must be real (persisted state the page polls), must not
  stick on "running" after a crash/restart (stale-state recovery
  like Task 014), stale errors from a previous run must clear when a
  new run starts, and polling must stop when idle so selected text
  does not disappear.
- No manual file handling by the owner at any point.

## Robustness (lessons from Task 014 live failures)
- Every external call has a timeout; one Exa search failing does not
  fail the run.
- Parsers must tolerate model output variation (JSON object vs list,
  alternate field names, markdown fences) and repair what is safe
  instead of rejecting everything.
- Thread-safe writes to shared usage/state files (parallel-safe).
- Plain Burmese error messages; raw exception text only in logs.

## Tests
- Offline/stub tests only, zero network: fake Exa responses and fake
  model responses (non-stub wiring test with a fake provider, like
  the Task 014 regression test), pack parsing incl. list/fence
  variants, unsupported-claim → uncertainties behaviour on a fixture,
  Exa-failure degradation (seed-only pack, marked in UI state),
  versioning (re-run keeps old version), missing EXA_API_KEY error,
  cost estimate/actual recording, stale-running recovery.
- Full existing suite must pass. Report the test count.

## Acceptance
- Owner: choose champion → open research page → press one button →
  watch progress → read pack + outline with sources and
  uncertainties → see actual cost. No file re-insertion.
- Plain summary: files changed, test count, owner live-test steps,
  and the exact model ids + Exa endpoint used.
- Commit and push to master.
