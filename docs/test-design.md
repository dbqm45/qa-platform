# Test design

How scenarios are designed from a story's acceptance criteria, by a person or by
`qa scenario draft` ([scenarios.md](scenarios.md#drafting-scenarios-from-a-story)).
The plan behind it, in Polish: [plan-scenario-draft.pl.md](plan-scenario-draft.pl.md).

## Rules

- **The requirement is the oracle.** A scenario checks what the story's
  criterion says, never what the application does today or what its code
  suggests. When the two differ, the scenario fails and someone decides which
  one is wrong.
- **One scenario, one criterion or one behaviour.** Usually 2–7 steps. A
  scenario that checks several criteria tags each of them, but prefer one each.
- **Every criterion has at least one positive scenario** (`@pos`). Negative
  (`@neg`) and edge (`@edge`) scenarios only where the criterion's text gives a
  reason for them, a few per criterion at most. `qa scenario draft --assist`
  asks Claude for them under the same rule: each case quotes its criterion
  word for word, or it is rejected.
- **Exact words.** Labels, button names and messages come from the story or the
  project's design, as the user sees them; addresses and HTTP codes from the
  API contract. qa's locators are exact (`role:button=Save`, `label:Email`), so
  a guessed text fails instead of passing by accident.
- **Wait for a state, never for a time.** Steps wait until something is shown,
  hidden or answered, up to the environment's timeout.
- **Trace every scenario.** `@KEY:AC-n` on the scenario, `KEY/AC-n` in its name
  and the criterion's text in a comment above it, so a reviewer sees what it
  checks and where it came from.

## Automate it?

| Answer | When |
|--------|------|
| yes | repeatable and cheap, with a result in text, state, an address or an HTTP code |
| no | appearance, wording quality, anything that needs a person's judgement; test it by hand |
| later | a system it needs is not available yet, or the criterion is unclear; ask about it first |

`qa scenario draft` asks this per criterion (gate 1) and names the criteria
left out in the file's header, so they are not forgotten.

## Finishing a draft

1. Rewrite each step under a `# TODO` comment with the steps in
   [steps.md](steps.md), and remove the comment.
2. Add what the criterion implies but does not say: opening the page, signing
   in, the data the scenario needs (`${UNIQUE}` keeps it apart from other runs).
3. Keep the tags, the name's `KEY/AC-n` and the criterion's comment: the sync
   (`qa scenario draft KEY` again) reads them to tell what changed in the story.
4. `qa scenario compile` shows every scenario as ready; then `qa test`.
