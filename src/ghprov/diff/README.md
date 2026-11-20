# Diff (plan builder)

Compares what Entra says GitHub should look like with what GitHub looks like now, and returns a `Plan`: a list of actions to take, plus findings about what looks off. It is a **pure function**: no network, no clock, no randomness. That is what makes it safe to run as a dry-run and easy to test.

```
DesiredState (Entra)  ─┐
                       ├─►  build_plan()  ─►  Plan = actions + problems
ActualState (GitHub)  ─┘
```

> **Status:** Built and tested with example and property tests. Scope is **provision-only**: it only adds. There are no removal, cancellation or demotion actions.

| File | Responsibility |
|---|---|
| [planner.py](planner.py) | `build_plan()` and `PlanOptions`. One `_OrgPlanner` per org |
| [matching.py](matching.py) | Matches Entra people to GitHub logins using SAML identities |
| [actions.py](actions.py) | `InviteAction`, `SetRoleAction`, `AddToTeamAction`, and `Plan` |

## Why it exists

- **Decisions in one testable place.** Everything about *what* to change lives here, separate from *doing* it.
- **Reviewable.** The plan is what you read in a dry-run, approve in Actions, and log for audit. Apply only executes it.
- **Idempotent.** Applying a plan and planning again yields nothing to do. The property tests check this.
- **It bridges the identity gap.** Entra knows people by email, GitHub by login. This is where `MemberIdentity.identifiers()` connects them.

## What it plans

For each org present in **both** states:

| Situation | Result |
|---|---|
| Person in Entra, not a member, no invitation | `InviteAction` by email, with their role and the numeric IDs of the GitHub teams they should join |
| Person has a **failed** invitation only | `InviteAction` again, with the failure reason |
| Person has a **pending** invitation | Nothing. Counted in one `invitations_pending` finding. Teams are added after they accept |
| Existing member missing from a team they're in per Entra | `AddToTeamAction` |
| Entra says admin, GitHub says member | `promotion_needed` warning (or a `SetRoleAction` if `plan_promotions=True`) |

Actions come out sorted (org, then person), so the same inputs always give the same plan.

## What it reports but never acts on

| Finding | Meaning |
|---|---|
| `unexpected_members` | GitHub members who match an Entra person who isn't in this org's groups, or is disabled. Candidates for removal later |
| `unmatched_members` | GitHub members with no matching Entra person. Left alone (bots, owners, or no linked SAML identity) |
| `team_drift` | Members of a GitHub team who aren't in its Entra group. Teams are additive, so they stay |
| `role_mismatch` | An owner in GitHub who is only a member in Entra. No demotions |
| `pending_invitation_role_differs` | An invitation can't be edited, so promote or re-invite after they accept |
| `ambiguous_match` | A person matches several logins, or two people share one. Nothing is done for either |
| `matching_unavailable` | The org has members but no linked SAML identities, so existing members can't be recognized. Invites are still planned, and apply must treat "already a member" as a skip |
| `invites_deferred` | More invitations than the per-run cap. The rest wait for the next run |
| `cannot_invite_no_email` | The person has no email in Entra |
| `org_not_planned` | An org read on only one side. Nothing is planned for it |

## Matching

A person matches a GitHub login when their Entra **email or UPN** exactly equals any identifier on that login's SAML identity (`NameID`, username, or email), all compared in lowercase. There is no fuzzy matching, and no guessing from the local part of an address. Which Entra attributes count is `PlanOptions.match_on`.

Which identifier Oracle actually sends is unconfirmed (README open question 1), which is why all of them are compared.

## Decisions

**Decided by** says whose call it was:

- **Owner**: chosen by the project owner, or a constraint they set.
- **Assistant**: proposed by the AI assistant that built this with the owner, and accepted. These are the ones most worth challenging.

### Decided by the owner

| # | Decision | Rationale | Decided by |
|---|---|---|---|
| 1 | **Promotions to org owner are reported, not planned.** `PlanOptions.plan_promotions` turns them on. | Promotion is a privilege escalation, and member matching isn't proven on real orgs yet. | Owner |
| 2 | **At most 50 invitations are planned per org per run.** The rest are deferred with a warning. | Matches GitHub's lower per-org cap (50 per 24 hours, 500 for orgs older than a month or on a paid plan), and limits the damage if an Entra group is accidentally too broad. | Owner |
| 3 | **If an org's existing members can't be matched, still plan the invites** and warn. Apply will treat GitHub's "already a member" response as a skip. | New people still get provisioned, instead of the whole org being blocked. | Owner |
| 4 | **Provision-only:** the plan contains additions and nothing else. | Removals depend on matching every GitHub member to an Entra person, which isn't proven yet. | Owner |
| 5 | **Teams are additive.** Members are added, never removed. | Manual edits in GitHub survive while trust is built. | Owner |

### Made by the assistant

