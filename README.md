# automated-gh-provisioning

Automated management of GitHub organization membership, driven by Microsoft Entra ID groups and implemented with GitHub's REST APIs. It does not use SCIM.

> **Status:** The Entra adapter, GitHub client and diff are built and tested against mocked Entra and GitHub responses. The apply engine, the `plan` and `apply` commands and the Actions workflow are not built yet. **Nothing has run against a real tenant or GitHub org.** The assumptions and open questions below say what still needs verifying.

## Table of contents

- [Problem statement](#problem-statement)
- [Why not SCIM or EMU?](#why-not-scim-or-emu)
- [Goals and non-goals](#goals-and-non-goals)
- [Decisions](#decisions)
- [Architecture](#architecture)
- [Identity mapping](#identity-mapping)
- [Team management modes](#team-management-modes)
- [User experience](#user-experience)
- [Safety guardrails](#safety-guardrails)
- [Testing strategy](#testing-strategy)
- [Assumptions](#assumptions)
- [Open questions and items to verify](#open-questions-and-items-to-verify)
- [Alternatives considered](#alternatives-considered)
- [Development](#development)
- [Roadmap](#roadmap)

## Problem statement

We run roughly 20 GitHub organizations (±5) in one enterprise on github.com. Membership needs to be provisioned and deprovisioned consistently, and today there is no automation. The requirements are:

- Invite users to the correct organizations, with the correct role (member or owner).
- Add users to the correct teams.
- Remove departed users.
- Verify that users belong to the right org, and flag users who are in an org they shouldn't be in.
- Support onboarding in batches (starting at about 20-50 users at a time) without anyone editing a file or clicking through the GitHub UI.

Identity is split across two systems:

| Concern | System |
|---|---|
| Sign-in (SAML SSO) | **Oracle** |
| Group membership (source of truth) | **Microsoft Entra ID**, synced with Oracle |

## Why not SCIM or EMU?

GitHub's standard answer to this problem is SCIM provisioning (or Enterprise Managed Users). Neither fits our situation.

### Organization-level SCIM

Per the [GitHub docs on SCIM for organizations](https://docs.github.com/articles/about-scim):

- It is supported with a short list of identity providers: **Microsoft Entra ID, Okta and OneLogin**.
- The SAML IdP and the SCIM client must use **matching `NameID` and `userName` values** for each user. That match is how a user who signs in through SAML is linked to their SCIM-provisioned identity.
- It is configured per organization, not once for the enterprise. Enterprise-level SCIM exists only for EMU.

Our SAML IdP is Oracle, which is not a supported SCIM pairing, while our group data lives in Entra. SCIM expects one IdP to handle both sign-in and provisioning. Splitting them leaves nothing to anchor the link between a SCIM identity and a GitHub account. We have not tested this split configuration. We are inferring from the documentation that it is unsupported or unreliable, and we have chosen not to depend on it.

Even if it worked, we would need to configure SAML and SCIM separately in each of ~20 organizations.

### Enterprise Managed Users (EMU)

EMU would solve the problem properly, because GitHub accounts become company-owned and are created through the IdP. It is **too expensive** for us, and it also requires authenticating through the IdP in a way we have not pursued.

### Switching sign-in to Entra

Making Entra the SAML IdP for GitHub (while Oracle remains the company-wide SSO) would make org-level SCIM possible. **This is ruled out: organizational policy requires Oracle for sign-in.**

### Consequence

GitHub accounts are personal, users sign in through Oracle, and group data comes from Entra. We therefore have to build the reconciliation ourselves, using GitHub's REST APIs for membership actions and Microsoft Graph for group data. The cost is that provisioning is asynchronous: an invited user must accept the invitation, so the tool tracks state over time rather than creating accounts directly.

## Goals and non-goals

**Goals**

- Entra groups drive GitHub org membership, org roles, and team membership.
- No manually maintained CSV or YAML list of users. The Entra groups are the interface.
- Safe by default: dry-run first, circuit breakers, and an audit trail.
- Pure, well-tested reconciliation logic.
- Run unattended on a schedule, with human approval for risky changes.

**Non-goals (for now)**

- Repository-level or per-user collaborator permissions. Access is managed through teams only.
- Managing outside collaborators beyond reporting on them.
- Replacing SSO or creating GitHub accounts. Users bring their own GitHub accounts.
- Near-real-time sync. We start with scheduled polling.

## Decisions

| # | Decision | Rationale |
|---|---|---|
| 1 | **Language: Python.** | I/O-bound reconciliation logic, strong ecosystem, and it matches the team's skills. |
| 2 | **No web framework. Build a CLI** with a plan/apply model. | There is no server-side surface to serve. A CLI is easy to run locally, in CI, or later in serverless. |
| 3 | **Entra is the source of truth** for group membership. | Oracle is synced with Entra for groups, and Entra exposes group data through Microsoft Graph. |
| 4 | **No CSV/YAML user lists.** Users are managed by editing Entra groups. | A file-based list would recreate the manual process we are trying to remove. |
| 5 | **Authenticate to GitHub with a GitHub App**, installed on each org. | Short-lived installation tokens, per-org rate limits and a clean audit trail. PATs would have to belong to a human owner who is SSO-authorized in every org. |
| 6 | **Authenticate to Entra with an app registration** using `GroupMember.Read.All` and `User.Read.All` (application permissions, admin consent). Prefer a certificate or GitHub Actions OIDC federated credential over a client secret. | Least-privilege read-only access, with no long-lived secret to leak. The identity team has agreed to grant this. |
| 7 | **Invite users by their Entra email.** They then accept with their GitHub account and sign in through Oracle SSO. | This is the only way to provision without SCIM or EMU. |
| 8 | **Teams start in `additive` mode.** | Manual edits in GitHub survive while we build trust. See [Team management modes](#team-management-modes). |
| 9 | **Teams only** for access control. No per-user repo collaborators. | Teams are much easier to reason about and audit. |
| 10 | **Runtime: GitHub Actions in a central repository.** Scheduled runs plus manual `workflow_dispatch`. | No infrastructure to host, and it has built-in approval environments. |
| 11 | **Polling on a schedule** (hourly is the starting point). | Simple. Graph change notifications would need an always-on endpoint, and we can add that later if needed. |
| 12 | **Orgs and group naming are convention-based**, using a `gh-<org>-…` prefix. | Adding an org or team does not require editing the tool. Each org can still opt in explicitly. |
| 13 | **GitHub client: githubkit behind our own interface** (`OrgReader`, `OrgWriter`). | Avoids owning app JWT signing, token refresh and rate-limit handling. The rest of the code never sees githubkit types. |
| 14 | **Provision-only first.** Invites, roles and team adds. No removals until member matching is verified. | Removals depend on matching every GitHub member to an Entra person, which isn't proven yet. |
| 15 | **Match members through org-level SAML identities** (`organization.samlIdentityProvider.externalIdentities`), read with the GitHub App. **Assumes SAML SSO is configured per organization.** | GitHub documents this field as readable by an App with Members read or write. It links a login to the identity the IdP sent, for everyone who has signed in through SSO. |
| 16 | **Writes are refused unless explicitly enabled** (`allow_writes=True`), and paced. | Writes send real emails and change access. |
| 17 | **One failing org doesn't stop the others.** It is skipped and reported as an error. | Orgs are independent. Entra desired state, by contrast, aborts the run, because a partial read there is dangerous. |
| 18 | **Missing teams are reported, never created.** | Creating teams is a separate capability we haven't chosen to automate. |
| 19 | **Promotions to org owner are reported, not planned** (opt in with `PlanOptions.plan_promotions`). | Promoting is a privilege escalation, and member matching isn't proven on real orgs yet. |
| 20 | **At most 50 invitations planned per org per run**; the rest are deferred. | Matches GitHub's lower per-org daily cap, and limits the damage if an Entra group is accidentally too broad. |
| 21 | **When an org's existing members can't be matched, still plan the invites** and warn. | New people still get provisioned. Apply will treat GitHub's "already a member" response as a skip. |
| 22 | **Matching is exact equality only**, between the Entra email or UPN and any identifier on the SAML identity. Ambiguous matches are left alone. | A wrong match could grant access to the wrong person, so the diff never guesses. |

## Architecture

The tool follows a Terraform-style plan/apply model:

```
Entra (Graph)          GitHub (REST + GraphQL)
     │                         │
fetch_desired()          fetch_actual()
     └──────────┬──────────────┘
             diff()          ← pure function, no I/O
                │
              Plan           (list of actions)
                │
         apply(plan)         ← executes actions; --dry-run only prints
                │
           audit log
```

- `fetch_desired()` reads users and group memberships from Microsoft Graph and turns them into the desired state for each org.
- `fetch_actual()` reads current members, pending invitations, team memberships and SAML identity linkage from GitHub.
- `diff(desired, actual)` is a **pure function** returning a list of actions. Keeping it free of I/O is what makes the tool testable and safe.
- `apply(plan)` executes actions idempotently. Dry-run is the default.

### Proposed stack

- **Language:** Python.
- **GitHub client:** [githubkit](https://github.com/yanyongyu/githubkit) (typed, GitHub App auth, retries and rate limiting, REST and GraphQL). Raw `httpx` is the fallback.
- **Models and config:** `pydantic` v2.
- **CLI:** `typer`.
- **Tooling:** `uv`, `ruff`, `mypy` or `pyright`, `pytest`.

### Core GitHub endpoints

| Need | Endpoint |
|---|---|
| List members, invitations | `GET /orgs/{org}/members`, `GET /orgs/{org}/invitations` |
| Set role, invite or activate | `PUT /orgs/{org}/memberships/{username}` |
| Create invitation (by email, with teams) | `POST /orgs/{org}/invitations` (`email`, `role`, `team_ids`) |
| Cancel invitation | `DELETE /orgs/{org}/invitations/{id}` |
| Remove user | `DELETE /orgs/{org}/members/{username}` |
| Team membership | `PUT` / `DELETE /orgs/{org}/teams/{slug}/memberships/{username}` |
| Outside collaborators (report only) | `GET /orgs/{org}/outside_collaborators` |

**GraphQL is needed in two places.** REST alone is not enough for:

- The SAML identity linkage (`organization.samlIdentityProvider.externalIdentities`), which maps a GitHub login to its SSO identity.
- Listing the organizations in an enterprise (`enterprise.organizations`). We avoid this one by listing orgs explicitly in config.

## Identity mapping

Because accounts are personal, the mapping from an Entra user to a GitHub login must be established:

1. **Invite by email.** The tool invites the user's Entra `mail` address. The invitee can accept with *any* GitHub account, so acceptance alone does not prove identity.
2. **Match members through their SAML identity.** After the user accepts and signs in through Oracle SSO, GitHub links their login to the identity the IdP sent. The tool reads that link with GraphQL (`organization.samlIdentityProvider.externalIdentities`: `NameID`, username, emails) and matches it against the Entra user's email or UPN. This works with the GitHub App, because GitHub documents the field as visible to an App whose installation token has Members read or write.
3. **This assumes SAML SSO is configured on each organization, not on the enterprise.** With enterprise-level SAML the identities live on the enterprise, and GitHub documents them as visible only to enterprise owners and an owner's classic PAT with `read:enterprise`. An App can't read them. If that is your setup, the client does not fail. It returns the org with a `saml_not_configured` warning, existing members can't be matched, and invitations still work. See [Open questions](#open-questions-and-items-to-verify) for how to check and the fallbacks.
4. **Unmatched members are never removed.** A member with no linked SAML identity is reported as unmatched and left alone.

The model keeps every identifier GitHub has (`NameID`, username, emails) instead of picking one, because which of them equals the Entra email or UPN depends on how Oracle sends it. That is still to be confirmed.

### Rollout: provision-only first

Removals and "wrong org" checks depend on reliably matching every GitHub member to an Entra person, and that isn't proven yet. So the first version only **adds**: invitations, roles and team membership. Removal comes after matching is verified on real orgs.

### Lifecycle

Provisioning is asynchronous. The tool tracks a state per user per org:

```
desired → invited → accepted → matched to an Entra person → in teams
```

- Invitations are created with `team_ids`, so teams are assigned when the user accepts. This sidesteps the rule that team membership needs org membership first.
- Expired invitations are detected and re-sent. (GitHub invitations expire after a limited period. Verify the exact value.)
- Scheduled runs reconcile anything still pending and report stragglers.

## Team management modes

Org owners and team maintainers can always edit teams in the GitHub UI, so the tool must decide how to handle manual changes. This is a per-team setting:

| Mode | Behavior |
|---|---|
| `authoritative` | Entra is the truth. Manual adds are removed and manual removals are re-added. |
| `additive` | The tool only adds. It never removes, so manual adds survive. |
| `ignore` | The tool doesn't touch the team. |

**Decision: all teams start in `additive` mode.** Drift is reported but not corrected. Specific teams can move to `authoritative` after a few weeks of trusted output. Only teams that map to an Entra group are managed, and ad hoc teams are left alone.

Open design point: team **maintainer** and team **member** are distinct roles. We need to decide whether Entra groups map to both.

## User experience

There are no input files. The interface is Entra.

**Admin or manager**

1. Add people to the relevant Entra groups, for example `gh-org-a-members`, `gh-org-a-admins` or `gh-org-a-team-platform`. Entra's portal supports bulk adding, which covers the 20-50 user case.
2. Optional: use **Entra access packages** (Entitlement Management) for a self-service "request access" flow with approval and expiry.

**The tool** (scheduled, or "Run now" through `workflow_dispatch`)

1. Reads group membership from Microsoft Graph and builds a plan.
2. Applies safe changes automatically, such as invites that match policy.
3. Routes removals and large changes through a required-reviewer approval step in GitHub Actions.
4. Posts a run summary (Slack, Teams or email): invites sent, pending, expired and re-sent, policy violations, and drift in additive teams.

**New member**

1. Receives a GitHub invitation email.
2. Accepts with their existing GitHub account, or creates one.
3. Authenticates through Oracle SSO when first accessing the org.
4. The tool confirms the SAML linkage matches the intended person.

**Offboarding:** removing someone from the Entra group, or disabling them, removes them from the org on the next run, subject to the circuit breaker and approval gate.

### Example CLI

```
$ ghprov plan
org-a   + invite     jane.doe@corp.com  (member, teams: platform, sre)
org-b   + invite     sam.lee@corp.com   (member, team: data)
org-c   ! VIOLATION  pat.kim@corp.com   not allowed in org-c (groups: gh-org-a-members)
org-a   ~ re-invite  old.invite@corp.com  (invitation expired)
Summary: 38 invites, 1 re-invite, 0 removals, 1 policy violation   [dry-run]

$ ghprov apply
$ ghprov status        # pending / accepted / SAML-linked / stuck
```

The command names above are illustrative and not final.

### "Right org" verification

For each user, the tool checks two things and reports them as separate plan actions:

- **Missing:** the user's groups say they should be in org X, but they aren't.
- **Unexpected:** the user is in org Y, but their groups don't allow it.

## Safety guardrails

- **Dry-run by default.** Applying requires an explicit flag.
- **Deletion circuit breaker.** Abort if more than N users (or N%) would be removed in one run. This protects against an empty or failed Entra response wiping an org.
- **Protected list.** Break-glass owners and bots are never removed.
- **Per-org opt-in**, with a report-only mode for each org.
- **Idempotent actions.** Running twice yields no changes the second time.
- **Structured audit log** (JSON) of every planned and applied action.
- **Rate limiting.** Serialize writes, back off on secondary rate limits, and respect GitHub's cap on invitations per day. The plan already caps invitations at 50 per org per run.
- **Approval gate** in Actions for removals and large plans.
- **Fail closed.** If Entra returns an error or a suspiciously small result, do nothing.

## Testing strategy

1. **Unit tests (the bulk):** `pytest` against the pure `diff()`. Add `hypothesis` property tests such as "applying a plan twice yields an empty plan" and "protected users are never removed".
2. **API-layer tests:** mock GitHub and Graph with `respx` (httpx) or `responses`. Cover pagination, 403 and 429 handling, and invitation edge cases. `vcrpy` cassettes are optional, with tokens scrubbed.
3. **Integration tests:** one or two throwaway orgs with a test GitHub App and test accounts. Run nightly or manually, not on every PR.
4. **Contract checks:** validate response models against real API payloads so schema drift surfaces early.
5. **Production dry-run** for a couple of weeks before enabling apply, reviewing the plans.

## Assumptions

These came from the planning conversation and haven't been independently verified.

- Entra is the source of truth for group membership. Oracle is synced from it.
- The GitHub enterprise is on **github.com without EMU**.
- There are about **20 organizations (±5)**, and onboarding batches of **20-50 users**.
- Oracle must stay as the sign-in provider (organizational policy), and EMU is out on cost.
- The identity team will grant the Entra app registration with the permissions listed above.
- Users either have, or will create, a personal GitHub account and accept an emailed invitation.
- **SAML SSO is configured on each organization, not on the enterprise.** This is an assumption, and the identity matching depends on it. See open question 11.
- Entra `mail` (or another attribute) can be matched to the SAML `NameID` (or username or email) stored in GitHub.
- A GitHub App can be installed in every org with the required permissions: Organization members (read/write), and Administration read/write if org roles need it.
- GitHub's built-in team sync (IdP groups to teams) likely isn't available, since it supports only Entra ID and Okta as the SAML IdP, and ours is Oracle.

## Open questions and items to verify

1. **Identity match key.** Compare an existing user's SAML identity in GitHub (`externalIdentities` `NameID`) with their Entra `mail` and UPN to decide the matching attribute.
2. **Confirm Entra is authoritative.** Ask the identity team which system owns group membership, then spot-check a user's Entra groups against what they receive through SSO.
3. **Oracle SAML and SCIM compatibility.** Our conclusion that SCIM won't work is inferred from GitHub's docs, not tested. Reconfirm with GitHub Support if the decision is ever revisited.
4. **Invitation specifics.** Verify the invitation expiry period and the daily invitation limit that apply to our plan.
5. **Team roles.** Decide how Entra groups map to team maintainer vs. member.
6. **Role permissions.** Confirm which GitHub App permissions are needed to manage org owners.
7. **Run cadence.** Hourly polling is the starting point. Revisit if near-real-time is needed.
8. **Notification channel** for run summaries (Slack, Teams or email).
9. **Circuit breaker thresholds** for removals.
10. **GitHub App visibility.** A private app can only be installed on the account that owns it. To use one app across ~20 orgs, it must be public ("Any account", which only changes who can install it and does not list it in the Marketplace). Otherwise we need one app per org. Decide which, and confirm org owners can approve the install in every org.
11. **Which SAML level is configured (assumed: organization).** Ask an org owner to open the org's Settings, then Authentication security. An enterprise-managed setup says so, and the SSO URL is `github.com/enterprises/<name>/sso` rather than `github.com/orgs/<org>/sso`. GitHub's docs say enabling enterprise SAML enforcement overrides org-level configs, so it is normally one or the other. Then confirm on a real org that the App can read `externalIdentities` (`ghprov github check` prints how many members have a linked identity). If SAML is actually enterprise-level, the options are:
    - **Verified-domain emails.** The GraphQL field `User.organizationVerifiedDomainEmails(login: <org>)` returns a member's corporate email for orgs with a verified domain. Whether an App token can read it is unconfirmed, and it likely depends on each person having verified their corporate email on their GitHub account.
    - **An enterprise-owner classic PAT with only `read:enterprise`**, used only for this read. It is human-owned, needs rotation and a security review, and classic PATs may be restricted by policy.
    - **Staying provision-only.**
12. **Concealed members.** The docs say the REST member list includes concealed members only when the caller is also a member. Verify that an installation token sees every member. The client warns (`no_members_visible`) if it sees none.
13. **Invitation expiry.** Confirm how expired invitations appear (we read both pending and failed lists), and the exact expiry period.
14. **GitHub App permissions.** Confirm the minimal set. The client assumes Organization permission "Members" (read and write) covers listing members, invitations and teams, and writing invitations, roles and team membership.
15. **githubkit and httpx.** githubkit 0.17 prints a deprecation warning that it is moving from `httpx` to `httpx2`. Tests use `respx`, which mocks `httpx`, so a future switch may need a different mocking approach.

## Alternatives considered

| Option | Outcome |
|---|---|
| **SCIM (org-level)** | Rejected. Requires the SAML IdP and SCIM client to match, and our sign-in IdP (Oracle) differs from our group source (Entra). Also per-org setup. |
| **Entra as GitHub SAML IdP + SCIM** | Rejected. Organizational policy requires Oracle for sign-in. |
| **EMU** | Rejected. Too expensive. |
| **GitHub team sync** | Likely unavailable. Needs Entra ID or Okta as the SAML IdP. |
| **Terraform `integrations/github` provider** | Good fit for GitOps-style config, but file-driven. Rejected because we want Entra groups to be the interface. |
| **Peribolos** | Also file-driven, and aimed at a different workflow. |
| **CSV/YAML batch files** | Rejected. It recreates the manual process we want to remove. |
| **Per-user repo collaborators** | Deferred. Teams only for now. |
| **Near-real-time via Graph change notifications** | Deferred. Needs an always-on endpoint. |
| **PAT authentication** | Rejected in favor of a GitHub App. |
| **Reading SAML identities with the App** | Chosen, assuming org-level SAML. Not possible with enterprise-level SAML, per GitHub's docs. |
| **Verified-domain emails (`organizationVerifiedDomainEmails`)** | Fallback if SAML is enterprise-level. Not implemented. Unconfirmed for App tokens. |
| **Enterprise-owner classic PAT (`read:enterprise`)** | Fallback only. Human-owned, so it needs rotation and security review. |

## Development

```bash
uv sync                      # install dependencies into .venv
.venv/bin/pytest             # tests
.venv/bin/ruff check .       # lint
.venv/bin/mypy               # type-check (strict)
```

Verify Entra access (needs `ENTRA_TENANT_ID`, `ENTRA_CLIENT_ID` and a credential, see below):

```bash
GHPROV_ORGS="org-a org-b" .venv/bin/ghprov entra check
```

Entra credentials are chosen with `ENTRA_AUTH_METHOD` (`auto` by default):
`ENTRA_CLIENT_SECRET` or `ENTRA_CERTIFICATE_PATH` locally, and GitHub Actions OIDC in CI
(the workflow needs `permissions: id-token: write`, and the Entra app needs a federated
credential for the repo and environment that runs it).

Verify GitHub access (read-only; needs `GH_APP_ID` and `GH_APP_PRIVATE_KEY` or `GH_APP_PRIVATE_KEY_PATH`):

```bash
GHPROV_ORGS="org-a org-b" .venv/bin/ghprov github check
```

See [src/ghprov/github/README.md](src/ghprov/github/README.md) for the GitHub client.

### Entra adapter behavior

The adapter ([src/ghprov/identity/entra.py](src/ghprov/identity/entra.py)) is read-only and fails closed:

- Orgs are matched against the configured list. A group name that matches more than one org is
  reported as an error instead of guessed at, and every candidate org is skipped. A group that
  names a configured org but isn't a valid name (a typo) is also an error that skips the org.
- Only **security groups** are trusted. Microsoft 365 groups can be created by any user, so a
  `gh-<org>-admins` Microsoft 365 group would otherwise be a privilege-escalation path.
- Duplicate group names (Entra allows them) skip the org.
- An org is managed only if it has a members or admins group. Orgs absent from the result are
  never treated as "remove everyone".
- Disabled accounts and guests (unless enabled) never appear in desired membership.
- Any Graph error while reading a group aborts the run rather than returning partial state.
- Problems with severity `error` exclude their org. `ghprov entra check` exits non-zero on them.

### Error handling convention

- **Fatal failures are exceptions** that inherit from `GhprovError` ([errors.py](src/ghprov/errors.py)). Raise one with a message that says what happened and what to check. Add context as it travels up with `with error_context("what we were doing"):` instead of rebuilding the exception.
- **Non-fatal findings are `Problem`s** (see [models.py](src/ghprov/models.py)). They are collected and reported at the end, and `error`-severity ones exclude their org.
- **Translate third-party errors where they occur** (for example `azure` or `httpx` into `CredentialError` or `GraphError`), so they never leak upward.
- **Commands never catch `GhprovError`.** One boundary in [cli.py](src/ghprov/cli.py) prints it and sets the exit code. Anything that isn't a `GhprovError` is a bug and keeps its traceback.

## Roadmap

Suggested build order. Done so far: step 1, step 3 (the diff, provision-only, with property tests), step 4 (Entra adapter), step 5 (GitHub client: reads, writes behind a read-only guard, `ghprov github check`), the shared models from step 2, and `ghprov entra check` from step 7. Next is the apply engine (step 6) and the `plan` and `apply` commands.

1. Project scaffold (`uv`, `pyproject.toml`, `ruff`, `pytest`).
2. Pydantic models and config schema (orgs, group naming convention, protected users, thresholds).
3. Pure `diff()` and its tests, including property tests.
4. Entra adapter (Microsoft Graph, group discovery by naming convention).
5. GitHub client wrapper (App auth, REST, GraphQL for SAML linkage, pagination, rate limits).
6. Apply engine with audit logging and the circuit breaker.
7. CLI (`plan`, `apply`, `status`).
8. GitHub Actions workflow (scheduled run, manual dispatch, approval environment).
9. Notifications and drift reporting.
10. Later: move selected teams to `authoritative`, consider event-driven runs, and consider per-user repo access.
