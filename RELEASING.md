# Versions and releases

DI Quality (qa-platform) has one [SemVer 2.0.0](https://semver.org/) version in `pyproject.toml`
(and the project's entry in `uv.lock`), shown by `qa --version`. A release is the tag `vX.Y.Z`
with a GitHub Release whose text is the `CHANGELOG.md` entry. It works like the suite's other
products (DI Release, DI Channels, DI Identity).

## Commits: Conventional Commits

The PR title becomes the commit on `main` (squash merge) and decides the next version.

| Type | When | Version (from 1.0.0) | Version in 0.y.z |
|---|---|---|---|
| `feat` | a new feature | MINOR | PATCH |
| `fix`, `perf` | a fix, a speed-up | PATCH | PATCH |
| `refactor`, `test`, `docs`, `style`, `build`, `ci`, `chore`, `revert` | nothing a user sees | none | none |
| `!` after the type, or a `BREAKING CHANGE:` footer | a backward-incompatible change | MAJOR | MINOR |

Format: `<type>(<scope>)!: <description>`, in English, imperative, no trailing period, at most 72
characters, the scope one lowercase word (`cli`, `report`, `contract`, `deps`, ...). The `PR title`
workflow refuses any other title; `python3 tools/release.py lint "feat(cli): ..."` checks one
locally, and `python3 tools/release.py lint --file .git/COMMIT_EDITMSG` works as a `commit-msg`
hook.

## How a release happens

After every merge to `main` the `Release` workflow (`.github/workflows/release.yml`):

1. computes the version from the commits since the last tag (`tools/release.py prepare --ci`), sets
   it in `pyproject.toml` and `uv.lock`, adds the `CHANGELOG.md` entry and commits
   `chore(release): X.Y.Z`; with no `feat`, `fix`, `perf` or breaking change there is nothing to
   release;
2. runs lint, types and all tests with a real browser on that commit, and checks that
   `qa --version` reports the version;
3. only then creates the tag `vX.Y.Z` and the GitHub Release.

A version in `pyproject.toml` that has no tag yet (the first one, 0.2.0, or a version set by hand
in a `chore(release)` PR) is released as it is.

Test projects pin the `qa-test` action to a tag, e.g.
`dbqm45/qa-platform/.github/actions/qa-test@v0.2.0` (`docs/ci.md`), and the suite's release list
(`suite.yaml` in dbqm45/di-contract) records the version.

## By hand

```bash
python3 tools/release.py prepare --dry-run
```

shows what the next release would be. **1.0.0** is released on purpose
(`python3 tools/release.py prepare 1.0.0` on a branch, then a PR titled `chore(release): 1.0.0`).
A released tag is never moved or reused; never edit a `## [X.Y.Z]` entry of `CHANGELOG.md` outside
a `chore(release)` PR.
