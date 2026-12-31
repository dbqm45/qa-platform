# Configuration (`qa.yaml`)

Each project has one `qa.yaml` at its root. Relative paths in it are relative
to the directory containing the file. A complete example is in
[`examples/qa.yaml`](../examples/qa.yaml).

```yaml
version: 1                      # configuration format version (optional, default 1)

project:
  id: shop                      # required, identifier
  name: Example Shop            # required, 1–200 characters
  scenario_dir: scenarios       # default: scenarios
  default_environment: local    # must name one of `environments`

  repositories:                 # read-only for the platform
    - name: web
      path: ../shop-web         # local checkout, and/or
      url: https://example.com/org/shop-web

  environments:
    - name: local
      base_url: http://localhost:3000     # entry point for browser tests
      services:                           # named service endpoints
        api: http://localhost:8000
      timeout_seconds: 30                 # default 30, max 3600
      variables:                          # plain values for ${NAME} in scenarios
        SHOP_USER: alice
      headers:                            # sent with every API request
        Accept-Language: en
        X-Api-Key: ${SHOP_API_KEY}        # secrets only as references
```

## Adapter settings

Optional, per adapter:

```yaml
adapters:
  playwright:
    browser: chromium          # chromium | firefox | webkit
    headless: true
    executable_path: null      # path to a browser binary; default: the one Playwright installed
    viewport_width: 1280       # 200..7680
    viewport_height: 720       # 200..4320
    locator_strategies: [testid, role, label, text]   # order for plain-text locators; css not allowed
    test_id_attribute: data-testid
    screenshot: on-failure     # off | on-failure | always
    trace: off                 # off | on-failure | always (traces are large)
  httpx:
    service: api               # environment service used as base URL (else base_url)
    verify_tls: true
    follow_redirects: false    # assert redirects explicitly by default
    max_body_bytes: 10000      # body size kept as evidence per request/response
```

Each section is validated by its adapter when an execution starts (unknown
fields are rejected then), not when `qa.yaml` is loaded.

## Field reference

