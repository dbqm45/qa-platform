# Changelog

Every release of DI Quality (qa-platform): the tag `vX.Y.Z` and its GitHub Release carry the entry below. From 0.2.0
on, the Release workflow writes the entries from the Conventional Commits since the previous tag (`RELEASING.md`).

## [0.3.5] - 2027-01-01

### Fixed

- **contract:** pin the suite contract 0.48.0 (#33)

## [0.3.4] - 2026-12-31

### Added

- **quality:** mark known flaky failures in tests.completed (#31)

## [0.3.3] - 2026-12-27

### Added

- **assist:** ask the organization's gateway by default in new drafts (#29)

## [0.3.2] - 2026-12-26

### Fixed

- **assist:** let counted attempts and named people give cases (#27)

## [0.3.1] - 2026-12-26

### Fixed

- **assist:** tell the model that no case is a correct answer (#26)

## [0.3.0] - 2026-12-25

### Breaking

- **cli:** stop sending the organization to DI Quality in a header (#24)

## [0.2.12] - 2026-12-24

### Fixed

- **assist:** send the gateway key only to its own organization (#23)

## [0.2.11] - 2026-12-24

### Added

- **cli:** sign in to one organization with qa login --organization (#22)

## [0.2.10] - 2026-12-18

### Added

- **cli:** ask the organization's model gateway in --assist (#21)

## [0.2.9] - 2026-12-14

### Added

- **cli:** propose negative and edge cases with --assist (#19)

## [0.2.8] - 2026-12-14

### Added

- **cli:** keep a drafted scenario file in step with its story (#18)

## [0.2.7] - 2026-12-14

### Fixed

- **ci:** cache the qa-test action on the platform's uv.lock (#17)

## [0.2.6] - 2026-12-14

### Added

- **cli:** draft scenarios from a story's acceptance criteria (#16)

## [0.2.5] - 2026-12-14

### Added

- **cli:** upload runs in the name of the person signed in with qa login (#15)

## [0.2.4] - 2026-12-14

### Added

- **cli:** link the run's DI Quality page as the pdi report_url (#14)

## [0.2.3] - 2026-12-14

### Added

- **cli:** upload runs to DI Quality with a project upload token (#13)

## [0.2.2] - 2026-12-14

### Added

- **cli:** read stories and acceptance criteria from DI Definition (#11)

## [0.2.1] - 2026-12-14

### Added

- **cli:** write JUnit XML and take items from scenario tags (#10)

## [0.2.0] - 2026-12-14

The first tagged release: everything built up to now.

### Added

- **cli:** Gherkin scenarios compiled into test specifications and run in a browser (Playwright) or against JSON APIs
  (HTTPX), in FE, BE and FULL modes, with evidence, an execution log, history in SQLite and an HTML report
  (`qa init`, `qa project`, `qa scenario validate|compile`, `qa test`, `qa execution list|show|compare`, `qa rerun`)
- **cli:** contract mode (`--mode contract`, responses checked against OpenAPI), mocked services (`--mock`),
  protected environments, a host allowlist, unique test data, setup and cleanup requests
- **ci:** a versioned JSON summary (`qa test --json`, `qa summary`) and the `qa-test` GitHub Action for test projects
- **cli:** every result sent to pdi (DI Decision) as the suite contract event `tests.completed`
- **cli:** `qa login`, `qa whoami` and `qa logout` through the suite's identity service; a result names who started it
  (`started_by`)
- **report:** `report.html` in the suite's look, still one file with nothing loaded from the network
- **contract:** the suite contract pinned at 0.38.0
