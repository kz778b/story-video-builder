# Task 009 (Part 2 of 3) — Source pack for a chosen idea

## Background (owner decisions, do not re-litigate)

Part 1 (Task 007, commit `2b9ac3c`) built the isolated Idea Engine:
`app/idea_engine/`, an Ideas page at `/ideas`, idea batches persisted
under `ideas/`, and a persisted "chosen idea". Task 008 (commit `6c50489`) added per-job model routing:
bulk work goes to a cheap high-quota model, quality Burmese writing to
the strong model, with automatic fallback on quota errors.

PREREQUISITE — do not start this task until the Task 008 follow-up fix
is committed and live-verified: the original bulk id
`gemini-2.5-flash-lite` is retired for new users (404 NOT_FOUND) and
must be `gemini-3.5-flash-lite`; model fallback must actually switch
models, and 404 model-not-found must trigger the same one-time fallback
as quota errors. This task must use the bulk *route* (`job_type="bulk"`)
only — never hardcode a model id here.

This is Part 2: for the owner's chosen idea, build a **source pack** —
a set of interesting "ingredients" the owner picks from, which Part 3
(the script writer, later task) will turn into a script. Build Part 2
so Part 3 can attach cleanly, but do not build Part 3 now.

Owner rules that still apply:
- NO topic avoidance, no safety/topic filtering beyond what the model
  itself does. The owner decides what to use.
- NO fact-checking system. This is entertainment; curiosity flow
  matters. Source links are kept only so the owner can see where an
  ingredient came from — never present them as "verified".
- The existing "paste your own script" path must NEVER be removed or
  broken. This module stays separate from the voice/prompt pipeline.
- Quota matters: owner targets ~20 videos/month within free/near-free
  quota. Source-pack work is BULK work — it must use the bulk model
  route from Task 008, never the quality model.
- The owner does not code. UI labels in plain Burmese (Myanmar
  Unicode), no JSON shown to the owner, errors in plain Burmese.

## What to build

### A. Deep fetch from open-access sources (no API keys)

For a chosen idea, gather source material automatically. The owner
provides nothing and signs up for nothing. Use only keyless,
officially open endpoints:

- **Semantic Scholar** Graph API (paper search; title, abstract,
  year, venue, open-access PDF link when present).
- **PubMed** E-utilities (`esearch` + `efetch`; title + abstract).
- **arXiv** API (title + abstract; full text only if cheap to get).
- **Wikipedia** (search + page summary/extract; English edition for
  breadth, Myanmar edition too if a match exists).

Rules for fetching:
- Polite use: descriptive User-Agent, short timeouts (e.g. 10s),
  at most a handful of requests per source per pack, no retry loops.
  Respect HTTP 429 by skipping that source for this pack.
- Fail soft per source: if one source is down, blocked, or returns
  nothing, the pack still builds from the others, and the result
  metadata notes which sources contributed. Never fail the whole
  request because one source failed. (Owner note: Gemini itself may
  need a VPN from Myanmar; these APIs may behave differently — fail
  soft either way.)
- Cache fetched responses on disk under the ideas area so rebuilding
  a pack for the same idea does not re-fetch everything.
- Abstracts/extracts are enough; do not download and parse full PDFs
  in this task. If an open-access full-text link exists, store the
  link in the pack for later.

### B. From Burmese idea to search queries

- One bulk-model call turns the chosen idea (title, hook, angle)
  into 3–5 short English search queries covering different angles
  (e.g. the psychology mechanism, a famous experiment, history,
  surprising statistics). Queries are stored in the pack.
- In stub mode, use deterministic sample queries offline.

### C. Ingredient extraction (bulk model, batched)

- Feed the fetched titles/abstracts/extracts to the bulk model in as
  few calls as possible: **at most 3 bulk-model calls per pack**
  total (including the query call in B). Truncate long abstracts
  before sending; cap total input size.
- Output: structured ingredients, each with:
  - `text_my` — the interesting point, written in Burmese, 1–3
    sentences, concrete (names, numbers, scenes — not vague claims)
  - `kind` — one of: `surprising_fact`, `human_scene`, `number`,
    `twist`, `myanmar_angle` (how it could localize for Myanmar
    viewers)
  - `source_title` + `source_url` — where it came from (provenance
    only, not verification)
- Aim for roughly 12–20 ingredients per pack, favouring concrete,
  visual, human moments over abstract theory. Extraction instructions
  must say: keep the strange specific details, do not smooth them
  into generic statements.
- Validate the structured output like Task 007 does; on malformed
  output, one repair retry maximum, then a plain Burmese error.

### D. Persistence and owner selection

- Persist each pack under the existing `ideas/` area, linked to the
  idea id (e.g. `ideas/packs/<idea_id>.json` or similar — your call,
  consistent with Task 007's layout). Rebuilding a pack for the same
  idea replaces or versions it without losing the owner's previous
  selections silently — simplest acceptable behaviour: keep previous
  selections for ingredients whose text is unchanged, and say so in
  the summary.
- The owner picks ingredients with checkboxes; selection persists
  across restarts. Part 3 will read: chosen idea + selected
  ingredients. Expose that as a clean internal function/API now.

### E. UI (inside the existing Ideas room)

- On the chosen idea: a "Source pack ထုတ်ပေး" button, loading state,
  plain Burmese error with retry on failure.
- Ingredients shown as cards grouped or labelled by kind, each with
  a checkbox and a small source link. A counter shows how many are
  selected. "အကုန်ရွေး / အကုန်ဖြုတ်" (select all / none) is welcome
  if trivial.
- Show which sources contributed (small plain text), and the search
  queries used, collapsed or small — transparency without clutter.
- Existing job UI and flow unchanged.

### F. API

- Endpoints following existing conventions, e.g.:
  - `POST /api/ideas/{idea_id}/source-pack` (build/rebuild)
  - `GET /api/ideas/{idea_id}/source-pack`
  - `POST /api/ideas/{idea_id}/source-pack/selection`
- Stub mode: fully offline, deterministic sample pack, zero network
  calls (no Gemini, no source APIs).

## Scope

- Idea-engine module additions + Ideas page UI + endpoints + tests.
- Do not change: prompt style/assembly, validator, Visual Bible,
  voice, assemble, existing job flow, Task 006 items (serial-number
  .txt, hiding assemble — still postponed by the owner), Task 008
  routing behaviour (use it, don't redesign it).
- No new API keys, no new paid services, no PDF parsing, no
  fact-checking, no topic filtering.

## Acceptance criteria

1. Stub mode: building a pack for a chosen idea returns structured
   ingredients with all fields, persisted, shown in the UI, fully
   offline (tests with fake fetchers; zero real network).
2. Each source fetcher is unit-tested against recorded/fake
   responses; one source failing still yields a pack from the rest
   (test).
3. Bulk model route is used for query + extraction calls, at most 3
   model calls per pack (test with fake adapter counting calls).
4. Ingredient selection persists across restart (test); rebuilding
   does not silently wipe selections (behaviour stated in summary).
5. Existing job flow untouched; full offline test suite passes;
   tests write only to temp dirs, never the owner's real `ideas/` or
   `jobs/` folders.
6. Final summary in plain language: files changed, test results,
   which sources contributed in your test, how the owner tries it
   step by step, and one sample ingredient list from stub mode.

## When done

Commit and push. Final summary per criterion 6.
