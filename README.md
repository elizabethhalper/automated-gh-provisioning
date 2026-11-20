# ghprov

Provisions GitHub organization membership from Microsoft Entra ID groups, using GitHub's REST and GraphQL APIs. No SCIM, no EMU, and no user list files: add someone to an Entra group, and the tool invites them to the right orgs with the right role and teams.

> **Status:** built and tested against mocks and fakes. **Nothing has run against a real Entra tenant, GitHub org or Actions runner.** Read [docs/verify-before-handoff.md](docs/verify-before-handoff.md) before trusting it. It is **provision-only**: it invites people, adds them to teams and (opt-in) reports or plans promotions. It never removes, demotes or cancels anything.

## How it works

```
Entra groups ──► desired state ─┐
                                ├─► plan (pure diff) ─► review ─► apply ─► audit log
GitHub orgs  ──► actual state  ─┘
```

An admin edits an Entra group (`gh-org-a-members`, `gh-org-a-admins`, `gh-org-a-team-platform`). The tool reads Entra and GitHub, works out what is missing, and prints a plan. `apply` re-plans, refuses if the plan differs from the one that was reviewed or is too big, asks for confirmation, and only then writes. People accept the emailed invitation with their own GitHub account and sign in through Oracle SSO. After that, the tool recognizes them by their SAML identity and adds them to their teams.

SCIM doesn't fit because sign-in is Oracle while the groups are in Entra. See [docs/design.md](docs/design.md#why-not-scim-or-emu).

## Quickstart

You need [uv](https://docs.astral.sh/uv/), an Entra app registration, and a GitHub App installed on each org ([setup](docs/operating.md#setup)).

```bash
uv sync
export ENTRA_TENANT_ID=... ENTRA_CLIENT_ID=... ENTRA_CLIENT_SECRET=...
export GH_APP_ID=... GH_APP_PRIVATE_KEY_PATH=app.pem
export GHPROV_ORGS="org-a org-b"

uv run ghprov check     # can we reach Entra and every org?
uv run ghprov plan      # what would change (read-only)
uv run ghprov apply     # confirm, then write
```

A plan looks like this:

```
org-a                + invite jane.doe@corp.com as member, teams: platform, sre (not a member of the org)
org-a                + add pat.kim-gh to team platform (in the Entra team group)
Plan: 2 action(s) (1 add_to_team, 1 invite). Plan hash: 9f2c1a7e0b...
[warning] org-a: pending_invitation_role_differs: old.invite@corp.com has a pending invitation as member but Entra says admin. ...
```

## Commands

| Command | What it does |
|---|---|
| `check` | Checks access to Entra and to each GitHub org. Read-only. |
| `plan` | Prints the plan and every problem. Read-only. |
| `apply` | Plans again, checks it is safe, confirms, then writes. |
| `status` | Pending and failed invitations, with their age. Read-only. |
| `match` | GitHub's SAML identifiers next to Entra's values, to diagnose a failed match. Read-only. |

Exit codes: `0` success, `1` the run finished but something is wrong, `2` refused or failed outright. Options, settings and the audit log are in [docs/operating.md](docs/operating.md#running-it).

## Code map

| Path | Responsibility |
|---|---|
| [src/ghprov/cli/](src/ghprov/cli) | The commands, shared options, and the one error boundary |
| [src/ghprov/identity/](src/ghprov/identity) | Entra: group naming, Graph client, credentials, group rules, `EntraSource` |
| [src/ghprov/github/](src/ghprov/github) | GitHub App auth, `GitHubOrgs` (guarded reads and writes), SAML identity reading |
| [src/ghprov/diff/](src/ghprov/diff) | The pure planner, matching, findings, and the explanation behind `match` |
| [src/ghprov/apply/](src/ghprov/apply) | The apply engine, its safety checks, and the audit log |
| [src/ghprov/report/](src/ghprov/report) | Console, Markdown and JSON output |
| [src/ghprov/models.py](src/ghprov/models.py) | Shared models, including `Problem` (a non-fatal finding) |
| [src/ghprov/pipeline.py](src/ghprov/pipeline.py) | Reads Entra, then GitHub, then builds the plan. Shared by `plan` and `apply` |
| [src/workflowtemplates/](src/workflowtemplates) | The Actions workflow **template**. Inert until someone activates it |
| [tests/](tests) | Mirrors `src/ghprov/`. Shared builders are in [tests/factories.py](tests/factories.py) |

## Docs

| Doc | Read it to |
|---|---|
| [docs/design.md](docs/design.md) | Understand why it exists, how it works, and the safety rules |
| [docs/decisions.md](docs/decisions.md) | See every decision, who made it, and what was rejected |
| [docs/operating.md](docs/operating.md) | Set it up, run it, diagnose a failed match, and activate the workflow |
| [docs/verify-before-handoff.md](docs/verify-before-handoff.md) | Check it against real systems, and see the open questions |

## Development

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
uv run mypy                 # strict
```

Contributing:

- The planner (`diff/`) is pure. Keep I/O out of it, and keep rules apart from API calls.
- Expected failures are `GhprovError` exceptions, and non-fatal findings are `Problem`s. See [Error handling](docs/design.md#error-handling).
- Safety checks need a test that fails when the check is removed.
- Record a decision in [docs/decisions.md](docs/decisions.md), with who decided it.
