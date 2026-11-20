# Design

Why ghprov exists, how it works, and the rules it keeps to stay safe. For the choices behind this, see [decisions.md](decisions.md).

## The problem

About 20 GitHub organizations (±5) on github.com need consistent membership: invite people to the right orgs with the right role, and add them to the right teams, in batches of 20 to 50, without anyone editing a file or clicking through the GitHub UI.

Identity is split across two systems:

| Concern | System |
|---|---|
| Sign-in (SAML SSO) | **Oracle** |
| Group membership (source of truth) | **Microsoft Entra ID**, synced with Oracle |

## Why not SCIM or EMU

- **Org-level SCIM** works with Entra ID, Okta and OneLogin, and needs the SAML IdP and the SCIM client to send matching `NameID` and `userName` values ([GitHub docs](https://docs.github.com/articles/about-scim)). Our SAML IdP is Oracle, and our groups are in Entra, so nothing anchors a SCIM identity to a GitHub account. We inferred from the docs that this split is unsupported and did not test it. It would also be configured separately in each of about 20 orgs.
- **Enterprise Managed Users** would solve it, but is too expensive for us.
- **Making Entra the SAML IdP** would allow SCIM, but policy requires Oracle for sign-in.

So accounts stay personal, people sign in through Oracle, and group data comes from Entra. We build the reconciliation ourselves. Provisioning is asynchronous: an invited person must accept, so the tool works out the state again on every run.

## How it works

```
Entra (Graph)          GitHub (REST + GraphQL)
     │                         │
fetch_desired()          fetch_actual()
     └──────────┬──────────────┘
          build_plan()       ← pure function, no I/O
                │
              Plan           (actions + findings)
                │
        apply_plan(plan)     ← only `apply`, only after the safety checks
                │
           audit log
```

Entra groups are the interface. A manager adds people to groups such as `gh-org-a-members`, `gh-org-a-admins` or `gh-org-a-team-platform`, and the next run plans the invitations.

For a new person: they receive an invitation email, accept with their own GitHub account, and sign in through Oracle. After that, the tool recognizes them by their SAML identity and adds them to their teams.

### Identity matching

The tool invites by Entra email. Recognizing existing members needs the SAML identity GitHub holds for each login, read with the GitHub App (`organization.samlIdentityProvider.externalIdentities`: `NameID`, username, emails).

- A person matches a login when their Entra **email or UPN exactly equals** any of those values, lowercased. Nothing is guessed from a name or the part before the `@`. Ambiguous matches get no action for either side.
- **This assumes SAML is configured per organization.** With enterprise-level SAML, GitHub documents the identities as visible only to enterprise owners, so an App can't read them. The client then warns (`saml_not_configured`), existing members can't be matched, and invitations still work.
- **If Oracle sends something other than the email or UPN, matching fails on purpose.** The plan raises `saml_identifiers_do_not_match` with examples from both sides. When no GitHub value looks like an email (employee IDs, for example), that org's invitations are held back. The fix is for the identity team to send the email or UPN, or to extend matching, which is a code change. [Diagnosing a failed match](operating.md#diagnosing-a-failed-match) explains how to tell which case you have.

### What the planner does

For each org present on **both** sides:

| Situation | Result |
|---|---|
| Person in Entra, not a member, no invitation | `InviteAction` with their role and the IDs of their teams |
| Only a failed invitation | Invited again, with the failure reason |
| Pending invitation | Nothing. Counted in one `invitations_pending` finding. Teams are added after they accept |
| Member missing from a team they're in per Entra | `AddToTeamAction` |
| Entra says admin, GitHub says member | `promotion_needed` warning, or a `SetRoleAction` with `--plan-promotions` |

Actions are sorted by org and person, so the same inputs give the same plan.

Findings that are reported and never acted on:

| Finding | Meaning |
|---|---|
| `unexpected_members` | Members who match an Entra person who isn't in this org's groups, or is disabled |
| `unmatched_members` | Members with no Entra match (bots, owners, or no linked SAML identity) |
| `team_drift` | Members of a GitHub team who aren't in its Entra group. Teams are additive |
| `role_mismatch` | An owner in GitHub who is only a member in Entra |
| `pending_invitation_role_differs` | Invitations can't be edited, so promote after they accept |
| `ambiguous_match` | A person matches several logins, or two people share one |
| `matching_unavailable` | Members exist but none has a linked SAML identity. Invites are still planned, and apply treats "already a member" as a skip |
| `saml_identifiers_do_not_match` | See above |
| `invites_deferred` | More invitations than the per-org cap. The rest wait for the next run |
| `cannot_invite_no_email` | No email in Entra |
| `org_not_planned` | An org was read on only one side |

## Safety rules

**Built:**

- `plan` never writes. Only `apply` creates a client that can write, and any other client refuses writes (`WriteDisabledError`).
- `apply` re-plans and refuses a plan that differs from the reviewed one (`--expect-plan-hash`), then refuses a plan over `--max-actions` (default 100), then asks for confirmation, and only then writes. The invitation cap is separate: 50 per org per run.
- Scheduled runs only plan. Applying is manual, behind a required-reviewer environment.
- Fail closed: an Entra error aborts the run, and an org read failure on either side excludes only that org, with an `error` problem. A missing org is never treated as an empty one.
- The first failure in an org stops that org's remaining actions. Other orgs carry on.
- Writes are paced (1 second apart), and every action goes to a JSON Lines audit log as it happens.
- No concurrent runs: the workflow's `concurrency` group never cancels a run in progress.
- Plans are idempotent. Applying a plan and planning again gives nothing, which the property tests check.

**Not built** (they belong to removals, which don't exist): a deletion circuit breaker, a protected list of break-glass owners and bots, and per-org opt-in.

## Entra adapter

Read-only, and it fails closed: when something looks wrong, it manages less.

- Group names are `gh-<org>-members`, `gh-<org>-admins` and `gh-<org>-team-<slug>`, matched against the configured org list. A malformed name for a configured org (a typo) is an error that skips the org, so a typo can't leave an org "managed" with only its admins. A name that matches more than one org is an error, and every candidate is skipped.
- Only **security groups** are trusted. Any user can create a Microsoft 365 group, so a `gh-<org>-admins` one would be a privilege-escalation path.
- Duplicate group names (Entra allows them) skip the org. An org needs a members or admins group.
- Disabled accounts and guests (unless `ENTRA_INCLUDE_GUESTS=true`) never appear in desired membership.
- Any Graph error while reading aborts the run instead of returning partial state. No manageable orgs at all raises `EntraEmptyError`, listing every problem.
- Credential failures raise `CredentialError`, with the Entra `AADSTS` code when there is one. Bad settings list each setting with its reason and never echo values.
- Non-user group members (service principals, devices) are filtered out by Graph without a message.

## GitHub client

Built on [githubkit](https://github.com/yanyongyu/githubkit) behind our own `OrgReader` and `OrgWriter` protocols, so the rest of the code never sees githubkit types.

- Reads, per org: members and roles (REST, `role=admin` and `role=member`), pending and failed invitations, teams with IDs (members only for teams Entra manages), and SAML identities (GraphQL).
- Writes: `POST /orgs/{org}/invitations` (with numeric `team_ids`), `PUT /orgs/{org}/memberships/{login}` and `PUT /orgs/{org}/teams/{slug}/memberships/{login}`. There is no remove, cancel or demote.
- One installation token per org. An org that can't be read is skipped and reported (`read_failed`, `app_not_installed`).
- Identity-read failures only warn (`identities_unavailable`, `saml_not_configured`, `no_saml_identities`). A missing team is reported (`team_not_found`), never created.
- GitHub allows 50 invitations per org per 24 hours (500 for orgs older than a month or on a paid plan) and has no API for the remaining quota. Hitting the cap raises `GitHubValidationError` naming it.
- Errors name the action, the request, GitHub's message and a hint, such as which App permission to check.
- githubkit retries once on a rate limit and up to three times on 5xx errors. We don't add a second retry layer.
- githubkit prints a deprecation warning about moving from `httpx` to `httpx2`. It has no effect today. The tests mock `httpx` with `respx`, so a future switch may need a different mocking approach.

## Error handling

- **Fatal failures are exceptions** inheriting from `GhprovError` ([errors.py](../src/ghprov/errors.py)). Say what happened and what to check, and add context on the way up with `with error_context("what we were doing"):`.
- **Non-fatal findings are `Problem`s** ([models.py](../src/ghprov/models.py)), built with `error()`, `warning()` and `info()`. An `error` problem excludes its org and fails `plan` with exit code 1.
- **Translate third-party errors where they occur**, so `azure` and `httpx` errors never leak upward.
- **Commands never catch `GhprovError`.** One boundary in [cli/app.py](../src/ghprov/cli/app.py) prints it and sets the exit code. The one exception is `check`, which must report Entra and GitHub independently. Anything that isn't a `GhprovError` is a bug and keeps its traceback.

## Non-goals

- Repository-level or per-user collaborator permissions. Access is managed through teams.
- Managing outside collaborators, replacing SSO, or creating GitHub accounts.
- Near-real-time sync. Runs poll on a schedule.
- Removals, demotions and invitation cancellation (for now).

## Roadmap

Built and tested against mocks and fakes: models and config, the planner, the Entra adapter, the GitHub client, the apply engine, the CLI and the workflow template. **None of it has run against a real tenant, org or runner**, so verification comes first ([verify-before-handoff.md](verify-before-handoff.md)). After that:

1. Notifications (Slack, Teams or email) and richer drift reporting.
2. Removals, once matching is verified on real orgs, with a deletion circuit breaker and a protected-users list.
3. Later: move selected teams to authoritative mode, and consider event-driven runs.
