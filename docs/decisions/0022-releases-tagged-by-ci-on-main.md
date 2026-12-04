---
status: accepted
date: 2026-10-25
decision-makers: maintainers
---

# Releases tagged by CI on main, from the version a pull request writes

## Context and Problem Statement

Releases are built, attested and published by `release.yml` when a tag `vX.Y.Z` arrives
([ADR 0013](0013-signed-releases-with-github-artifact-attestations.md)). The tag was pushed by
the maintainer after the merge of a separate release pull request. Changes are developed and
merged by an agent on the maintainer's behalf, which cannot push tags; the maintainer had to push
each one by hand, a step that is easy to get wrong and that holds every increment up. Every
finished increment is a pre-release (docs/development.md), so there are many. How can the merge
of a pull request release without a manual step, keeping the attested provenance and the
hardware checklist before a release?

## Decision Drivers

* No manual tag, and no maintainer step for pre-releases.
* The provenance stays as strong as before: the release is built by `release.yml` on the tag, and
  the documented `gh attestation verify --signer-workflow … --source-ref refs/tags/vX.Y.Z` holds.
* A tag only for a commit whose CI passed, and only for the right next version.
* The kind of change (major, minor, patch) is declared where it is reviewed: in the diff.
* No new long-lived credential, no new third-party tool, as little new code as possible.
* A release ships the program the hardware checklist ran with.

## Considered Options

* The pull request writes the version; a check on the pull request verifies it; CI on `main` tags
  the merge commit with the workflow's token and starts `release.yml` on the tag
* The same, with the tag made by a dedicated GitHub App, so the tag's push event starts
  `release.yml`
* A release tool (release-please, python-semantic-release, semantic-release, Changesets)
* The version decided at merge time from a label or the title, written by a bot commit
* Building and attesting in the run on `main` instead of on the tag

## Decision Outcome

Chosen option: "the pull request writes the version, CI on main tags it with the workflow's
token", because it needs no credential, no tool and no maintainer step, and the release is built
exactly as before.

* **The pull request** that finishes an increment sets `__version__` and the dated changelog
  section. `tools/release_plan.py check` (CI job *release plan*, `make release-plan`) refuses it
  unless it is the next version: the kind comes from the changelog entries since the last release
  (an entry starting with `**Breaking:**` or a `### Removed` section: major; Added, Changed or
  Deprecated: minor; Fixed or Security only: patch), the stage (`aN`, `bN`, `rcN` or none) from
  the version written, pre-releases count up from 1, and until 1.0.0 is out the next release is
  1.0.0. A release (no stage) needs a release candidate of the same version that ships the same
  program: in `src/`, `deploy/`, `pyproject.toml` and `tools/build_pyz.py` only `__version__` may
  differ.
* **CI on `main`** (job *tag and release*, after every other job passed on the commit): when the
  push changed `__version__`, `tools/release_plan.py tag` checks it again, the job creates the
  annotated tag on the push's last commit through the REST API with the workflow's token
  (`contents: write`) and starts `release.yml` on the tag with `workflow_dispatch`
  (`actions: write`): events of that token start no workflow, except `workflow_dispatch`. A
  re-run, of the job or of all jobs, finds the tag on the same commit and starts the release only
  if there is none and none is running. A tag on another commit fails the job.
* **`release.yml`** releases on any run on a tag ref, pushed or dispatched; on a branch it stays a
  dry run. The certificate records `release.yml@refs/tags/vX.Y.Z` and the source ref
  `refs/tags/vX.Y.Z`, as for a pushed tag; only the trigger reads `workflow_dispatch`.
* **The tag ruleset** for `v*` forbids moving and deleting tags to everyone but its bypass
  actors (the maintainer, for emergencies). It no longer restricts creating them, which the
  workflow's token needs; creating needs write access, which only the maintainer and this
  repository's workflows have.
* **A release** follows the hardware checklist with its candidate; the maintainer reports the
  result, and the agent opens the pull request that writes the release version.

### Consequences

* Good, because pre-releases go out on merge, without anyone pushing anything.
* Good, because the build, the attestation and the user's verification command do not change.
* Good, because the version and its kind are in the diff and checked before the merge, where a
  wrong bump can still be corrected.
