# Task 012 — OpenRouter route + real cost counter (paid design stage 1)

## Why

Owner approved the paid design direction (2026-12-18) and asked for
this task. Full design: research pack → outline → Gemini draft →
DeepSeek critique → Gemini targeted revision, with a 3-judge idea
panel and seed bank. This task is STAGE 1 ONLY: the model route and
cost tracking everything else will stand on. Do not build judges,
seed bank, research pack, or outline in this task.

## Owner decisions that stand (do not re-litigate)

- Script draft/revision and image prompts: Gemini only. Writing style
  (Task 011) unchanged. Own-script paste path never removed.
- No topic avoidance, no fact-checking gate, no final-check stage.
  Paid work is never discarded by code; versions are kept.
- No auto-regenerate loops. Every live call costs owner money.
- UI plain Burmese, no JSON shown to owner.
- Do NOT call any live model to test this task. Offline/stub tests only.

## Model roles (config, not hardcoded in logic)

Define a role → model config (env or config file, owner-editable):

- `viewer_judge`, `draft`, `revision`, `image_prompts`:
  `google/gemini-3.8-flash`
- `editor_judge`, `research`, `outline`, `critique`:
  `deepseek/deepseek-v4.1-flash-1214`
- `skeptic_judge`: `openai/gpt-6.1-terra`
- `bulk`, `extraction`: `google/gemini-3.5-flash-lite`

Verify each model id exists via OpenRouter's public models API
(`GET https://openrouter.ai/api/v1/models`, no key needed) at
implementation time and record the verified ids + list prices in the
summary. If an id does not exist, stop and report — do not silently
substitute another model.

## Changes

### A. OpenRouter client
- New module (e.g. `app/model_router.py` or fit existing layout):
  one function to call a role with messages, returning text + usage
  (prompt tokens, completion tokens, cost if the API reports it).
- Key from env `OPENROUTER_API_KEY`. Never log or display the key.
- Pin provider for open-weight models (DeepSeek) where the API allows
  provider selection, to avoid host quality variance; document the
  chosen provider in the summary. If pinning is not possible, say so.
  The dated Dec 14 DeepSeek V4.1 Flash build is pinned and set a max price
  cap so routing cannot silently pick an expensive host.
- GPT-6.1 Terra: one endpoint may require an approved account; if the
  call fails for that reason, report it plainly — do not silently swap
  the skeptic model.
- Gemini 3.8 Flash list price doubles 2027-01-01; cost estimates must
  use the price in effect on the call date, not a hardcoded price.
- Errors: surface plain Burmese error in UI; never retry automatically
  more than once, and never retry a call that may have been billed
  without recording it.

### B. Gemini route: AI Studio balance first
- Owner already has paid balance on the existing AI Studio Gemini key.
  Gemini roles must use the existing direct Gemini route FIRST.
- Only when that route fails with a quota/balance error, fall back to
  OpenRouter Gemini for that call, and record which route served it.
- Do not remove or break the existing Gemini route; image prompts and
  current pipeline keep working exactly as now.

### C. Real cost counter
- Persistent usage log (append-only file or existing store): date,
  role, model, route (ai-studio/openrouter), prompt tokens,
  completion tokens, cost USD (API-reported if available, else
  computed from verified list prices, labelled as estimate).
- UI: plain Burmese summary — today / this month total USD, and
  per-role breakdown. No JSON.
- Existing daily usage counter (Task 008) keeps working; this adds
  money, it does not replace quota counts.

### D. Tests (offline only)
- Stubbed OpenRouter responses: usage parsed, cost computed/logged.
- Fallback test: AI Studio quota error → OpenRouter route used and
  logged as such; non-quota error → no silent fallback.
- Config test: every role resolves to a model id; missing key gives
  a clear Burmese error, no crash.
- Full existing offline suite passes; stub mode zero network.

## Scope
Route + config + cost log + UI summary + tests only. Do not change
idea generation, script writer behaviour, voice, Visual Bible, Flow
prompts, validator, assemble, or Task 006. No judge/seed/research
code yet.

## Acceptance
1. Verified model ids + prices recorded in summary (from models API).
2. Role config owner-editable; keys only from env, never displayed.
3. Gemini roles prefer AI Studio route, fall back on quota/balance
   error only, route recorded per call.
4. Cost log + Burmese UI summary (today/month, per role).
5. Full offline suite passes; no live model call made.
6. Plain summary: files changed, test count, owner live-test steps
   (set OPENROUTER_API_KEY in .env → run app → one small existing
   action → check cost summary shows the call).

Commit and push when done.
