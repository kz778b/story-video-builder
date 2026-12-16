# Task 003 — Fix validator false positives, add Gemini second check, metaphor style guardrails

## Context

Tasks 001–002 locked the style header, shot grammar, Visual Bible approval
flow and clean prose prompt assembly. The owner then tested the app with a
real script (sleep/dream episode) and generated images in Flow. Wide and
close-up shots came out in the approved style. Three problems appeared:

1. **Validator false positives.** Beats 2, 3 and 4 were flagged for review
   with messages like "beat 2 content mentions unselected prop
   prop_memory_orb" and "beat 4 content mentions unselected character
   char_viewer", although the content did not actually depict those
   entities. The entity-matching appears to trigger on single generic
   words (e.g. "memory") rather than on the entity actually being
   described. The prompts were still copyable and images generated fine,
   but false flags destroy trust in the review system.

2. **Metaphor shots drift out of style.** The metaphor images came out as
   photorealistic cosmic/neural art (magenta/cyan nebula clouds, intricate
   neural pathways, many puzzle pieces) instead of the approved clean
   digital storybook style. Cause: Gemini's scene content itself used
   cosmic language ("vast midnight-indigo expanse of the subconscious
   realm, intricate neural pathways flare... magenta and cyan cosmic
   clouds"), and the image model followed the content over the header.

3. These fixes must be **general**, not specific to this episode. They
   must work for any future script/topic (psychology, history, other
   countries/eras). Do not hardcode anything about sleep, dreams or
   memory orbs.

## What to change

### A. Code validator entity matching

- An unselected entity counts as "mentioned" only when the content
  actually describes it: match on the entity's distinctive description
  (e.g. its fixed design phrase or multiple distinctive terms together),
  not on a single generic word.
- Maintain a stopword/generic-word list for matching (words like memory,
  light, golden, small, old, young, man, woman, person, viewer, character,
  scene, world, etc. must never trigger a match on their own).
- Character matching must not trigger on generic references to a person;
  it requires the character's distinctive description/marker or name used
  as that character.
- True positives must still be caught: if content genuinely describes an
  unselected prop/character, it is still flagged.

### B. Gemini second check for ambiguous beats

- When the code validator is unsure (weak/partial match), do not flag
  immediately. Collect all ambiguous beats and ask Gemini in **one**
  batched call: for each, "Does this scene description actually depict
  <entity description>? Answer yes or no per item." Structured output.
- Use the existing LLM plumbing (`app/llm.py`) and a cheap/fast model
  configuration if available. Keep the checker behind a small function so
  the model/provider can be changed later without touching callers.
- Only flag beats Gemini confirms. If the Gemini check fails (network,
  parse error, stub mode), fall back to flagging with the existing review
  message — generation must never block or crash because of the check.
- In stub/offline mode, skip the Gemini check entirely (code result
  stands) so tests stay offline.
- Log/count these checks the same way other LLM calls are accounted.

### C. Metaphor style guardrails

- In the Gemini instructions for beat content, metaphor shots must be
  described inside the approved style: simple glowing orbs / thought
  bubble / emotion marks on a deep, calm background, few elements,
  uncluttered, storybook colours from the episode palette.
- Explicitly forbid in metaphor content: cosmic/nebula/space imagery,
  photorealistic or intricate neural/brain anatomy, magenta/cyan neon
  palettes (unless the episode palette itself specifies them), dense
  detail, many small objects.
- Add a code-side guard: if metaphor content contains banned style words
  (cosmic, nebula, photorealistic, intricate neural, magenta, cyan,
  galaxy, universe, ...), treat it like other validation failures — feed
  back on live retry, or flag for review with a clear message. Keep the
  banned list in one place and easy to extend.
- Metaphor prompt assembly: include a short simplicity sentence such as
  "Simple and uncluttered, only a few glowing elements on a deep calm
  background." (wording may be adjusted, meaning must stay).

## Scope

- Validator, beat-content generation instructions, metaphor assembly and
  tests. Do not change the locked header, Visual Bible schema/approval
  flow, voice, assemble or overlay.
- No training, no new external services. Gemini via existing plumbing
  only.

## Acceptance criteria

1. Regression tests reproduce the reported false positives (content
   containing generic words like "memory"/"light" without depicting the
   unselected prop/character → no flag), using at least two different
   topics (e.g. a sleep/dream case and a history/palace case) to prove
   generality.
2. True-positive tests: content genuinely describing an unselected
   prop/character is still flagged.
3. Ambiguous beats trigger exactly one batched Gemini check call (test
   with a fake/stub adapter); confirmed → flagged, denied → not flagged,
   check failure → flagged with existing message, generation continues.
4. Metaphor content with banned cosmic/photoreal language is rejected/
   flagged (test); clean metaphor content passes.
5. Existing test suite passes.
6. Final summary includes: how matching now decides, when the Gemini
   check runs and what it costs per episode (calls), and 2 example
   metaphor prompts (different topics) showing the guardrails.

## When done

Commit and push. Final summary: files changed, test results, and the
items in criterion 6.
