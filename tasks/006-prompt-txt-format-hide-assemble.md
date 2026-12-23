# Task 006 — Prompt .txt format for Flow extension (serial number only) and hide assemble stage

## Context

Task 005 added a one-file .txt download of all prompts, formatted with
beat numbers, timings and Burmese narration lines. The owner clarified
how the file is actually used: the whole file is copied at once into a
Flow extension that generates the images. Any extra text (beat labels,
timings, narration) would be treated as prompt text and corrupt the
generation.

The owner also does final editing in CapCut (voice + images) and may
never upload images back into the web app. The assemble stage is
therefore not needed in the UI.

## What to change

### A. .txt download format: serial number + prompt only

The downloaded file must contain ONLY numbered prompts, in beat order,
separated by a blank line:

```text
1. Clean digital storybook illustration, ... (full prompt)

2. Clean digital storybook illustration, ... (full prompt)

3. Clean digital storybook illustration, ... (full prompt)
```

- Serial number starts at 1, increments by 1, format `N. ` at the start
  of each prompt.
- No beat labels, no timings, no narration lines, no headings, no
  footer, no other text anywhere in the file.
- Each prompt is a single paragraph (no line breaks inside a prompt).
- UTF-8, plain text. Filename may stay `flow-prompts-<jobid>.txt`.
- Per-beat Copy buttons in the UI stay as they are (prompt only, no
  serial number needed there — keep current behaviour unless it already
  differs, then report it).

### B. Hide assemble from the UI

- Remove/hide the assemble stage, image-upload-for-assembly and related
  cards/buttons from the web UI job view. The owner's flow ends at image
  prompts: script → voice → image prompts → download .txt.
- Do NOT delete backend assemble code, endpoints or tests in this task.
  The owner may want it later; it simply must not be presented in the
  UI. If hiding requires touching shared UI code, keep the change
  minimal and reversible.
- If any other UI element references assemble (progress steps, stage
  lists, status text), update it so the owner never sees an assemble
  step they cannot/need not complete. A job must be able to reach a
  "done" state at image prompts.

## Scope

- Download format code, web UI, tests. Do not change prompt
  style/assembly, validator, Visual Bible behaviour, voice generation.
- Burmese UI text stays Myanmar Unicode.

## Acceptance criteria

1. Downloaded .txt matches the format above exactly: serial-numbered
   prompts only, blank line between, no other text (test with a
   multi-beat job; assert no "Beat", no timing pattern, no narration).
2. Prompt count in the file equals beat count, order preserved (test).
3. No assemble stage/card/button visible in the UI job view; job flow
   completes at image prompts (test or verified UI state).
4. Backend assemble code/endpoints still exist and their tests still
   pass.
5. Full test suite passes.
6. Final summary includes a short sample of the new .txt format (first
   two prompts) exactly as downloaded.

## When done

Commit and push. Final summary: files changed, test results, criterion 6
sample.
