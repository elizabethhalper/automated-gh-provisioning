# Verify before handing off

**Nothing here has run against a real Entra tenant, GitHub org or Actions runner.** Everything is tested with mocks and fakes. This page lists what to confirm on real systems, and a staged way to do it with one test org and one test Entra user. Setup steps are in [operating.md](operating.md).

## Staged live test

Stop at the first stage that fails, and fix it before moving on.

| Stage | Do | Expect |
|---|---|---|
| **0. Offline** | `uv run pytest`, `uv run ruff check .`, `uv run mypy` | All green |
| **1. Access** | `uv run ghprov check --org <test-org>` | Both sections succeed. GitHub shows the SAML identity count (`SAML identities for n/m members`). Any `error` is fixed |
| **2. Read-only plan** | Put a test Entra user in `gh-<test-org>-members`. Run `ghprov plan --org <test-org>` | One `invite` for that user, no other actions, and a plan hash. Nothing was written |
| **3. Guarded apply** | `ghprov apply --org <test-org> --expect-plan-hash <hash> --audit-log audit.jsonl` | Asks to confirm, sends one invitation, writes one audit line. A second `plan` shows `invitations_pending` and no action |
| **4. Acceptance and matching** | The test user accepts with their own GitHub account and signs in through Oracle. Run `ghprov match --org <test-org> --person <their email>` | The row shows `matched` and which values were equal. If not, the hint says why (see [Diagnosing a failed match](operating.md#diagnosing-a-failed-match)). **This is the stage that answers open questions 1 and 2** |
| **5. Teams** | Add them to `gh-<test-org>-team-<slug>`, plan, apply | An `add_to_team` action, then an empty plan |
| **6. Refusals** | Rehearse each guard: a changed plan hash, `--max-actions 1` with two actions, a typo'd group name, the App uninstalled from an org, the wrong `ENTRA_*` setting | Each fails with a message saying what to check, and nothing is written |
| **7. Workflow** | Activate it on a test repo ([operating.md](operating.md#activating-the-workflow)). Watch the first plan-only runs, then the first approved apply | The federated credentials match both environment subjects. The apply job waits for a reviewer |

## Open questions

1. **Which identifier Oracle sends.** Compare an existing user's GitHub SAML identity (`NameID`, username, emails) with their Entra `mail` and UPN. Matching is strict by design. If Oracle sends neither, the plan warns (`saml_identifiers_do_not_match`) and holds that org's invitations. `ghprov match` shows both sides.
2. **Which SAML level is configured (assumed: organization).** In an org's Settings, then Authentication security: an enterprise-managed setup says so, and the SSO URL is `github.com/enterprises/<name>/sso` rather than `github.com/orgs/<org>/sso`. GitHub's docs say enterprise enforcement overrides org-level configs, so it is normally one or the other. Then confirm on a real org that the App can read `externalIdentities` (`ghprov check` prints how many members have one). If SAML is enterprise-level, the options are: verified-domain emails (`User.organizationVerifiedDomainEmails`, unconfirmed for App tokens, and it depends on each person verifying their corporate email), an enterprise-owner classic PAT with only `read:enterprise` (human-owned, needs rotation and a security review), or staying provision-only.
3. **Concealed members.** The docs say the REST member list includes concealed members only when the caller is also a member. Verify an installation token sees everyone. The client warns (`no_members_visible`) if it sees none.
4. **Is Entra authoritative?** Ask the identity team which system owns group membership, then spot-check a user's Entra groups against what they receive through SSO.
5. **Oracle SAML and SCIM.** The conclusion that SCIM won't work is inferred from GitHub's docs, not tested. Reconfirm with GitHub Support if it's ever revisited.
6. **GitHub App permissions.** Confirm the minimal set. The client assumes Organization permission "Members" (read and write) covers listing members, invitations and teams, and writing invitations, roles and team membership. Confirm what managing org owners needs.
7. **GitHub App visibility.** To use one app across about 20 orgs it must be public ("Any account"). Otherwise you need one app per org. Confirm org owners can approve the install in every org.
8. **Invitations.** Verify the expiry period and the daily limit for your plan, and how expired invitations appear (the client reads both pending and failed lists).
9. **"Already a member" wording.** Apply treats a 422 from the invite endpoint as a skip when its details mention the person is already in the org. The exact text isn't confirmed, so the match is loose. Verify on a real org and tighten it.
10. **Org-name validation.** The 1 to 39 character rule (letters, digits, hyphens, no leading or trailing hyphen) comes from third-party sources, not GitHub's docs.
11. **Team roles.** Decide how Entra groups map to team maintainer and member.
12. **A plan with an error blocks apply.** One unreadable org holds up all orgs in CI. Decide whether to keep that.
13. **Caps.** The 100-action cap is global and the 50-invite cap is per org. Both are configurable. Revisit them after real runs.
14. **Run cadence, notification channel, and removal thresholds.** Hourly polling is the starting point. Slack, Teams or email notifications aren't built. Circuit-breaker thresholds are needed before removals.

## Known limitations

- No removals, cancellations or demotions. They appear as findings only.
- No notifications beyond the Actions job summary.
- Actions are pinned by tag, not commit SHA.
- Non-user group members (service principals, devices) are dropped by Graph without a message.
- Role-mismatched pending invitations can't be fixed without a cancel capability.