| # | Decision | Rationale | Decided by |
|---|---|---|---|
| 6 | **Matching is exact equality only:** the Entra email or UPN against any identifier on the SAML identity (`NameID`, username, emails), lowercase. No fuzzy matching, and no guessing from the local part of an address. | A wrong match could grant access to the wrong person. | Assistant |
| 7 | **Ambiguous matches get no action for either side.** A person matching several logins, or two people sharing one login, are all left alone and reported. Members with no match are never removed. | Fail closed. | Assistant |
| 8 | **Removals, cancellations and demotions don't exist as actions.** Anything that would be one becomes a finding. | Follows from decision 4, and makes it impossible for the planner to emit one by mistake. | Assistant |
| 9 | **A pending invitation means no action**, even if its role differs from Entra. A warning is raised for the mismatch. | An invitation can't be edited without cancelling it, and cancelling is out of scope. They can be promoted after they accept. | Assistant |
| 10 | **Teams are added only after acceptance** for invited people who are not yet members. | Team membership needs org membership first. Invitations carry team IDs only for brand-new invites. | Assistant |
| 11 | **A failed or expired invitation is re-sent**, with the failure reason. A pending invitation wins if both exist. | Matches the invitation lifecycle in the main README, and avoids duplicate invitations. | Assistant |
| 12 | **No demotions.** An owner in GitHub who is only a member in Entra is reported at info level. | Demoting is as sensitive as promoting, and the owner chose provision-only. | Assistant |
| 13 | **Team drift is reported per team, and only for logins matched to an Entra person.** | Unmatched logins can't be judged, so reporting them would be noise. | Assistant |
| 14 | **A GitHub team that doesn't exist is skipped quietly in the diff.** A team whose members weren't read warns once and adds nobody. | The GitHub client already reports missing teams. Without the member list we can't tell who is already in the team, so we don't guess. | Assistant |
| 15 | **Findings are summarized per org**, with up to five examples, instead of one line per person. | At first rollout the Entra groups may be incomplete, which would otherwise print hundreds of lines. | Assistant |
| 16 | **Findings reuse `Problem`.** `Plan.problems` holds only what the diff found, and doesn't repeat the problems on `DesiredState` or `ActualState`. | The CLI's printer and exit-code rule work unchanged, and nothing is shown twice. | Assistant |
| 17 | **Plans are deterministic**, sorted by org, then by email or UPN. | Reviewable, stable output, and testable. | Assistant |
| 18 | **Orgs present on only one side are skipped** with a warning. | A missing read must never look like an empty org. | Assistant |
| 19 | **The invitation cap is applied after sorting**, and only counts invitations this run would create. Already-pending invitations don't count. | The cap guards against a burst of new emails. Deferred people are picked up on the next run. | Assistant |
| 20 | **A person with no email is not invited.** A warning is raised. They can still be matched through their UPN. | An invitation needs an email address. | Assistant |
| 21 | **A matched login that is not an org member is treated as a non-member** and invited. | A SAML identity may outlive membership (unconfirmed), so it can't prove someone is in the org. Membership comes from the member list. | Assistant |
| 22 | **Disabled Entra people are never planned for.** If they are still GitHub members, they are reported as "disabled in Entra". | Gives the future removal step a ready-made list. | Assistant |
| 23 | **`match_on` defaults to both email and UPN.** | Which one Oracle sends is unconfirmed (README open question 1). | Assistant |
| 24 | **Options are a frozen `PlanOptions` dataclass** with safe defaults, not scattered arguments. | Easy to extend, and safe to pass around. | Assistant |
| 25 | **Invite actions carry both team slugs and team IDs**, and every action carries the Entra `person_id`. | Slugs are for humans, IDs are what the GitHub API needs, and the person ID is for the audit trail. | Assistant |
| 26 | **`MemberIdentity` normalizes its values to lowercase itself**, rather than trusting producers. | A test found that one producer forgetting would silently break matching. | Assistant |
| 27 | **Property tests, plus mutation checks.** The properties are idempotence, every action justified by the inputs, and determinism. I deliberately broke the planner three ways to confirm they fail. | A property test that can't fail proves nothing. | Assistant |

### Still open

- **Which identifier Oracle sends** (`NameID` vs username vs email), which decides how reliable matching is. See README open question 1.
- **Apply must tolerate "already a member"** (decision 3). The apply engine isn't built yet.
- **When to enable promotions** (decision 1), and how to verify matching well enough to trust it.
- **A different cap for older or paid orgs.** The cap is one global number today, though GitHub allows 500 for those orgs.
- **Role-mismatched pending invitations** (decision 9) can only be fixed by cancelling and re-inviting, which needs a cancel capability.
- **Removals**, once matching is trusted. They would need a circuit breaker.

## Options

`PlanOptions` (all have safe defaults):

| Option | Default | Effect |
|---|---|---|
| `match_on` | `("email", "upn")` | Entra attributes compared with SAML identifiers |
| `max_invites_per_org` | `50` | Invitations planned per org per run. `None` removes the cap |
| `plan_promotions` | `False` | Plan `SetRoleAction` for member to owner promotions instead of only reporting them |

## How it fits the rest

- **Inputs** come from the [Entra adapter](../identity/README.md) (`DesiredState`) and the [GitHub client](../github/README.md) (`ActualState`). Pass the Entra team slugs as `managed_teams` when reading GitHub, so team members are loaded. Without them, the diff warns (`team_members_not_loaded`) and adds nobody.
- **Problems** from both states are not repeated in `Plan.problems`. Callers print all three lists together.
- **Actions** map onto `OrgWriter`: `invite`, `set_role`, `add_to_team`.

## Testing

```bash
.venv/bin/pytest tests/test_diff.py tests/test_diff_properties.py
```

[test_diff.py](../../../tests/test_diff.py) has example tests for every row above. [test_diff_properties.py](../../../tests/test_diff_properties.py) uses `hypothesis` to generate random Entra and GitHub states and checks:

- Applying a plan (simulated) and planning again yields **no actions**.
- Every action is justified by the inputs: the org is on both sides, the person is wanted and enabled, nobody with a pending invitation is invited, team adds only target members who aren't in the team, and the cap is respected.
- Planning is deterministic.

I also checked these properties catch real mistakes: deliberately breaking the planner (ignoring pending invitations, re-adding existing team members, ignoring the cap) made them fail.
