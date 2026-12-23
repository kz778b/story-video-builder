# Task 008 — Model routing by job type (quota protection)

## Context

The owner currently has only Gemini 3.8 Flash configured. Its free
tier is ~20 requests/day, so even testing can exhaust quota. The
owner targets ~20 videos/month within free/near-free quota. Different
jobs need different models:

- Bulk work (idea generation, source-pack extraction in Part 2,
  classification/validation checks): cheap high-quota model
  (Flash-Lite class, ~500 requests/day free).
- Quality Burmese writing (script writing in Part 3): the strong
  model (3.8 Flash class, ~20 requests/day free).
- Existing image-prompt generation: keep current behaviour/model
  unless routing below clearly applies; do not degrade prompt quality
  to save quota without reporting it.

## What to build

### A. Per-job model config

- Config (config.yaml or existing settings mechanism) gains model
  choices per job type, e.g.:
  - `models.bulk` — default a Flash-Lite class model id
  - `models.quality` — default the owner's current 3.8 Flash model id
  - `models.prompts` — default current behaviour
- Exact model ids: use ids that exist in the owner's current config /
  Gemini naming already in the codebase. If unsure an id is valid,
  keep it configurable and note it in the summary; do not hardcode a
  guessed id as the only option.
- The LLM adapter accepts a job-type/model parameter; callers pass
  their job type. Idea engine (Task 007) must use `bulk`.
- Backwards compatible: if new config keys are absent, fall back to
  the previously configured single model. Existing jobs/config keep
  working unchanged.

### B. Automatic fallback on quota exhaustion

- If a call fails with a quota/rate-limit error (HTTP 429 or the
  adapter's equivalent), retry once on the other configured model
  (bulk ↔ quality) and record in result metadata which model actually
  served the request and that a fallback happened.
- Do not retry non-quota errors this way. Do not loop.
- Stub mode unchanged and fully offline.

### C. Usage visibility

- Track per-day call counts per model (simple persisted counter, e.g.
  a JSON file outside jobs/, reset by date) and show them somewhere
  plain in the UI (small text is fine, Burmese label), so the owner
  can see quota consumption before it runs out. Counts are local
  estimates, label them as such.
- Tests must not write to the owner's real counter file (temp dirs).

### D. Owner-facing notes

- Final summary must state, in plain language: which model now serves
  which job, the exact config keys and current values, how the owner
  changes a model id if needed, and what happens when quota runs out.

## Scope

- LLM adapter/config, idea engine call site, usage counter + small UI
  text, tests.
- Do not change: prompt style/assembly, validator logic, Visual Bible,
  voice, assemble, idea generation instructions, Task 006 items.

## Acceptance criteria

1. Idea generation uses the bulk model (test with fake adapter
   asserting requested model).
2. Config absent → old single-model behaviour (test).
3. Quota error on primary → one fallback attempt on the other model,
   metadata records it; non-quota error → no fallback (tests).
4. Daily per-model counter increments and resets on a new date (test
   with injected date/temp dir); UI shows the counts.
5. Full offline test suite passes; stub mode makes zero network calls.
6. Final summary per section D, including exact model ids configured.

## When done

Commit and push. Final summary per criterion 6.
