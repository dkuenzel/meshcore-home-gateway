# Proposals for MeshCore

Drafts of a feature request and a comment for MeshCore's maintainers, from the review of 2026-11
and from running the gateway. Both wait with the upstream firmware route
([design §13.1](../design.md#131-release-23-the-foundations-and-updates-that-ask), decision 10).
The maintainer of this project sends each, by the public channel it names, once they agree with it.
Each draft says what it relies on at the firmware the gateway is tested with (`companion-v1.18.0`,
`tests/firmware/sources.toml`); check that again before sending.

Checked on 2026-11-11 against MeshCore's `main` (`d2096bd`) and `dev` (`6e6b7b1`): no release
after 1.18.0, and neither branch changes the code these drafts cite. Its issues and pull requests
raise nothing on the `ADVERT` push. Setting the clock back is requested already (#1349, #3195), so
that draft became a comment on #3195.

Only drafts for a public channel wait here. A vulnerability found in the code of another project
goes to that project privately first, and its report is never drafted in a repository
([SECURITY.md](../../SECURITY.md#vulnerabilities-we-find-in-other-projects)).

| Draft | Channel | Why |
| --- | --- | --- |
| [What the ADVERT push carries](advert-push.md) | public issue | ARC-010: the advert check reads the packet log before the push |
| [Setting the clock back](clock-step-back.md) | comment on pull request #3195 | the gateway restarts the radio to set its clock back; #3741 would end that |
