# Task 005 — Simplify the UI: automatic Visual Bible, straight to prompts, one text-file download, no test jobs

## Context

The owner does not read code or JSON. The Visual Bible approve step added
in Task 001 shows JSON the owner cannot evaluate, so it adds friction
without benefit. The owner has decided:

- Images are good enough as they are; story and voice are what matter.
  Do not change prompt style/assembly in this task.
- The Visual Bible must work automatically in the background, with no
  approve step shown to the owner.
- After narration + voice status/timing are inserted, the flow goes
  straight to image prompts.
- All prompts must be downloadable as ONE text file, instead of copying
  beat by beat.
- Jobs the owner did not create (test/stub jobs created while the coding
  agent runs tests) keep appearing in the UI job list. The owner does not
  want to see them.

## What to change

### A. Visual Bible: automatic, invisible

- Remove the Visual Bible card/editor/approve UI from the web UI. The
  owner must never see Visual Bible JSON or an approve button.
- When image-prompt generation is started for a job that has no Visual
  Bible yet, generate it automatically first (same Gemini call as the
  old Propose step), then continue to beat prompts in the same run. No
  owner confirmation in between.
- If a Visual Bible already exists for the job, reuse it as today
  (do not regenerate, do not overwrite).
- Remove the approval gate: prompt generation must not refuse because a
  bible is unapproved. Keep the bible file/artifacts on disk exactly as
  now (other code and debugging rely on them); only the owner-facing
  step and the gate go away.
- Paid-call safety: the existing confirm behaviour for live generation
  stays as it is for the prompt generation action itself; the automatic
  bible generation is part of that same confirmed action, not a separate
  surprise charge. In stub mode everything stays offline.
- Errors: if automatic bible generation fails, show a clear Burmese
  error message in the UI and stop that run; do not leave the job in a
  stuck state, and allow retry.

### B. Straight to image prompts

- The job flow in the UI must read as: script/narration → voice
  (chunks, Colab status/timing upload) → image prompts. Remove or hide
  intermediate steps/cards that are not part of this path (research,
  ideas, scene planning, Visual Bible) from the main job view. Do not
  delete backend code for them in this task; just stop presenting them
  as steps the owner must go through.
- When voice timing (beats) is available, the image-prompt action is
  immediately available — no other prerequisite clicks.

### C. One text-file download for all prompts

- Add a "Download all prompts (.txt)" action in the image-prompt section,
  available when prompts exist.
- The file contains every beat prompt in order, plain text, UTF-8,
  formatted for easy copying into Flow, e.g.:

  ```text
  Beat 1 (0.00-3.59s)
  <full prompt>

  Beat 2 (3.59-7.24s)
  <full prompt>
  ```

- Include the Burmese narration line for each beat above its prompt if
  available (helps the owner match images to narration), clearly
  separated from the prompt text itself.
- Filename includes the job id/name and date or similar, e.g.
  `prompts-<job>.txt`. Download must not trigger any generation.
- Keep the existing per-beat Copy buttons.

### D. Test jobs must not appear in the UI

- Find why jobs the owner did not create appear in the job list (likely
  tests or stub runs writing into the real `jobs/` folder). Fix the root
  cause: tests and stub/demo runs must write to a temporary/test
  directory, never the owner's real jobs folder.
- The UI job list shows only real owner jobs. If a marker is needed to
  distinguish them (e.g. a field in job.json), add it in a
  backwards-compatible way: existing real jobs without the marker still
  show.
- Provide a safe way to clean up the already-created test jobs: either a
  delete/archive action in the UI per job, or a one-time cleanup that
  removes only jobs positively identified as test/stub jobs. Never
  delete a job that contains owner data (script, voice, prompts,
  images). When in doubt, keep the job and report it.
- Deleting a job from the UI (if implemented) must ask for confirmation
  and only affect that job's folder.

## Scope

- Web UI, job listing/creation paths, prompt download endpoint, tests.
- Do not change: prompt style/assembly, validator, metaphor guardrails,
  voice generation, assemble, overlay.
- Burmese UI text stays Myanmar Unicode; new UI text in Burmese where
  the surrounding UI is Burmese.

## Acceptance criteria

1. No Visual Bible card, JSON editor or approve button anywhere in the
   UI; prompt generation on a job without a bible auto-generates it and
   completes prompts in one run (test with stub adapter).
2. Prompt generation is never blocked by bible approval state (test:
   unapproved/legacy bible still generates).
3. Main job view shows only script → voice → image prompts path.
4. Download-all-prompts returns one UTF-8 .txt with every beat in order,
   timing, narration line and full prompt (test), and triggers no
   generation.
5. Running the full test suite creates zero new entries in the owner's
   real jobs folder / UI job list (test or verified by listing before/
   after).
6. Existing real jobs still appear and open normally.
7. Full test suite passes.
8. Final summary explains: where test jobs were coming from, how they
   are prevented now, how existing test jobs were cleaned up (or how the
   owner cleans them), and confirms the new owner flow step by step.

## When done

Commit and push. Final summary: files changed, test results, criterion 8
items.