| Field | Type | Default | Notes |
|-------|------|---------|-------|
| `version` | `1` | `1` | Any other value is rejected. |
| `project.id` | identifier | — | Lowercase letter first; then lowercase letters, digits, `-`, `_`; max 64. |
| `project.name` | text | — | Surrounding whitespace is stripped. |
| `project.scenario_dir` | path | `scenarios` | |
| `project.assist` | `auto` / `off` | `auto` | `qa scenario draft` without `--assist`: `auto` asks the organization's model gateway for negative and edge cases when it has one; `off` never does ([scenarios.md](scenarios.md#asked-by-default-with-the-organizations-gateway)). |
| `project.default_environment` | identifier | none | Must match an environment `name`. |
| `project.repositories[].name` | identifier | — | Unique within the project. |
| `project.repositories[].path` | path | none | At least one of `path` / `url` is required. |
| `project.repositories[].url` | http(s) URL | none | |
| `project.environments[].name` | identifier | — | Unique within the project. |
| `project.environments[].base_url` | http(s) URL | none | |
| `project.environments[].services` | map identifier → URL | `{}` | |
| `project.environments[].timeout_seconds` | number | `30` | `0 < value ≤ 3600`. Step timeout. |
| `project.environments[].variables` | map `NAME` → text | `{}` | Plain values for `${NAME}`; names like `*_PASSWORD`, `*_TOKEN`, `*_SECRET`, `*_KEY` are rejected, and so are the built-in `RUN_ID` and `UNIQUE` ([steps.md](steps.md#unique-test-data)). |
| `project.environments[].headers` | map header → text | `{}` | Default API headers; `Authorization`, `X-Api-Key`, `Cookie`, … must contain a `${NAME}` reference. |
| `project.environments[].setup` | list of `METHOD path` | `[]` | Requests sent before every execution, e.g. `POST /reset` ([execution.md](execution.md#setup-and-cleanup-requests)). |
| `project.environments[].cleanup` | list of `METHOD path` | `[]` | Requests sent after every execution, also when it failed. |
| `project.environments[].allowed_hosts` | list of host names | `[]` | Hosts besides those of `base_url` and `services` that tests may contact; `*.example.com` for subdomains, `*` for any ([execution.md](execution.md#allowed-hosts)). |
| `project.environments[].contracts` | map service → OpenAPI file | `{}` | Checked in `--mode contract` ([execution.md](execution.md#contract-mode)). Each key must be a `services` entry. |
| `project.environments[].mocks` | map service → file | `{}` | Mock files that can replace a service with `qa test --mock NAME` ([execution.md](execution.md#mocked-services)). Each key must be a `services` entry. |
| `project.environments[].protected` | bool | `false` | Read-only: tests may not change data here unless `--allow-writes` is given ([execution.md](execution.md#protected-environments)). |

## Validation rules

- **Unknown fields are errors.** A typo such as `enviroments` is reported with
  a suggestion (`did you mean 'environments'?`).
- **Duplicate keys are errors** (plain YAML would silently keep the last one).
- **Only plain YAML is accepted.** Tags that construct Python objects are rejected.
- **All problems are reported at once**, each with its location:

```
Invalid configuration in qa.yaml:
  - project.id: must start with a lowercase letter and contain only lowercase letters, digits, '-' or '_' (max 64 characters) (got 'Shop')
  - project.enviroments: unknown field; did you mean 'environments'?
```

## Credentials

`qa.yaml` must never contain credentials, and the schema enforces it:

- there is no field that can hold a password, token or API key — such keys
  are rejected as unknown fields;
- URLs with embedded credentials (`https://user:token@host`) are rejected,
  and the rejected value is not echoed in the error message.

- sensitive headers (`Authorization`, `X-Api-Key`, `Cookie`, …) must contain a
  `${NAME}` reference, and variables with secret-like names are rejected.

Secrets are referenced as `${NAME}` and come from environment variables; see
[`secrets.md`](secrets.md).

## Sending results to pdi

After `qa test` and `qa rerun`, every finished execution can be sent to pdi
(DI Decision) as the suite contract event `tests.completed`, so the result is
shown next to the change's gate. It is opt-in and configured with environment
variables only, never in `qa.yaml`:

| Variable | Meaning |
|----------|---------|
| `QA_PDI_EVENTS_URL` | Base address of the pdi receiver, e.g. `https://pdi.example.com`. `https://` only; `http://` is accepted for `localhost`, `127.0.0.1` and `::1` (a receiver on this machine). No credentials, query or fragment. |
| `QA_PDI_SIGNING_SECRET` | The secret pdi shares with DI Quality. A secret: never printed, logged or stored. |
| `QA_REPORT_BASE_URL` | Optional, `https://`, for projects without DI Quality: where `.qa/executions` is published; the event then links `<base>/<execution id>/report.html`. When the run was uploaded to [DI Quality](#uploading-runs-to-di-quality), the event links the run's page there instead, and this address is only the fallback for a run that was not uploaded. |

With both of the first two set, `qa test` and `qa rerun` send one event per
executed specification; with neither, nothing is sent and nothing is printed;
with only one, or an invalid address, the problem is printed on stderr and
nothing is sent. `--publish` / `--no-publish` override the default for one
run. Sending never changes the exit code of a test run: a failure is printed
on stderr as `pdi: <execution id> not sent: <reason>`.

```bash
export QA_PDI_EVENTS_URL=https://pdi.example.com
export QA_PDI_SIGNING_SECRET=...   # from your secret store
qa test -s checkout.feature -e qa --change CHG-12 --item TSK-57 --item TSK-58
```

```
pdi: sent tests.completed for 20261201-093000-1a2b3c (failed, acme/shop@4f2c9e1a7b3d; HTTP 202)
```

`qa execution publish <id>` sends a stored execution (again), e.g. when pdi
was unreachable or in a separate CI step; it exits with `1` if the event was
not sent. pdi recognises a repeated event by `execution_id`.

| Option (`qa test`, `qa rerun`, `qa execution publish`) | Event field |
|--------|-------------|
| `--repo OWNER/NAME` | `subject.repo`. Default: the project's only repository in `qa.yaml`, named by its `url` (`https://github.com/owner/name`) or its checkout's `origin` remote. With several repositories it is required. |
| `--commit SHA` | `subject.commit`. Default: the repository's commit recorded in the execution's [fingerprint](execution.md#fingerprints) (`git rev-parse HEAD` of its local `path` at run time). |
| `--app-version TEXT` | `subject.version` |
| `--change CHG-n` | `change`: the change whose gate shows the result |
| `--item KEY` (repeatable) | `items`: tasks and stories the run covers. Default: the story keys of the scenario's `@KEY` and `@KEY:AC-n` tags ([scenarios.md](scenarios.md#stories-and-acceptance-criteria)), without the `--change` key, at most 100; a `pdi: note:` line names them. DI Quality reads the tags itself and gets only the `--item` keys. |

What the event carries, from the execution:

| Field | From |
|-------|------|
| `execution_id` | the execution id |
| `outcome` | `passed` / `failed` from the execution status; `error` for `error` and `cancelled` (no trustworthy result) |
| `counts` | test case results: `total`, `passed`, `failed`, `errored`, `skipped` (= cancelled) |
| `subject.environment` | the target environment |
| `scope` | the mode: `fe`, `be`, `full`; `contract` is sent as `be` |
| `started_at`, `finished_at`, `occurred_at` | the execution's times, UTC |
| `fingerprint` | the execution's fingerprint (`sha256:…`) |
| `failures` | up to 20 test cases that did not pass (and the execution's own failure, if no test case shows it): test case id, classification, message cut to 500 characters; `flaky: true` (contract 0.47.0) on a failed or errored test case that DI Quality, answering the upload in the same run, already knew as flaky (the same steps passed and failed on one commit in one environment); without that answer no failure carries `flaky` |
| `mocked` | services answered from mock files |
| `report_url` | the run's page in DI Quality, when `qa test` / `qa rerun` uploaded it in the same run (the upload goes first); else `<QA_REPORT_BASE_URL>/<execution id>/report.html`; else left out. The contract takes only `https://` (at most 2000 characters): a DI Quality on `http://localhost` is not linked, and a `pdi: note: report_url: …` line says so. `qa execution publish` uploads nothing, so it uses `QA_REPORT_BASE_URL` only. |
| `started_by` | only after [`qa login`](#signing-in-to-the-suite): the signed-in person's name and suite id (`kind: human`), contract 0.35.0 |

Failure messages are the application's text: they are already masked like the
rest of the results ([secrets.md](secrets.md)), and masked once more with the
always-on patterns before sending. Nothing else from the results (steps,
evidence, request bodies) is sent.

**How it is sent.** The event is checked against the pinned suite contract in
`contract/` (`event.schema.json`, version in `tools/contract-pin.json`); an
event that does not match is a bug in qa-platform and is never sent. It is
posted to `<QA_PDI_EVENTS_URL>/events/di-quality` with the headers
`content-type: application/json`, `x-pdi-event: tests.completed`,
`x-pdi-timestamp: <unix seconds>` and
`x-pdi-signature: v1=<hex HMAC-SHA256(secret, "<timestamp>.<body>")>`. A 2xx
answer is done; a network error or a 5xx is retried twice (after 1 and 2
seconds, with a fresh timestamp); any other answer (a 4xx: wrong signature,
rejected event) stops at once and is reported with pdi's reason. Redirects are
not followed.

**The contract copy.** `contract/` is a copy of `contract/` from tag
`contract-v<version>` of dbqm45/di-contract and is never edited here.
`python3 tools/sync_contract.py check` compares it with the tag (CI runs it);
to move to a new contract version change `version` in `tools/contract-pin.json`,
run `python3 tools/sync_contract.py sync` (`--source DIR` for a local copy) and
the tests.

## Uploading runs to DI Quality

After `qa test` and `qa rerun`, every finished execution can be uploaded to
DI Quality, the suite's service for test results and reports, together with
its `report.html` and JUnit XML. It is opt-in and configured with environment
variables only, never in `qa.yaml`:

| Variable | Meaning |
|----------|---------|
| `QA_QUALITY_URL` | Address of DI Quality, e.g. `https://quality.example.com`. `https://` only; `http://` is accepted for `localhost`, `127.0.0.1` and `::1`. No credentials, query or fragment. |
| `QA_QUALITY_TOKEN` | For CI: an upload token of the project (`dqu_…`). An editor or admin of the organization creates it on the project's page in DI Quality, where it is shown once together with both lines. A secret: never printed, logged or stored. Without it, the run goes in the name of the person signed in with [`qa login`](#signing-in-to-the-suite). |
| `QA_QUALITY_ORG` | Optional, with `qa login` only: the organization (its alias in the suite, e.g. `acme`) you must be signed in to. It works only with [`qa login --organization`](#signing-in-to-the-suite): naming another organization than that sign-in's, or set with a sign-in to all your organizations, the run is not sent. It is never sent to DI Quality. |
| `QA_AI_GATEWAY_KEY` | Only for `--assist`, when the organization's model gateway takes its own key (`auth: app_key`) instead of the suite's tokens. A secret: sent only to that gateway, never printed or logged, and only where it can belong: with an upload token, or a `qa login` whose token names one organization; a person in several organizations names the key's organization with `QA_AI_GATEWAY_KEY_ORGANIZATION`. |
| `QA_AI_GATEWAY_KEY_ORGANIZATION` | Optional: the organization (alias) whose gateway `QA_AI_GATEWAY_KEY` is for. The key is then sent only to that organization's gateway; a run in another organization stops without sending it. |

There are two ways to send a run:

- **From your own computer, signed in** (since `qa` 0.2.5): set only
  `QA_QUALITY_URL` and sign in with `qa login`. Each run goes in your name, with
  the session's fresh access token (refreshed before each upload, never
  stored). DI Quality takes it into the project whose id is `project.id` of
  `qa.yaml`, in an organization where you are an editor or admin of DI
  Quality. A sign-in works in one organization (DI Quality 0.2.0): when you
  are an editor or admin in several, DI Quality answers `HTTP 409` and you sign
  in to one of them with `qa login --organization <alias>`. A session from
  `qa` before 0.2.5 asked for no
  organizations: `qa login` again. Needs DI Quality 0.1.5.
- **From CI, with an upload token**: set `QA_QUALITY_URL` and
  `QA_QUALITY_TOKEN` ([ci.md](ci.md)). The project in DI Quality is the token's:
  its identifier must be `project.id` of `qa.yaml`, or DI Quality refuses the
  run. Tokens last 30, 90 or 365 days; an expired or revoked one is refused with
  `HTTP 401` and a new one is made on the project's page. When the token is
  set, it is used even if someone is signed in, and `QA_QUALITY_ORG` is not
  checked.

With `QA_QUALITY_URL` set, `qa test` and `qa rerun` upload one run per executed
specification; without it, nothing is uploaded and nothing is printed; a token
without the address, a token of another form, an invalid address or
organization, or neither a token nor a sign-in is printed on stderr and nothing
is uploaded. `--upload` / `--no-upload` override the default for one run.
Uploading never changes the exit code of a test run: a failure is printed on
stderr as `quality: <execution id> not uploaded: <reason>`, and no token ever
appears in it.

```bash
# On your own computer
export QA_SUITE_ISSUER=https://id.example.com/realms/suite
export QA_QUALITY_URL=https://quality.example.com
qa login
qa test -s checkout.feature -e qa --change CHG-12

# In CI
export QA_QUALITY_URL=https://quality.example.com
export QA_QUALITY_TOKEN=...   # from your secret store
qa test -s checkout.feature -e qa --change CHG-12
```

```
quality: uploaded 20261201-093000-1a2b3c (HTTP 201): https://quality.example.com/o/acme/p/shop/e/20261201-093000-1a2b3c
```

`qa execution upload <id>` uploads a stored execution (again), e.g. when DI
Quality was unreachable, with the token or in your name like `qa test`; it
exits with `1` if the run was not uploaded. A run
uploaded again replaces the stored one (`HTTP 200`, "uploaded again
(replaced)"). A stored execution is uploaded without JUnit XML.

**What is sent.** One `POST <QA_QUALITY_URL>/api/v1/executions` per execution
with `authorization: Bearer <upload token or your access token>` and a JSON
body:

| Field | From |
|-------|------|
| `results` | the execution's `results.json` as stored (already masked, [secrets.md](secrets.md)); DI Quality reads its `schema_version` (1), status, times, counts, tags and fingerprint |
| `report_html` | the execution's `report.html` |
| `junit_xml` | the JUnit XML of this execution, as `--junit` writes it (not for `qa execution upload`) |
| `context.repo`, `context.commit` | as `subject` for pdi: `--repo` / `--commit`, else `qa.yaml`'s repository and the fingerprint. When they cannot be told, they are left out with a `quality: note:` line, never guessed. |
| `context.change`, `context.items` | `--change`, `--item`. The scenario's `@KEY` and `@KEY:AC-n` tags are in `results.json`: DI Quality takes the stories and the acceptance criteria from there. |
| `context.started_by` | only after [`qa login`](#signing-in-to-the-suite): the signed-in person's name (not the suite id) |

A run larger than 20 MB is not sent. A `201` is a new run and a `200` one sent
before; both name the run's page in DI Quality. A network error or a 5xx is
retried twice (after 1 and 2 seconds); a `429` is retried after its
`Retry-After` when that is 10 seconds or less, and otherwise reported with the
wait; any other answer (`401` token or sign-in, `403` no editor or admin role,
`404` no such project in your organizations, `409` the project is in several,
`413` too large, `422` refused run) stops at once and is reported with DI
Quality's reason. Redirects are not followed.

**With pdi too.** When both are configured, each execution is uploaded first
and then sent to pdi, and the event's `report_url` is the run's page from the
upload's answer, so the result at the change's gate opens it in DI Quality
(the report itself is one click further, behind the suite's sign-in). A run
that was not uploaded falls back to `QA_REPORT_BASE_URL`, if set; a page on
`http://` (DI Quality on this machine) is never put in the event, which takes
only `https://`.

## Signing in to the suite

On your own computer `qa login` signs you in to the suite's identity service
(DI Identity), so pdi shows who started a run next to its result at the gate
(`started_by`), and DI Quality takes your runs in your name without an upload
token ([above](#uploading-runs-to-di-quality)). There is no password here: the command shows a code, you
confirm it in any browser (signing in with Google through DI Identity), and
the command waits for it (the OAuth 2.0 device authorization grant, RFC 8628,
with PKCE). It works over SSH too. CI needs none of this: without a session
results are sent as before, without `started_by`.

```bash
qa login --issuer https://id.example.com/realms/suite   # or set QA_SUITE_ISSUER
qa login --organization acme   # for one organization only
qa whoami    # who is signed in; checks the session with the identity service
qa logout    # ends the session there and deletes it here
```

```
Open https://id.example.com/realms/suite/device and enter the code ABCD-EFGH
Waiting for the confirmation (the code is valid for 10 min)...
Signed in as Ola Nowak at https://id.example.com/realms/suite.
```

**One organization.** In several organizations of the suite you work in one at a
time: `qa login --organization <alias>` asks for that one alone
(`openid organization:<alias>`), and your runs, and the model of `--assist`, are
its. `qa login --organization <other>` changes it; `qa login` without the option
asks for all of them again. After the sign-in, and before each run is sent, `qa`
checks that the token gives you a role in DI Quality there and names no other
organization; if not, the sign-in is not kept (the previous one stays), or the
run is not sent, with the reason on stderr.

| Variable | Meaning |
|----------|---------|
| `QA_SUITE_ISSUER` | The suite's issuer, e.g. `https://id.example.com/realms/suite`. `https://` only; `http://` for `localhost`, `127.0.0.1` and `::1`. `qa login --issuer` overrides it. |
| `QA_SUITE_CLIENT_ID` | Optional: the client in DI Identity. Default `di-quality-cli`. |
| `QA_SUITE_SESSION_FILE` | Optional: where the session is kept. Default `$XDG_CONFIG_HOME/qa-platform/session.json` (`~/.config/...`). |

**The session.** The file holds the issuer, the client id, your suite id
(`sub`), your name, the scope asked for (`openid organization:*` since 0.2.5, or
`openid organization:<alias>`: your organizations and roles, which DI Quality needs) and the refresh token;
never an access token. Its directory is created `0700` and
the file `0600`; a session file that other users can read is refused. The
refresh token is never printed. Before a run's results are sent the session is
refreshed: only a session the identity service still accepts gives
`started_by`. An ended one is a note on stderr (`note: started_by left
out: ...`) and never changes the exit code. A sign-in lasts as long as the
suite's SSO session (no offline access); then `qa login` again.

**What is checked.** The issuer's discovery document must name the same
issuer, and every endpoint must be on its host. The ID token comes straight
from the token endpoint over TLS (OpenID Connect Core 3.1.3.7), so its
signature is not checked; its `iss`, `aud`/`azp` (the client), `exp` and
`sub` are. A refresh that answers for another person is refused.

`qa execution publish` and `qa execution upload` send a stored execution
without `started_by`: the person signed in now need not be the one who ran it.

## Reading stories from DI Definition

`qa story show KEY` shows a story the way scenarios are designed from it: its
title, DI Definition's readiness (with the reasons it is not ready) and its
acceptance criteria numbered `AC-1…AC-n`, split into Given / When / Then where
the criterion is written that way. These ids are the ones scenario tags use
(`@PAY-124:AC-2`, [scenarios.md](scenarios.md#stories-and-acceptance-criteria)).
`qa scenario draft KEY` reads the story the same way, with the same variables, and drafts a scenario per
criterion ([scenarios.md](scenarios.md#drafting-scenarios-from-a-story)).

```bash
QA_DEFINITION_URL=https://definition.example.com qa story show PAY-125
```

```
PAY-125  Retry payment  (story, not ready)
https://jira.example.com/browse/PAY-125
  blocking: Idempotency strategy missing

AC-1  gwt
  Given a failed payment
  When the user taps Retry
  Then the payment is sent again

AC-2  free
  While retrying, the Retry button is disabled
```

| Variable | Meaning |
|----------|---------|
| `QA_DEFINITION_URL` | DI Definition's address, without `/api`, e.g. `https://definition.example.com`. `https://` only; `http://` for `localhost`, `127.0.0.1` and `::1`. No credentials, query or fragment. |
| `QA_DEFINITION_TOKEN` | Optional: sent as `Authorization: Bearer` when DI Definition asks for a token (its `CI_READ_TOKEN`, or a machine token). A secret: never printed; a message that would show it shows `********`. |
| `QA_DEFINITION_WORKSPACE` | Optional: a workspace other than the default one (`team-a`); the story is then read from `/api/w/<workspace>/items/<KEY>`. |

The command reads `GET /api/items/<KEY>` once: no redirects are followed, the
answer may take 15 seconds and 5 MB at most, and a refusal names its reason
(`HTTP 401`: the token is missing or not accepted; `HTTP 404: No work item
PAY-999`). Offline, `--file answer.json` reads the same answer saved to a file
(or only its `source` object, which has no readiness). Criteria that come
without `AC-n` ids (an older DI Definition numbered only the criteria of
Jira stories it read itself) are listed on stderr as a warning: no scenario
can name them.

`qa scenario draft KEY --assist` also asks Claude for negative and edge cases
([scenarios.md](scenarios.md#negative-and-edge-cases-with---assist)). It needs
the `assist` extra (`uv tool install 'qa-platform[assist]'`) and Anthropic
credentials: `ant auth login`, or `ANTHROPIC_API_KEY`. `QA_ASSIST_MODEL` names
another model than `claude-opus-5-5`. The criteria are sent to Anthropic only
with `--assist`. With `QA_QUALITY_URL` set, `qa` first asks DI Quality whether
the organization named its own model gateway, and then sends them there
instead (`QA_AI_GATEWAY_KEY` for a gateway with its own key;
[scenarios.md](scenarios.md#the-organizations-model-gateway)). With such a
gateway a new draft asks it also without `--assist`, unless `--yes`,
`--no-assist` or `assist: off` in `qa.yaml`
([scenarios.md](scenarios.md#asked-by-default-with-the-organizations-gateway)).

## Inspecting the configuration

`qa project show [-c PATH]` prints the project, its repositories,
environments (base URL, services, timeout, variable names, headers as
written), the scenario directory with the number of scenario files, and the
available adapters with their capabilities. It shows no secret values:
`${NAME}` references stay unresolved and variable values are left out.

## Editing from the command line

| Command | Effect |
|---------|--------|
| `qa project repo add NAME [--path PATH] [--url URL]` | Appends to `project.repositories`. |
| `qa project env add NAME [--base-url URL] [--service NAME=URL ...] [--timeout S] [--default] [--protected]` | Appends to `project.environments`; `--default` also sets `default_environment`, `--protected` makes it read-only. |

Both accept `-c/--config PATH` (default: `qa.yaml` in the current directory).

- The current file must be valid; otherwise nothing is changed.
- The new entry and the resulting file are validated before anything is written;
  duplicate names are rejected.
- The file is replaced atomically (temporary file + rename), keeping its permissions.
- Comments, key order and quoting are preserved. Values are written exactly as
  typed (no URL normalization). Indentation is normalized to 2 spaces for
  mappings and 4/2 for list items.

## Programmatic use

```python
from pathlib import Path
from qa_core.config import ConfigError, load_config

try:
    config = load_config(Path("qa.yaml"))
except ConfigError as error:
    print(error)  # readable, multi-line message
    error.issues  # list[str], one entry per problem
```