* Good, because a release that CI tags can only ship the program a release candidate shipped
  (a tag pushed by hand is not checked).
* Neutral, because every commit on `main` now runs CI to the end (a newer merge no longer cancels
  the run of an older one), so the tag job of each one runs.
* Bad, because a merged version is public within minutes; a wrong one is followed by the next
  version, never withdrawn by moving a tag.
* Bad, because tags can be created by any workflow of the repository that asks for
  `contents: write` and by anyone with write access; the ruleset keeps them from being moved, and
  `make release` refuses a tag that does not match the version it builds.
* Bad, because a meaning that changes (a value now refused, a different retain) is not detected;
  the author declares it, and a check of the public interfaces follows.

### Confirmation

`tests/test_release_plan.py` covers the rules on temporary repositories and that `__version__` is
the newest changelog section; `zizmor` audits the workflows in `make check`. The first release
through the pipeline is checked like a user: the tag by `github-actions[bot]`, `release.yml`
started by `workflow_dispatch` on the tag, and the documented `gh attestation verify` passing.

## Pros and Cons of the Options

### The workflow's token tags, then starts `release.yml` (chosen)

* Good, because nothing new to create, store or rotate.
* Bad, because the trigger in the certificate is `workflow_dispatch`, and tag creation cannot be
  restricted to one actor (GitHub does not reliably accept its Actions bot as a ruleset bypass).

### A dedicated GitHub App tags

* Good, because only the App could create tags, and its tag's push event starts `release.yml`.
* Bad, because the App and its private key are created in the maintainer's browser, the key is a
  long-lived secret to store and rotate, and the agent works as the same GitHub account as the
  maintainer, so an approval gate around it guards against mistakes, not against the agent.

### A release tool

* Good, because widely used.
* Bad, because none writes PEP 440 pre-releases and leaves a written Keep a Changelog file alone;
  they create tags and releases themselves, in the wrong order for the attestation, and decide
  the bump from commit titles that nothing checks before the merge here.

### A label or title at merge time, written by a bot commit

* Bad, because the released commit was never reviewed, the bot needs to push to `main`, and labels
  and squash titles are set by the same account that merges.

### Building and attesting in the run on `main`

* Bad, because the certificate's source ref would be `refs/heads/main`: the documented
  verification would fail, and ADR 0013's guarantee would get weaker.

## More Information

Amends [ADR 0013](0013-signed-releases-with-github-artifact-attestations.md) (who tags). Events
of `GITHUB_TOKEN`:
<https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow>.
Fulcio's certificate extensions:
<https://github.com/sigstore/fulcio/blob/main/docs/oid-info.md>. Revisit when the agent gets a
GitHub identity of its own (then an approval for releases can mean something), or when a
release line besides `main` is needed.

Amended on 2026-10-25 by [ADR 0023](0023-public-interfaces-kept-by-a-snapshot.md): the check also
compares the public interface.

Amended on 2026-11-05 after the security review of 2026-11 (SUP-001, SUP-007): a release
candidate or a release is tagged a day after the commit that wrote its version reached `main`.
The job *tag and release* tags a pre-release at once, as before; `release-due.yml` looks every
hour, tags the version commit once it is due and CI passed on it, and starts `release.yml` the
same way, once, so a merged version can still be reverted within the day. The maintainer
accepted the shared identity: one of the agent's own with a required review would make every
change wait for the maintainer. `main` has a ruleset: pull requests and squash merges only, the
CI jobs required, no force push or deletion (`.github/rulesets/main.json`).

Amended on 2026-11-05 by [ADR 0030](0030-release-checked-by-ci-self-test-and-use.md): a release
follows the release check with its candidate (CI, the installer's self-test on the maintainer's
installation and his use of Home Assistant), no longer the hardware checklist; the release still
ships the candidate's program.

