# CI/CD

Tests of a qa-platform project run in a pipeline the same way as locally:
`qa test` per scenario file with `--json`, then `qa summary` for one
overview. For GitHub Actions the repository provides a ready action.

## GitHub Actions

Copy [`examples/ci/qa.yml`](../examples/ci/qa.yml) to `.github/workflows/qa.yml`
in the repository of your test project (the one with `qa.yaml`):

```yaml
- uses: actions/checkout@v5
- uses: dbqm45/qa-platform/.github/actions/qa-test@v0.2.0   # a release tag (RELEASING.md)
  with:
    environment: staging
  env:
    SHOP_PASSWORD: ${{ secrets.SHOP_PASSWORD }}
```

The action:

1. installs the platform with the exact dependency versions of its
   `uv.lock` (as tested by the platform's own CI) and, unless
   `browser: "false"`, Chromium;
2. runs `qa init` (a fresh checkout has no `.qa/`; nothing existing is
   changed), then `qa test --json --junit` for every matching scenario file; one
   file that fails does not stop the others;
3. writes the Markdown overview to the job summary and the plain overview to
   the log;
4. uploads `.qa/executions` (results, HTML reports, evidence, logs), the
   JSON summaries and the [JUnit XML](execution.md#junit-xml) reports
   (`build/qa-junit/`) as an artifact, also when tests failed;
5. fails the job unless every scenario file was executed and passed.

| Input | Default | Meaning |
|-------|---------|---------|
| `project` | `.` | directory with `qa.yaml` |
| `scenarios` | `scenarios/**/*.feature` | files relative to the project; bash globs, several separated by spaces (no `{a,b}`) |
| `environment` | `default_environment` | target environment |
| `args` | | more `qa test` arguments, e.g. `--mode contract --mock api` |
| `browser` | `true` | install Chromium |
| `artifact-name` | `qa-results` | name of the uploaded artifact; use different names when the action runs twice in a job |

Outputs: `ok` is `"true"` if everything passed; `junit` is the directory of the
JUnit XML reports, one per scenario file, for a test report step or for
DI Definition's "Acceptance criteria ↔ tests" card.

- **Secrets** go into the `env:` of the step, from GitHub secrets, and are
  referenced as `${NAME}` in `qa.yaml` and scenarios; the platform masks them
  in every report ([secrets.md](secrets.md)).
- A scenario file that cannot run at all (e.g. an unknown environment) has
  no summary; the action reports it as an error with the file name.
- Pin the action to a commit SHA or a tag rather than `main`, so the platform
  version only changes when you decide; [fingerprints](execution.md#fingerprints)
  record the versions used in every execution.
- The platform's own CI runs this action against the Example Shop
  (`examples/`) on every push, including a contract-mode run, so the action
  and the example workflow are known to work.

### Sending results to pdi

To show the results at the change's gate in pdi, give the step the two
variables from [configuration.md](configuration.md#sending-results-to-pdi) and
say which change and commit of the application were tested:

```yaml
- uses: dbqm45/qa-platform/.github/actions/qa-test@v0.2.0   # a release tag (RELEASING.md)
  with:
    environment: qa
    # the application's repository and the commit deployed to qa
    args: --repo acme/shop --commit ${{ env.APP_SHA }} --change CHG-12
  env:
    QA_PDI_EVENTS_URL: ${{ vars.QA_PDI_EVENTS_URL }}
    QA_PDI_SIGNING_SECRET: ${{ secrets.QA_PDI_SIGNING_SECRET }}
```

Each `qa test` sends one `tests.completed` per executed specification. When
the application's repository is checked out next to the tests and listed in
`qa.yaml` with its `url` and `path`, `--repo` and `--commit` can be left out:
the commit recorded in the fingerprint is used. Sending never fails the job;
look for `pdi: ... not sent` in the log. To retry later, or to send from a
separate step, run `qa execution publish <id>` (exit code `1` if it was not
sent). Keep the secret in GitHub secrets; it is never printed. CI does not
sign in (`qa login` is for people): its events carry no `started_by`.

### Uploading runs to DI Quality

To keep the runs and their reports in DI Quality, create an upload token on the
project's page there and give the action its two inputs:

```yaml
- uses: dbqm45/qa-platform/.github/actions/qa-test@v0.2.3   # quality-* inputs since 0.2.3
  with:
    environment: qa
    args: --repo acme/shop --commit ${{ env.APP_SHA }} --change CHG-12
    quality-url: ${{ vars.QA_QUALITY_URL }}
    quality-token: ${{ secrets.QA_QUALITY_TOKEN }}
```

The inputs set `QA_QUALITY_URL` and `QA_QUALITY_TOKEN` for the run
([configuration.md](configuration.md#uploading-runs-to-di-quality)); left
empty, the job's own environment is used. CI always needs the token: `qa login`
is for people on their own computers, so without a token the log says
`quality: ... not uploaded: sign in with qa login, or set QA_QUALITY_TOKEN`. Each `qa test` uploads one run per
executed specification with its report and JUnit XML, and prints the run's
page. With pdi configured as well, the upload goes first and the
`tests.completed` event links that page as its `report_url`, so the result at
the change's gate in DI Decision opens the run in DI Quality (since 0.2.4).
Uploading never fails the job; look for `quality: ... not uploaded` in the
log and upload again with `qa execution upload <id>`. Keep the token in GitHub
secrets; it is never printed.

## Other CI systems

The same steps with the CLI, here for any shell-based pipeline:

```bash
qa init .   # a fresh checkout has no .qa/; this only adds what is missing
status=0
for file in scenarios/*.feature; do
  name="$(basename "$file" .feature)"
  qa test --scenario "$file" --environment staging --json "build/qa/$name.json" --junit "build/qa-junit/$name.xml" || status=1
done
qa summary build/qa/*.json --markdown > qa-summary.md
qa summary build/qa/*.json || status=1
exit $status
```

With `QA_PDI_EVENTS_URL` and `QA_PDI_SIGNING_SECRET` in the pipeline's
environment, the same `qa test` calls also send each result to pdi
([configuration.md](configuration.md#sending-results-to-pdi)), and with
`QA_QUALITY_URL` and `QA_QUALITY_TOKEN` they upload each run to DI Quality
([configuration.md](configuration.md#uploading-runs-to-di-quality)).

Keep `.qa/executions/` as the pipeline's artifacts.

## `qa summary`

```bash
qa summary build/qa/*.json [--markdown]
```

reads the [JSON summaries](execution.md#json-summary-for-ci) of `qa test` or
`qa rerun` and prints one overview: one line per scenario file, every
failure with test case, step, classification and message, and the reports
of what did not pass. Exit code `0` only if every run passed; a file that
is missing or not a summary is an error (`1`).

```
OK    scenarios/api.feature on staging: 4 passed
FAIL  scenarios/login.feature on staging: 2 passed, 1 failed
      login.successful-login, step 7: application_bug: the page does not show 'Welcome, Bob' (page: https://staging.example.com/dashboard)

2 scenario files: 6 passed, 1 failed -- NOT all passed
```
