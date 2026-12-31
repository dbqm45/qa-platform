# Scenarios

Scenarios are written in [Gherkin](https://cucumber.io/docs/gherkin/reference/)
in `.feature` files under the project's `scenario_dir`. Any Gherkin language
can be used (`# language: pl`).

## Supported constructs

Feature, Rule, Background, Scenario / Example, Scenario Outline / Template,
Examples, Given / When / Then / And / But / `*`, tags, descriptions,
data tables and doc strings.

## Validating

```bash
qa scenario validate [-c qa.yaml]
```

Finds all `.feature` files under `scenario_dir` (relative to `qa.yaml`),
parses and validates them, and prints one line per finding followed by a summary:

```
<path>:<line>[:<column>]: <error|warning> [<code>] <message>
```

Exits with `1` if there is at least one error, otherwise `0`.

## Validation rules

Every scenario file is validated before compilation. Errors block compilation;
warnings do not. Each finding reports `path:line[:column]`, a severity and a
stable code.

| Code | Severity | Meaning |
|------|----------|---------|
| `discovery` | error | The scenario directory is missing, or a file cannot be read, is not UTF-8 or is larger than 1 MB. |
| `discovery.no-files` | warning | No `.feature` files were found. |
| `syntax` | error | Invalid Gherkin syntax. |
| `document.no-feature` | error | The file contains no `Feature`. |
| `feature.missing-name` | error | `Feature:` has no name. |
| `feature.no-scenarios` | warning | The feature has no scenarios. |
| `tag.invalid` | error | A tag contains characters other than letters, digits, `.`, `:`, `-`, `_` (or is longer than 100 characters). |
| `scenario.missing-name` | error | A scenario has no name. |
| `scenario.duplicate-name` | error | Two scenarios in one file have the same name (also across Rules). |
| `scenario.no-steps` | error | A scenario has no steps of its own (Background alone is not enough). |
| `step.empty` | error | A step has no text. This includes a bare keyword such as `Given` on its own line, which Gherkin would otherwise silently treat as description text. |
| `step.ambiguous-kind` | error | The first step (including Background) starts with `And`, `But` or `*`, so it is unclear whether it is a precondition, an action or an expectation. |
| `outline.no-examples` | error | A Scenario Outline has no `Examples`. |
| `examples.no-table` | error | `Examples:` has no table. |
| `examples.no-rows` | error | The Examples table has a header but no data rows. |
| `examples.empty-column` | error | A column header is empty. |
| `examples.duplicate-column` | error | A column header appears twice. |
| `examples.missing-column` | error | A `<placeholder>` used in the scenario name, steps, data tables or doc strings has no column in an Examples table. Checked for every Examples table separately. |
| `examples.unused-column` | warning | A column is not used by any placeholder. |

Notes:

- Placeholders in Background steps are not substituted by Gherkin, so they do
  not count as using a column.
- A `Scenario` with `Examples` is validated like a Scenario Outline.

## Change detection

Every parsed scenario has a `content_hash` (sha256) of its meaningful content:
name, keyword, tags, Rule, Background and own steps (keyword, text, data
table, doc string) and Examples. Line numbers, indentation and descriptions are
not included, so moving a scenario or editing another scenario in the same
file does not change its hash. The file itself has a separate hash of its raw
bytes.

## From scenario to Test Specification

Each valid scenario becomes one Test Specification (see
[`examples/specifications/login.spec.json`](../examples/specifications/login.spec.json)):

| Scenario | Specification |
|----------|---------------|
| file path (relative to `scenario_dir`) + scenario name | `id`, e.g. `scenarios/auth/login.feature` + "Successful login" → `auth.login.successful-login` |
| Given / When / Then | step `kind`: `precondition` / `action` / `expectation` |
| And / But / `*` | the kind of the previous step |
| Background | first steps of every test case (placeholders are not substituted) |
| Scenario | one test case with the specification's id |
| Scenario Outline | one test case per Examples row: `<id>:1`, `<id>:2`, … with `<placeholders>` replaced in the name, steps, tables and doc strings; the row is kept as `parameters` |
| Feature, Rule and scenario tags | `metadata.tags` (in that order, duplicates removed) |
| scenario description | `metadata.description` |
| scenario content hash | `source.content_hash` |

Id rules: words are lowercased, accents are removed (`Łódź` → `lodz`) and
everything else becomes `-`. If two scenarios in a file produce the same id,
the later ones get `-2`, `-3`, …; a name without usable characters becomes
`scenario-<line>`. Repeated test case names within an outline get ` #<n>`.

Known limitation: tags on an `Examples` section are not carried into the
specification.

## Stories and acceptance criteria

Tags say which story and which of its acceptance criteria a scenario covers
(a tag cannot hold `/`):

```gherkin
@PAY-124
Feature: PAY-124 Retry payment

  # AC-2: Given a failed card payment, when the user taps Retry, then the payment is sent again
  @PAY-124:AC-2
  Scenario: PAY-124/AC-2 Retry sends the payment again
    Given the user opens "/checkout/failed"
    When the user clicks "role:button=Retry"
    Then the page shows "Payment sent"
```

- `@KEY` (`[A-Z][A-Z0-9]+-n`) names a story or task; `@KEY:AC-n` one of its
  acceptance criteria. Any other tag is left alone. Feature and Rule tags apply
  to every scenario under them.
- `qa story show KEY` prints a story's criteria with their ids, read from DI
  Definition ([configuration.md](configuration.md#reading-stories-from-di-definition));
  `qa scenario draft KEY` writes scenarios from them
  ([below](#drafting-scenarios-from-a-story)).
- The story keys become the `items` of the result sent to pdi when `--item` is
  not given ([configuration.md](configuration.md#sending-results-to-pdi)).
- A regression test for a production incident takes the incident's key the
  same way (`@INC-7`). Once a passed result naming `INC-7` reaches pdi, DI
  Decision counts the incident as covered by a regression test; a failed run
  does not, as the event does not say which scenario failed.
- In the [JUnit XML](execution.md#junit-xml) report each test case names its
  criteria as `KEY/AC-n`, which is how DI Definition links a test to a
  criterion; writing `KEY/AC-n` in the scenario's name as well keeps the link
  readable in any tool.
- The execution keeps the tags in `results.json`, so `qa rerun` and
  `qa execution publish` use them too.

## Drafting scenarios from a story

`qa scenario draft KEY` writes a first version of `scenarios/KEY.feature` from
a story's acceptance criteria, read from DI Definition like `qa story show`
(or a saved answer with `--file`). No LLM is involved: the requirement is the
oracle, never the application's current behaviour. The rules it follows are in
[test-design.md](test-design.md).

```bash
QA_DEFINITION_URL=https://definition.example.com qa scenario draft PAY-125
```

1. A story DI Definition calls *not ready* is refused, with its reasons;
   `--force` drafts it anyway and the file says so in a comment.
2. Each criterion with an `AC-n` id gives one positive scenario, tagged
   `@KEY:AC-n @pos` and named `KEY/AC-n …`. Criteria without ids are listed as
   a warning: number them in DI Definition first.
3. **Gate 1**: a table of the drafts, then one question per criterion:
   automate it now (`y`), not at all (`n`, e.g. appearance or a person's
   judgement) or later (`l`). Criteria left out are named in the file's header.
4. Given / When / Then sentences become steps. A sentence that matches exactly
   one step of the [dictionary](steps.md) (also with its first letter in lower
   case or typographic quotes made straight) is a ready step; any other stays
   as written under a `# TODO` comment, so `qa scenario compile` shows the
   scenario as **blocked**, never green. A criterion without a result (free
   text) gets one placeholder step.
5. The draft is checked before it is written: it parses and validates, every
   criterion drafted has exactly one scenario, no two scenarios share a name,
   no tag names another story.
6. **Gate 2** shows only the scenarios with steps to write, then asks before
   writing.
7. An existing file is not drafted again but kept in step with the story
   (below); `--overwrite` drafts it again from scratch, after showing the
   difference, and its own edits are lost.

`--yes` answers both gates with yes (scripts, CI); `--output FILE` writes
elsewhere; `--config` names the project's `qa.yaml`. Every value from the story
is written on one line, so a title or a criterion cannot add lines of its own.

```gherkin
# Drafted by `qa scenario draft PAY-125` from DI Definition (https://jira.example.com/browse/PAY-125).
# Steps under a TODO comment are not qa steps yet: their scenarios compile as blocked.
# Not automated (later): AC-2: While retrying, the Retry button is disabled
@PAY-125
Feature: PAY-125 Retry payment

  # AC-1: Given a failed payment, when the user taps Retry, then the payment is sent again.
  @PAY-125:AC-1 @pos
  Scenario: PAY-125/AC-1 the payment is sent again
    # TODO: not a qa step yet; rewrite it with the steps in docs/steps.md
    Given a failed payment
    # TODO: not a qa step yet; rewrite it with the steps in docs/steps.md
    When the user taps Retry
    # TODO: not a qa step yet; rewrite it with the steps in docs/steps.md
    Then the payment is sent again
```

Rewrite the TODO steps with the dictionary (`Given the user opens "/checkout/failed"`,
`When the user clicks "role:button=Retry"`, `Then the page shows "Payment sent"`),
remove their comments and run `qa scenario compile`.

### Keeping a file in step with the story

Run `qa scenario draft KEY` again after the story changed in DI Definition. For
an existing file it compares each scenario tagged `@KEY:AC-n` with the story
by the criterion's text in the `# AC-n: …` comment above it (never by its
steps), and proposes one change per line of a table:

| Change | When | What happens to the file |
|--------|------|--------------------------|
| keep | the criterion still says what the comment says | nothing (not listed) |
| renumber | the same text has another id now | tag, the name's `KEY/AC-n` and the comment follow it |
| review | the criterion with that id says something else | the comment gets the new text and a `# REVIEW (date)` line with the old one; steps stay |
| obsolete | the criterion is gone | tag `@obsolete` and a dated `# OBSOLETE` comment; the scenario still runs |
| delete | a scenario tagged `@obsolete` by an earlier sync | the scenario is deleted |
| add | a criterion without a scenario | gate 1: a drafted scenario at the end, or a `# Not automated` note |

Each change is asked for (`--yes` accepts them all); then the file is checked
as a draft is, the difference is shown and the file is written after one more
question. Anything else in the file stays as it is: steps rewritten by hand,
scenarios without an `@KEY:AC-n` tag, other tags and comments. A scenario
tagged with a criterion but without its `# AC-n:` comment is marked for review
once, and gets the comment. The header's `# Not automated` notes follow their
criteria the same way: renumbered, updated, or removed with them.

After a review, check the scenario's steps against the new criterion and delete
the `# REVIEW` lines; until then the sync lists the scenario as *still to
review*. A scenario goes in two runs: tagged `@obsolete` first, so the change
is seen in a pull request, and deleted by the next sync.

### Negative and edge cases with `--assist`

`--assist` also asks Claude, through the Anthropic API, for negative and edge
cases of the criteria chosen at gate 1. Without `--assist` the criteria go to a
model only when the organization named its own model gateway in the suite
([below](#asked-by-default-with-the-organizations-gateway)); otherwise nothing
leaves the machine but the request to DI Definition.

```bash
uv tool install 'qa-platform[assist]'   # the Anthropic SDK, only for --assist
ant auth login                          # or set ANTHROPIC_API_KEY
qa scenario draft PAY-125 --assist [--pages pages.yaml]
```

- The model is sent only the chosen criteria (id and text), the story's key
  and title, qa's step dictionary and, with `--pages FILE`, a map of the pages
  (addresses, labels; at most 64 KB) so steps can use exact words. Nothing
  else from the project.
- Its answer must be JSON in a fixed shape (criterion, `neg` or `edge`, name,
  quote, steps). Anything else stops the command with an error, and nothing
  is written.
- Each case is checked before you see it, and rejected (with the reason
  printed) when its quote is not word for word in its criterion, its criterion
  was not asked about, it has no `Then` step, it starts with `And`, its name
  is taken, or its criterion already has three cases.
- Steps go through the dictionary like a draft's: those that match are ready,
  the rest stay under a `# TODO` comment.
- Each case that holds is shown with its quote and asked for (`--yes` keeps
  them all). Kept cases follow their criterion's positive scenario, tagged
  `@KEY:AC-n @neg` or `@edge`, with the criterion's comment and the quote:

```gherkin
  # AC-2: While retrying, the Retry button is disabled
  # Proposed by --assist from: "the Retry button is disabled"
  @PAY-125:AC-2 @neg
  Scenario: PAY-125/AC-2 Retry is disabled while a retry runs
```

The model is Claude Opus 5.5 (`claude-opus-5-5`, high effort); set
`QA_ASSIST_MODEL` for another. A request it declines is retried on the API's
default fallback model in the same call. If it is declined again, or the API
fails, the command stops and writes nothing. `--assist` drafts a new file;
for an existing one, use `--overwrite`. A synchronisation keeps the kept
cases like any other scenario of their criterion. Check a case like a draft:
the requirement, not the model, is the oracle.

#### The organization's model gateway

An organization of the suite may name its own model gateway in DI Identity
(the address, how it authenticates, its protocol and default model; never a
key). Then `--assist` asks that gateway and not Anthropic. `qa` learns it from
DI Quality, with the credential it uploads runs with:

```bash
export QA_QUALITY_URL=https://quality.example.com
qa login --organization acme            # or QA_QUALITY_TOKEN=dqu_… in CI
qa scenario draft PAY-125 --assist
```

- Without `QA_QUALITY_URL`, nothing changes: `--assist` asks Anthropic.
- With it, `qa` asks DI Quality (`GET /api/v1/model`) first. A gateway that
  takes the suite's tokens gets a short-lived token DI Quality hands out, asked
  for that organization alone; one with its own key gets `QA_AI_GATEWAY_KEY`,
  but only when the key can be that organization's: `QA_AI_GATEWAY_KEY_ORGANIZATION`
  names it, or the credential is of one organization (an upload token, or a
  `qa login` whose token names one). A person in several organizations without
  it gets a stop, never the key at another company's gateway. An Anthropic-protocol gateway is
  asked with the same SDK, an OpenAI-protocol one through chat completions
  with the same JSON shape (`response_format`). Neither gets
  `ANTHROPIC_API_KEY`.
- The model is the connection's default model; `QA_ASSIST_MODEL` names
  another the gateway serves. The request carries the answer's shape only,
  not Anthropic's effort or fallback model, which a gateway may not know.
- When the organization has no gateway (DI Quality answers 404), `--assist`
  asks Anthropic as above and says so.
- When the organization's choice cannot be read (not signed in, DI Quality or
  DI Identity unreachable, a connection without a protocol or model yet),
  `--assist` stops and writes nothing: the story never goes where the
  organization did not choose.
- The story goes from `qa` to the gateway; DI Quality sees only who asked.

#### Asked by default with the organization's gateway

When the organization has a gateway, a new draft asks it without `--assist`
([plan-assist-default.pl.md](plan-assist-default.pl.md)): the organization has
already chosen where its stories may go. The line before the request says so
(`on with your organization's gateway; --no-assist skips it`), and every case is
asked for as with `--assist`.

- Only the gateway: without `QA_QUALITY_URL`, or when the organization has no
  gateway (404), nothing is asked and the draft is as before. The default never
  asks Anthropic directly; that takes `--assist`.
- Never with `--yes` (no person would see the cases), never for an existing
  file (a synchronisation), and not with `--no-assist` or `assist: off` in
  `qa.yaml` ([configuration.md](configuration.md#field-reference)).
- When it cannot ask (not signed in, DI Quality or the gateway failing, an
  Anthropic-protocol gateway without the `assist` extra, an answer that is not
  in the shape), it prints `--assist skipped: <reason>` and drafts the positive
  scenarios only. With `--assist` the same problem stops the command.
- `--pages` still needs `--assist`.


[`evals/assist/`](../evals/assist/README.md): 24 stories with the negative and
edge cases a tester expects from their criteria, and 6 controls where the
right answer is none. `tools/assist_eval.py` drafts them as `--assist --yes`
would and reports how many expected cases were found, how many kept cases were
invented and how many controls stayed clean.

## Compiling

```bash
qa scenario compile [-c qa.yaml]
```

Validates, converts and resolves every scenario, then writes one file per
specification to `.qa/specifications/<id>.json` (stale files from removed
scenarios are deleted). Each file holds the specification together with its
compilation status:

| Status | Meaning | Executable |
|--------|---------|------------|
| `ready` | every step is resolved and every test case has an expectation | yes |
| `needs_review` | every step is resolved, but a test case has no expectation step, so it would pass without checking anything | no |
| `blocked` | a step cannot be resolved (unknown, ambiguous or of the wrong kind) | no |
| `unsupported` | a required capability is not provided by any adapter (checked once adapters exist) | no |

A file with validation errors is reported as `BLOCKED` as a whole and produces
no specifications; fix it with the help of `qa scenario validate`.

```
BLOCKED      login.successful-login  (scenarios/login.feature:7)
  1 step(s) cannot be resolved
  line 8: action 'the user signs in as "alice"': no step definition matches this text
READY        checkout.pay-by-card  (scenarios/checkout.feature:3)

Compiled 2 specifications from 2 files: 1 ready, 0 needs review, 1 blocked, 0 unsupported
```

Exit code `1` if any file has errors or any specification is `blocked`.
Recompiling unchanged scenarios produces byte-identical files.
