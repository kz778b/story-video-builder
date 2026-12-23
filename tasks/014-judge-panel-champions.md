# Task 014 — Judge Panel + Bucket Champion Flow (stage 3)

## Goal
From the seed bank (Task 013, 60 real seeds extracted), generate idea
candidates per bucket, judge them with 3 independent judges, and show the
owner only passing bucket champion cards to choose from by feel.

## Scope — stage 3 only
Do NOT build: research pack, outline, script changes, Exa integration.
Do NOT change: script writer style, image prompts, voice, assemble,
own-script path, Task 006.

## Candidate generation
- 4 candidates per bucket, buckets 1, 2, 3, 5, 6 → 20 total.
- One generation call per bucket (5 calls), using that bucket's unused
  seeds as raw ingredients (facts/mechanisms only).
- Candidates must build their OWN angle/story. Never copy a source
  video's structure, examples order, or conclusion.
- No topic avoidance: sensitive topics are shown, owner decides.
- Each candidate card must contain:
  - Burmese title + hook line
  - Viewer's assumed cause/answer
  - Real mechanism (named concept where one exists)
  - 4–5 escalating layers (each layer raises a new question)
  - At least one concrete example / experiment / real event
  - Changed view after watching (concrete before → after belief)
  - Source seed ids used
- Bucket rules (separate from judge criteria, enforced in generation):
  - Bucket 3: anchor in a real named place/event, with when; no vague
    "some cities/countries"; abstract mechanism alone is not enough.
  - Bucket 5: life-course birth → old age milestones with periodic
    comparison to the viewer's own life; closed/controlled societies
    and past lives only.
  - Bucket 6: viewer enters unknown place/world OR one world rule
    changes; at least 3 room-scale scenes; a real anchor
    (experiment/station/mission/measured fact); no destruction-timeline
    only. Bucket 6 is a capped wildcard (~2/month): if it was chosen
    twice in the current calendar month, skip generating it and say so
    in the UI.
- A single interesting fact is one layer, not an idea. Comforting/
  validation or lecturing angles are weak. Title/hook alone is not
  enough; the subject must sustain a ~10 minute script.

## Judges — 3 independent calls, judges never see each other's answers
Each judge reads all 20 cards in ONE call (3 judge calls total).
Use Task 012 role routing and cost logging:
- Viewer judge: role `viewer_judge` (Gemini Flash, AI Studio first).
  Core questions: Will the viewer's view actually change after
  watching? What is lost if they never know this? Reject generic or
  transferable impact claims ("gain knowledge", "understand yourself
  better" without a concrete before/after).
- Script editor judge: role `editor_judge` (DeepSeek V4.1 Flash -1214
  via OpenRouter). Core question: Do the layers genuinely escalate and
  sustain 10 minutes without repetition?
- Skeptic judge: role `skeptic_judge` (GPT-6.1 Terra via OpenRouter).
  Core questions: Already done/seen or predictable from the title?
  Single-fact idea? Comfort/lecture angle, decorative concept label,
  or copied source angle?
- Each judge returns per card: pass / waiting / reject + the weakest
  point in one line. NO numeric scores.
- If a judge route fails (e.g. GPT Terra approved-account endpoint),
  report it plainly in the UI and proceed with the remaining judges
  only if at least 2 responded; never silently substitute a model.

## Champion selection
- Per bucket, the champion is the candidate with the most judge passes
  (ties: fewer rejects, then editor judge's pass wins).
- A champion is shown only if at least 2 of 3 judges pass it.
  If a bucket has no passing champion, show fewer cards — never fill
  with a weak idea.
- 1 of 3 passes → waiting list (internal, with reason recorded).
  0 of 3 → rejected. Waiting/rejected are never shown as owner work.
- Unchosen passing champions go to a reserve bank (separate from seed
  bank and waiting list). Next round they re-compete against new
  candidates WITHOUT regenerating. After 3 non-selections, demote to
  waiting.
- Owner chooses 1 card by feel. No reason is asked. Log shown/chosen
  with dates; do not infer bucket preference from a single choice.
- The chosen champion's main seed is marked used; losing candidates'
  seeds return to unused with a cooldown (not reused next round).
- NO automatic regeneration. If all shown cards are disliked, that is
  a system failure to report, not a reason to silently spend more.
  Regenerating is a manual owner action only.

## UI (plain Burmese)
- One page (extend /ideas or new /champions): "Generate" button with
  estimated cost shown BEFORE running; progress display while running
  (which stage: generating / judging); champion cards with title, hook,
  mechanism, layers, changed view, judge votes (2/3 or 3/3) and the
  dissent weakest-point if any; choose button per card; reserve bank
  count; plain Burmese errors.
- Show actual cost of the round after it finishes (from usage log).

## Cost discipline
- One round = 5 generation calls + 3 judge calls. Estimate roughly
  $0.15–0.25; show the estimate before, actual after.
- No retry of a possibly-billed call without recording it.
- All calls go through Task 012 routing/cost log.

## Tests
- Offline/stub tests only, zero network: candidate parsing, champion
  selection incl. ties, 2/3 gate, fewer-cards behaviour, reserve bank
  re-compete + demotion after 3, waiting/reject handling, seed
  used/cooldown marking, Bucket 6 monthly cap, judge-route failure
  degradation, no-auto-regenerate.
- Full existing suite must pass.

## Acceptance
- Owner can run one round, see only passing champion cards (max 5),
  choose one, and see actual cost.
- Plain summary: files changed, test count, owner live-test steps.
- Commit and push to master.
