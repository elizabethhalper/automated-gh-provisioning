# Decisions

Every decision that shaped ghprov, in one place. **Decided by** says whose call it was:

- **Owner**: the project owner, or a constraint they set.
- **Assistant**: proposed by the AI assistant that built this with the owner, and accepted. These are the ones most worth challenging.

Where both had a hand in it, the cell says so.

## Scope and approach

| # | Decision | Why | Decided by |
|---|---|---|---|
| 1 | **Python, with no web framework.** A CLI with a plan/apply model. | The work is I/O-bound reconciliation with nothing to serve. A CLI runs locally, in CI, or later in serverless. | Assistant |
| 2 | **Entra is the source of truth.** Edit an Entra group; there are no CSV or YAML user lists. | A file-based list would recreate the manual process this replaces. | Owner |
| 3 | **No SCIM or EMU.** Build the reconciliation ourselves. | Oracle is the sign-in IdP and Entra holds the groups, which SCIM can't bridge. EMU is too expensive, and Oracle must stay. See [design.md](design.md#why-not-scim-or-emu). | Owner |
| 4 | **Provision-only.** The plan holds invites, team adds and (opt-in) promotions. Removals, cancellations and demotions don't exist as actions. Anything that would be one is a finding. | Removals depend on matching every GitHub member to an Entra person, which isn't proven. It also makes it impossible for the planner to emit one by mistake. | Owner |
| 5 | **Invite by Entra email.** The person accepts with their own GitHub account and signs in through Oracle. | The only way to provision without SCIM or EMU. | Owner |
| 6 | **Teams only, in additive mode:** members are added, never removed. | Manual edits in GitHub survive while trust is built. Drift is reported. `authoritative` and `ignore` modes are deferred. | Owner |
| 7 | **Orgs and groups are found by naming convention:** `gh-<org>-members`, `gh-<org>-admins`, `gh-<org>-team-<slug>`, where the slug equals the GitHub team slug. | Adding an org or team needs no tool change. | Owner |
| 8 | **Disabled Entra accounts count as removals** (never desired). **Guests are excluded** unless `ENTRA_INCLUDE_GUESTS=true`. The invite email attribute is configurable (`ENTRA_EMAIL_ATTRIBUTE`). | Settled with the owner before building. | Owner |
| 9 | **Runtime: GitHub Actions** in a central repo, polling on a schedule. | No infrastructure to host, and approval environments are built in. Graph change notifications would need an always-on endpoint. | Assistant |

## Authentication and libraries

| # | Decision | Why | Decided by |
|---|---|---|---|
| 10 | **GitHub App, installed on each org.** Not a PAT. | Short-lived installation tokens, per-org rate limits and an audit trail. A PAT must belong to a human who is SSO-authorized in every org. | Assistant |
| 11 | **Entra app registration** with `GroupMember.Read.All` and `User.Read.All`. The identity team grants it. GitHub Actions OIDC federated credential in CI, secret or certificate locally. | Least-privilege read-only access, with no long-lived secret in CI. | Owner (credentials), Assistant (permissions) |
| 12 | **githubkit behind our own `OrgReader` and `OrgWriter` protocols.** | We avoid owning App JWT signing, token refresh and rate limiting, and the rest of the code never sees githubkit. | Assistant |
| 13 | **Settings use the `ENTRA_*`, `GH_APP_*` and `GHPROV_*` prefixes.** Never `GITHUB_*`. | GitHub Actions reserves `GITHUB_` for secret names. | Assistant |

## Identity matching

