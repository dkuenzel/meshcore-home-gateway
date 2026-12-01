# Instructions for coding agents

For AI coding agents that work on this repository. It is private since 2026-11-22 and may be made
public again, with every branch, issue, comment and pull request: write them as if it were public.

- [CONTRIBUTING.md](CONTRIBUTING.md) has the rules of every change (design first, test first,
  evidence for every protocol fact, nothing personal) and, in
  [Changes written by an agent](CONTRIBUTING.md#changes-written-by-an-agent), the agent's standing
  instructions, among them [how it works on issues](CONTRIBUTING.md#working-on-issues).
- Push work in progress to its branch after every commit; a local clone is never the only copy.
- `make check` runs what CI runs; [docs/development.md](docs/development.md) has the release steps.
- [SECURITY.md](SECURITY.md) is the security policy.

## Security findings

A security finding is not documentation. Before one goes anywhere public, or anywhere that may
become public (code, tests, documentation, an issue or a comment, a title or description of a pull
request, a commit message, a branch name, a CI log, the changelog, release notes), each rule below
holds; its link leads to the rule in full.

1. Decide whose code is vulnerable: ours, another project's, or both
   ([SECURITY.md](SECURITY.md#vulnerabilities-we-find-in-other-projects)).
2. Ours goes into a private security advisory of this repository; its fix and test are written in
   private, and it becomes public with the release that fixes it or after that release
   ([SECURITY.md](SECURITY.md#our-own-findings)).
3. Another project's: read its security policy in full and report through its private channel
   first; nothing public until it is fixed, published by that project, or the period its policy
   states has passed, and no public text says whether or when it was reported. A draft of such a
   report never goes into a repository
   ([SECURITY.md](SECURITY.md#vulnerabilities-we-find-in-other-projects)).
4. Audits and security reviews of this repository are written in a private place first; only
   fixed or harmless parts are published, after the maintainer's decision
   ([CONTRIBUTING.md](CONTRIBUTING.md#security-findings)).
5. No security finding goes to a public place without the maintainer's explicit decision for that
   finding; do not merge such content on your own. While the repository is private, the maintainer
   has decided in advance for findings in its own code: resolve each as you recommend
   ([CONTRIBUTING.md](CONTRIBUTING.md#security-findings)).
6. A vulnerability you find published before its time is an incident: report it to the maintainer
   at once, with the places and the dates, and add nothing public about it
   ([CONTRIBUTING.md](CONTRIBUTING.md#security-findings)).
7. A security report, sent or not yet sent, is never deferred together with other work; it is no
   contribution to the other project. Until it is sent, no period runs and the owner of the code
   knows nothing: say plainly that it is a security report and what waiting means
   ([CONTRIBUTING.md](CONTRIBUTING.md#security-findings)).