Amended on 2026-11-06: a release candidate is tagged once CI passed on it, as every pre-release;
only a release waits a day. A pre-release reaches only an installation that names it
(`releases/latest` and the installer's default skip it). Everything a release is built from was on
`main` for a day before it is tagged, and its program was tagged as the candidate before its own
version commit. A faulty candidate is now followed by the next one as soon as CI passed on it, not
two days later. The review had suggested that candidates wait too (SUP-001); the maintainer chose
otherwise.

Amended on 2026-11-07 (#84): a tag pushed by hand is checked too. The first job of `release.yml`
(`tools/release_plan.py admit`) refuses a commit off `main`, and a release that `release-due.yml`
would not tag, asked the same way on `main`: not on the commit that wrote the version of `main`,
not a day after that commit's date, without CI passed on it on `main`, or while `release-due.yml`
is disabled. Within its day a release is stopped by disabling `release-due.yml`, which this check
makes hold against a tag pushed by hand too; a revert of its version does not stop it, because the
release plan refuses that revert (the tag of the version it goes back to is on another commit).
`release-due.yml` does not count a run that this job refused, and starts the release on a tag
pushed within the day once it is due and CI passed on it; a run of `release.yml` that failed before
it published is re-run on the same tag ([development.md](../development.md#release)). A pre-release
is admitted on any commit of `main` that carries its version, also one where CI has not passed. The
check is part of the tagged commit, so a tag on a commit off `main` can bring a `release.yml`
without it; only who may create tags stands in its way there (SECURITY.md).

Amended on 2026-12-01, the maintainer's decision: while the repository is private and its
maintainer its only user, a release is tagged at once, as a pre-release. The day of waiting is
`COOLDOWN_S` in `tools/release_plan.py`, now 0; CI's job *tag and release* then tags a release
with the push that wrote its version, once every job passed on it, and starts `release.yml` on
it. `release-due.yml` has no schedule: each hourly run took Actions minutes, which a private
repository pays for, about 720 a month for nothing; a test holds its schedule and the cooldown
together, so that setting the day back brings the schedule back. *admit* still admits a release
only on the commit that wrote the version of `main`, with CI passed on it, and while
`release-due.yml` is enabled; as CI's job starts the release from within its own run, *admit*
asks for up to five minutes until that run has passed. A merged version is published within
minutes; the release candidate's program and the maintainer's release check before the version
pull request stay. On the same day CI was made cheaper on pull requests (the tests with the
lowest and the newest Python, the firmware tests only for a change that reaches them; `main`
runs everything), and the ruleset requires those jobs. Revisit when the repository is public
again, or someone besides its maintainer installs its releases.

Amended again on 2026-12-01: the repository is public again the same day, so a release waits a
day again: `COOLDOWN_S` is 24 hours, and `release-due.yml` looks every hour, which a public
repository does not pay for. Pull requests run the tests with every Python again, as the ruleset
of `main` still requires (its export had dropped 3.12 and 3.13, which the ruleset kept); the
firmware tests still run only for a change that reaches them.

Amended on 2026-12-04, after a review of the release pipeline:

* *admit* asks for CI's run on a release six times, half a minute apart, not for up to five
  minutes: ten questions, each followed by half a minute's wait, took its job's five minutes, and
  GitHub stopped the job before the refusal, as if the runner had failed. The wait matters only
  without a cooldown; with one, `release-due.yml` starts a release only once CI passed on it.
* CI runs on the last commit of a push only, and a release is tagged on the commit that wrote its
  version once CI passed on that commit. So a release must be written by the last commit of its
  push, as a squash merge is; CI's job *tag and release* refuses one written earlier (past the
  ruleset of `main`) and tags nothing, where before the release was never tagged and nothing
  said so. It is released then through the next release candidate and, in a later push, the
  release written again ([development.md](../development.md#release)): taking the version back
  and writing it again in one push leaves the release dated in the changelog without a tag, which
  the release plan of that push refuses. A pre-release written earlier in a push is tagged on the
  push's last commit, as the decision says, and `release-due.yml` takes that tag, as *admit*
  does, where it had failed every hour.
* `release-due.yml` asks first whether the release of the tag is out, and asks nothing more once
  it is. It asks each question to GitHub's API again after 10, 20 and 40 s while the API fails,
  and fails only when the API failed each time: an HTTP 502 had turned an hourly run red for a
  version released hours before. A release not found is an answer, not a failure.