| # | Decision | Why | Decided by |
|---|---|---|---|
| 14 | **Match members through org-level SAML identities** read with the App, assuming SAML is configured per org. | GitHub documents this field as readable by an App with Members read or write. It supersedes the earlier verified-domain-email idea (see [Superseded](#superseded)). | Owner |
| 15 | **Keep every identifier** (`NameID`, username, emails), lowercased by `MemberIdentity` itself. | Which one equals the Entra email depends on how Oracle sends it. A test found that one producer forgetting to lowercase would silently break matching. | Assistant |
| 16 | **Matching is exact equality only:** the Entra email or UPN against any identifier. No fuzzy matching, and no guessing from the part before the `@`. Ambiguous matches get no action for either side. | A wrong match could grant access to the wrong person. | Assistant, Owner confirmed |
| 17 | **If linked identities exist but none matches any Entra person, warn, and hold that org's invitations only when no identifier looks like an email.** If they look like emails but match nobody, warn and keep planning. | When Oracle sends an ID, the tool can't tell new people from existing members, so it stops and explains. In a new org where only an owner outside the groups has signed in, holding on "none match" would block the first invitations. | Owner (hold), Assistant (email-like refinement) |
| 18 | **If no member has a linked identity, still plan invites** and warn (`matching_unavailable`). Apply treats GitHub's "already a member" response as a skip. | New people still get provisioned. There is no evidence of a format problem, only that nobody has signed in through SSO yet. | Owner |
| 19 | **The mismatch warning shows up to three examples from each side**, says GitHub's values are lowercased, names the likely cause and fix, and points to `ghprov match --org <org>`. | An operator needs both sides to diagnose it. | Assistant |
| 20 | **`ghprov match` is read-only and reuses the planner's own matching.** Hints (a same-name value in another domain, a username equal to the name part of the email, non-email values) never affect matching. By default it shows only rows needing attention, and `--person` also shows likely candidates. | An explanation that could disagree with the plan is worse than none. A test checks they agree. | Owner (request), Assistant (design) |

## Planner

| # | Decision | Why | Decided by |
|---|---|---|---|
| 21 | **Promotions to owner are reported, not planned** (opt in with `--plan-promotions`). | Promotion is a privilege escalation, and matching isn't proven on real orgs. | Owner |
| 22 | **At most 50 invitations per org per run;** the rest are deferred with a warning. The cap applies after sorting and counts only invitations this run would create. | Matches GitHub's lower per-org cap, and limits the damage if an Entra group is too broad. | Owner |
| 23 | **A pending invitation means no action,** even if its role differs (a warning). A failed or expired one is re-sent with the reason. Teams are added after acceptance. Invitations carry team IDs only for brand-new invites. | Invitations can't be edited without cancelling, and team membership needs org membership first. | Assistant |
| 24 | **No demotions.** An owner in GitHub who is only a member in Entra is an info finding. | As sensitive as promoting. | Assistant |
| 25 | **A missing GitHub team is skipped quietly in the plan** (the client reports it). A team whose members weren't read warns once and adds nobody. | Without the member list we can't tell who is already in the team, so we don't guess. | Assistant |
| 26 | **Orgs present on only one side are not planned**, with a warning. | A missing read must never look like an empty org. | Assistant |
| 27 | **Disabled people are never planned for.** If they are still members, they're reported as disabled in Entra. A person with no email isn't invited (a warning). A matched login that isn't a member is treated as a non-member. | Gives the future removal step a ready-made list. A SAML identity may outlive membership, so it can't prove someone is in the org. | Assistant |
| 28 | **Findings are `Problem`s, summarized per org with up to five examples,** and plans are sorted by org then email. | Hundreds of lines at first rollout would bury the signal, and stable output is reviewable and testable. | Assistant |
| 29 | **`PlanOptions` is a frozen dataclass,** with `match_on` defaulting to email and UPN. Actions carry slugs, numeric IDs and the Entra `person_id`. | Safe defaults. IDs are what the API needs, and the person ID serves the audit trail. | Assistant |
| 30 | **Property tests plus mutation checks:** idempotence, every action justified by the inputs, determinism. We broke the planner on purpose to confirm they fail. | A test that can't fail proves nothing. | Assistant |

## Apply and the client

| # | Decision | Why | Decided by |
|---|---|---|---|
| 31 | **Apply re-plans and refuses a plan that differs from the reviewed one** (`--expect-plan-hash`). The hash covers actions only, not findings. | State can change between approval and execution. Findings don't change what runs. | Owner |
| 32 | **`apply` refuses a plan of more than 100 actions** (`--max-actions`) before writing. A cap of 0 means none. | Guards against an accidentally broad group. | Owner |
| 33 | **Scheduled runs only plan.** Applying is manual, behind a required-reviewer environment. | No change reaches GitHub without a person approving it. | Owner |
| 34 | **`plan` and `apply` share one `build_snapshot()`.** Only `apply` creates a write-capable client, after every check passes. The client refuses writes otherwise and paces them. | What you review is what apply computes, and a bug in `plan` or `status` can't write. Writes send emails. | Assistant |
| 35 | **Check order: hash, size, confirmation, write.** | Refuse before asking a person to approve something that will be refused anyway. | Assistant |
| 36 | **The first failure in an org stops that org;** others continue. "Already a member" on an invite is a skip. `WriteDisabledError` and unexpected exceptions propagate. | A rate limit or the cap would repeat. A bug should not be buried in the audit log. | Assistant |
| 37 | **A read failure in one org skips only that org** (an `error` problem). A failed Entra read aborts the run. | GitHub orgs are independent. A partial Entra read is dangerous. | Assistant |
| 38 | **The audit log is JSON Lines,** appended per action, with emails and no secrets. | Crash-safe, greppable, and an operator needs to know who was invited. | Assistant |
| 39 | **Exit codes 0, 1 and 2** (success, partly wrong, refused or failed). | Lets a pipeline tell the cases apart. | Assistant |
| 40 | **Outputs go to files named by flags** (`--json`, `--summary`, `--github-output`). The Markdown summary is truncated at 100 actions and 50 problems and escapes pipes. | Explicit and testable. Job summaries have size limits. | Assistant |

## Workflow

| # | Decision | Why | Decided by |
|---|---|---|---|
| 41 | **The workflow is a template** in `src/workflowtemplates/`, activated by a privileged person. | It acts on real people, and whoever controls the file controls the secrets. See [operating.md](operating.md#activating-the-workflow). | Owner |
| 42 | **Two environments:** `provisioning-plan` (no reviewers) and `provisioning-apply` (required reviewers). **Each has its own Entra federated credential subject,** and `GH_APP_PRIVATE_KEY` is scoped to the environments. | OIDC subjects differ per environment, and the approval gate lives on apply. | Assistant |
| 43 | **The plan hash reaches apply through an environment variable.** Runs never cancel mid-apply, and artifacts upload with `always()`. | Avoids shell injection, and keeps the evidence when a run fails. | Assistant |
| 44 | **A plan with an `error` problem fails the plan job and blocks apply.** | Fail closed. The cost is that one unreadable org holds up all orgs. | Assistant |
| 45 | **Orgs come from the `GHPROV_ORGS` variable.** | No file to edit. | Assistant |
| 46 | **Notifications are deferred.** Only the job summary for now. | The channel isn't chosen. | Assistant |

## Code structure

| # | Decision | Why | Decided by |
|---|---|---|---|
| 47 | **One error base (`GhprovError`), `error_context()`, and a single CLI error boundary.** Not middleware. | Commands stay free of error handling, and one boundary is simpler than a middleware layer for a CLI this size. | Assistant, Owner asked for best practice |
| 48 | **The org list accepts spaces or commas and validates every name** before anything is read (1 to 39 letters, digits or hyphens, no leading or trailing hyphen). A bad name stops the run. | A comma used to be read as part of a name, silently dropping an org. | Owner (raised it), Assistant (design) |
| 49 | **One `ghprov check` replaces `entra check` and `github check`.** It always checks both, so one failure doesn't hide the other. | Fewer commands, and one answer to "is access working?". | Owner |
| 50 | **Code is split by job:** pure rules apart from I/O (`identity/groups.py` vs `entra.py`, `github/saml.py` vs `client.py`), findings apart from actions (`diff/findings.py`), and a `cli/` and `report/` package. | New engineers can find things, and pure code stays easy to test. | Owner (asked for the cleanup), Assistant (design) |

## Alternatives considered

| Option | Outcome |
|---|---|
| Org-level SCIM | Rejected. Needs the SAML IdP and SCIM client to match. Per-org setup. |
| Entra as the GitHub SAML IdP, plus SCIM | Rejected. Policy requires Oracle for sign-in. |
| Enterprise Managed Users | Rejected. Too expensive. |
| GitHub team sync | Likely unavailable. Needs Entra ID or Okta as the SAML IdP. |
| Terraform `integrations/github` provider, Peribolos | Rejected. File-driven, and we want Entra groups to be the interface. |
| CSV or YAML batch files | Rejected. Recreates the manual process. |
| Personal access tokens | Rejected for a GitHub App. |
| Graph change notifications | Deferred. Needs an always-on endpoint. |
| Per-user repo collaborators | Deferred. Teams only. |
| Verified-domain emails (`organizationVerifiedDomainEmails`) | Fallback if SAML is enterprise-level. Not built, and unconfirmed for App tokens. |
| Enterprise-owner classic PAT with `read:enterprise` | Fallback only. Human-owned, so it needs rotation and a security review. |

## Superseded

| Was | Now | Why |
|---|---|---|
| Reading members' verified-domain emails (`member_emails`) | Reading SAML identities (`member_identities`) | The owner told us to assume org-level SAML, where identities are readable by the App. |
| Early docs describing a dry-run default and a `--dry-run` flag | `plan` is the read-only command, and `apply` checks and confirms before writing | Clearer, and `plan` can never write. The flag was never built. |
| `entra check` and `github check` | `ghprov check` | Decision 49. |
| A decision log in each package README, plus one in the root README | This file | One place to read and challenge. |

## Still open

These need real systems or other people. They are listed with how to check them in [verify-before-handoff.md](verify-before-handoff.md).

- Which identifier Oracle sends, and whether SAML is org-level.
- Whether the App can read `externalIdentities`, and see concealed members.
- When to enable promotions, and a different cap for older or paid orgs (GitHub allows 500).
- Role-mismatched pending invitations can only be fixed by cancel and re-invite, which needs a cancel capability.
- Removals, once matching is trusted, with a circuit breaker.
