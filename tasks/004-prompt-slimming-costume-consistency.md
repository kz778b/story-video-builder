# Task 004 — Slim the Flow prompts, fix costume consistency and the remaining validator flag

## Context

Tasks 001–003 locked the style, cleaned prompt assembly, fixed most
validator false positives and added metaphor guardrails. The owner tested
again with a real script and generated images in Flow. Style is right;
three problems remain:

1. **Prompts have grown too long.** A hand close-up prompt is now ~170
   words: a 5-sentence header, the hand/orb described twice (once in the
   injected text, once in Gemini's content), plus a 2-sentence mitten
   rule. Important details (costume colour, background) get buried and
   the image model fills gaps itself. Example: the sleeve was written as
   just "A shirt sleeve", so Flow invented an ornate green medieval
   sleeve and a castle-library background for a bedroom scene.

2. **Costume consistency.** Sleeve/costume colour and style are not
   carried exactly from the Visual Bible into close-ups, so costumes
   change between images. (Background layout not matching exactly
   between images is acceptable to the owner — do not spend effort on
   exact room layout.)

3. **One validator flag remains.** Beat 5 content ("On a calm deep
   midnight navy expanse, three warm golden and soft mint green glowing
   orbs arrange themselves neatly along a single sweeping curve of gentle
   light, illustrating peaceful mental organization.") was still flagged
   "beat 5 content mentions unselected character
   char_protagonist_sleeping", although no character is depicted. Find
   why (matching, Gemini second-check verdict, or checker-failure
   fallback) and fix the root cause. If it was the fail-open fallback,
   make the UI message distinguish "checker could not verify" from a
   confirmed mention.

## What to change

### A. Prompt slimming (main change)

Target: a typical prompt should be roughly 50–90 words, containing only
what the image model needs. Nothing may be stated twice.

- Shorten the locked header. Keep the style essentials only, e.g.:

  "Clean digital storybook illustration, smooth shading, crisp edges, no
  brush strokes, no watercolor texture, 16:9."

  The full character description moves out of the header; it is included
  only in shots where the character is visible, in short form (large
  white round head, dot eyes, thin black stick limbs, small torso in
  <costume>). Keep "no text, no letters, no numbers, no watermark" and
  subtitle space only where relevant (wide/glimpse); a short negative
  tail is fine.
- Dedupe scene content: if Gemini's content already describes the hand/
  prop/action that assembly would inject, do not inject a second
  description. Assembly adds only what is missing (costume colour,
  background hint, negatives).
- Mitten rule: shorten to one clause, e.g. "white mitten hand on a thin
  black stick arm; no skin tone, no realistic hands". Only in
  hand_closeup.
- Shot-specific minimal content:
  - wide: short character form + costume, setting in one sentence,
    action, palette/light in a few words.
  - glimpse_pov: face rule in short form, what is seen, action.
  - object_closeup: prop design, surface/background hint, "No people, no
    hands."
  - hand_closeup: mitten clause, exact sleeve (colour + garment from the
    Visual Bible costume), prop design, background hint (room/place
    type, not exact layout).
  - environment: place in one sentence, light/palette, "No people."
  - metaphor: orbs/thought bubble, deep calm background, simplicity
    clause, "No real-world scene, no characters."
- Keep all Task 001–003 protections: header-impostor stripping, shot
  grammar, metaphor banned terms, validator + Gemini second check,
  Visual Bible approval gate.

### B. Costume consistency

- Every prompt that shows the character or a sleeve must state the
  costume colour and garment exactly as in the approved Visual Bible
  (e.g. "dark blue pajama sleeve", not "a shirt sleeve").
- If the Visual Bible costume lacks a colour, the Visual Bible proposal
  step must require one (validation), so close-ups never guess.

### C. Beat 5 flag root cause

- Reproduce with the exact content above, identify which path flagged
  it, fix it, and add a regression test. General fix only — no
  episode-specific hardcoding.

## Scope

- Prompt assembly, header constant, Visual Bible costume validation,
  validator/checker messaging, tests. Do not change voice, assemble,
  overlay, approval flow or shot grammar rules.
- The header change is owner-approved by this task; update the style
  version accordingly.

## Acceptance criteria

1. Sample prompts for all six shot types are each ≤ ~90 words, state
   nothing twice, and still contain: style, shot subject, exact costume
   colour where visible, background hint, needed negatives (test on word
   count and key phrases).
2. Hand close-up sample states the exact sleeve colour/garment from the
   Visual Bible (test).
3. Beat 5 regression: the exact content above produces no confirmed-
   mention flag (test); if the checker cannot run, the message says so
   distinctly.
4. Existing protections still pass their tests (header lock, impostor
   stripping, metaphor bans, validator true/false positives, gate).
5. Full test suite passes.
6. Final summary includes the same hand close-up prompt before/after
   (word counts) and one wide + one metaphor sample in full, so the
   owner can A/B test short vs long in Flow.

## When done

Commit and push. Final summary: files changed, test results, criterion 6
samples, and the root cause found for the beat 5 flag.
