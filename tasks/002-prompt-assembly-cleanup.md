# Task 002 — Clean up Flow prompt assembly into natural scene language

## Context

Task 001 (commit `e6a270d`) locked the approved style header, shot grammar
and Visual Bible approval flow. That work is correct and must not be
redone. This task fixes prompt *quality* issues found when reviewing the
Task 001 sample prompts (keyring story). The prompts are functional but
bloated and meta; image models (Google Flow) respond better to natural
scene description than to labelled data dumps.

Problems in the current output:

1. Character boilerplate is duplicated: the locked header already describes
   the stickman, then the scene repeats "simple stickman characters with
   very large white round heads, dot eyes side by side, small expressive
   mouths, a few hair strands, thin black stick arms and legs and small
   torsos wearing detailed era-accurate costumes:" before the actual
   character description.
2. Label-style injections: "Location: home doorway.", "Visible defining
   features: ...", "Locked layout: ...", "Palette mood: warm morning
   gold.", "Avoid these anachronisms for this era and country: ...".
   These are meta labels for humans; an image model may render them as
   text in the image or ignore them.
3. Hand close-up embeds the full character description inside the sleeve
   text: "sleeve matching the costume (A thin man with a few hair strands,
   wearing a longyi and a white shirt with rolled sleeves (age stage:
   young adult; identifying marker: red thread bracelet))". The model may
   draw the whole man instead of a hand.
4. Metaphor shots still get location, locked layout, palette mood and
   anachronism injections, contradicting "no real-world scene, no
   characters".
5. Object close-up also gets the white-mitten rule injected, although it
   is prop-only; mentioning hands invites a hand into the image.

## What to change

Rewrite prompt assembly (the code that wraps Gemini's scene content with
Visual Bible data, in `app/flow_prompts.py` / `app/story_bible.py` as
appropriate) so the final prompt reads as natural scene description:

- Keep `LOCKED_FLOW_HEADER` byte-identical and first. Do not change it.
- After "Scene:", write flowing sentences, no field labels. Convert
  injections to prose, e.g.:
  - location + layout + defining features →
    "At a home doorway, a wooden shoe rack stands on the left and a
    hanging key hook board is on the right wall."
  - palette mood → weave into the scene sentence ("warm morning gold
    light") rather than "Palette mood: ...".
  - anachronisms → a single natural negative sentence only when the list
    is non-empty and relevant to the shot: "No smartphones, no smart
    locks, no plastic key cards." (Not "Avoid these anachronisms for
    this era and country:".)
- Character description: state only what is specific to this character
  (age stage in words, hair, costume as visual features, identifying
  marker). Do not repeat the generic stickman boilerplate that is already
  in the header. Keep "dot eyes side by side, small visible mouth, face
  upright" only for glimpse_pov / reaction close-ups where the face is
  large.
- Shot-specific injection matrix:
  - wide: character(s) specific description, location prose with locked
    layout, key props with fixed design, palette mood in prose,
    anachronism negatives.
  - glimpse_pov: character specific description + face rule, what they
    see, location prose (layout only if visible), props, anachronisms.
  - object_closeup: prop fixed design only, surface/background hint,
    palette mood in prose. NO character description, NO mitten rule,
    NO hands mentioned at all. Add "No people, no hands."
  - hand_closeup: white mitten rule (exact rule text as in Task 001),
    sleeve described by garment only (e.g. "a white shirt sleeve with
    rolled cuff", plus identifying marker if it is on that wrist/arm),
    prop fixed design, location hint only if visible. NO full character
    description, NO age stage, NO face/hair text.
  - environment: location prose with locked layout and defining
    features, palette mood, anachronisms. "No people."
  - metaphor: inner-state visualisation only (memory orbs / thought
    bubble / emotion marks), mood colours. NO location, NO layout, NO
    anachronisms, NO character description. "No real-world scene, no
    characters."
- Keep every prompt fully standalone; keep the header-impostor stripping
  from Task 001; keep shot grammar validation, max-3-props and
  no-type-more-than-twice rules unchanged.
- Prompt length: aim noticeably shorter than current output. If the same
  fact would appear twice, keep it once.

## Scope

- Prompt assembly code and its tests only. Do not change the Visual Bible
  schema, approval flow, gate behaviour, voice, assemble or overlay.
- Backwards-safe with existing approved Visual Bibles (no schema change
  should be needed; if you believe one is, stop and say why in your
  summary instead of changing it silently).
- Burmese text handling stays UTF-8 / Myanmar Unicode safe.

## Acceptance criteria

1. `LOCKED_FLOW_HEADER` unchanged, still first in every prompt (test).
2. No label-style injections remain: generated prompts contain none of
   "Location:", "Locked layout:", "Palette mood:", "Visible defining
   features:", "Visible objects:", "Avoid these anachronisms",
   "age stage:", "identifying marker:" (test).
3. Generic stickman boilerplate appears only in the header, not repeated
   in the scene text (test).
4. Shot matrix respected (tests): object_closeup has no mitten/hand text;
   hand_closeup has the mitten rule and garment-only sleeve, no hair/face
   text; metaphor has no location/layout/anachronism text.
5. Existing test suite passes; update tests that asserted the old label
   format.
6. In your final summary, include the same 3 sample prompts as Task 001
   (keyring wide / hand close-up / metaphor) regenerated with the new
   assembly, in full, so the owner can compare and paste into Flow.

## When done

Commit and push. Final summary: files changed, test results, and the 3
full sample prompts from criterion 6.
