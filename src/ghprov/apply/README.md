# Apply engine, CLI and workflow

Everything that turns a reviewed plan into changes on GitHub, and the commands and workflow that drive it.

> **Status:** Built and tested with fakes and mocks. **Not run against a real tenant, org or Actions runner.** Scope is **provision-only**: it only adds.

| Where | Responsibility |
|---|---|
| [engine.py](engine.py) | `apply_plan()`: executes a `Plan` through an `OrgWriter`. Also the safety checks `ensure_within_cap` and `ensure_expected_plan` |
| [audit.py](audit.py) | `AuditLog`: appends one JSON line per action, as it happens |
| [../pipeline.py](../pipeline.py) | `build_snapshot()`: Entra, then GitHub, then the plan. Shared by `plan`, `apply` and the checks |
| [../report.py](../report.py) | Terminal lines, Markdown job summary, JSON, and the `status` view |
| [../cli.py](../cli.py) | The `plan`, `apply` and `status` commands |
| [provision.yml](../../workflowtemplates/provision.yml) | The Actions workflow **template**. It is inert until copied into `.github/workflows/`, see [its README](../../workflowtemplates/README.md) |

## How `apply` works

```
build_snapshot()  ──►  print plan  ──►  hash check  ──►  size check  ──►  confirm  ──►  execute  ──►  report
 (read-only client)                    --expect-plan-hash  --max-actions    unless --yes   (write client)
```

1. **Read** Entra and GitHub with a **read-only** client, and build the plan. This is exactly what `ghprov plan` does.
2. **Hash check.** With `--expect-plan-hash`, a plan that differs from the reviewed one aborts with exit code 2 and nothing is written.
3. **Size check.** A plan with more than `--max-actions` (default 100) aborts the same way, before the confirmation prompt and before any write.
4. **Confirm** (`Apply N action(s)?`), unless `--yes`.
5. **Execute.** Only now is a **write-enabled** client created. Actions run in plan order, and each is recorded in the audit log immediately.
6. **Report.** Counts, any failures as `action_failed` problems, and optional JSON and Markdown outputs.

When an action fails, the rest of **that org's** actions are marked `not_attempted`, and other orgs continue. An invite that GitHub rejects because the person is already a member is a `skipped`, not a failure.

## Commands

| Command | Writes? | Notes |
|---|---|---|
| `ghprov plan` | Never | `--json FILE`, `--summary FILE` (appends Markdown), `--github-output FILE` (appends `has_changes`, `plan_hash`, `action_count`) |
| `ghprov apply` | Yes, after the checks above | `--yes`, `--expect-plan-hash`, `--max-actions`, `--audit-log FILE`, plus the same output options |
| `ghprov status` | Never | Pending and failed invitations per org with their age |

Shared options (flag or environment variable): `--org` / `GHPROV_ORGS` (org names separated by spaces or commas, validated before anything is read), `--max-invites-per-org` / `GHPROV_MAX_INVITES_PER_ORG` (default 50), `--plan-promotions` / `GHPROV_PLAN_PROMOTIONS` (default off), and for apply `--max-actions` / `GHPROV_MAX_ACTIONS` (default 100). A value of `0` for either cap means no cap.

**Exit codes:** `0` success. `1` the run finished but an org couldn't be read or an action failed. `2` the run was refused or failed outright (bad config, a changed plan, a plan over the limit).

## The audit log

One JSON object per line, appended as each action happens, so a crash mid-run still leaves a record:

```json
{"time":"2026-11-20T12:00:03Z","org":"org-a","kind":"invite","person_id":"<entra object id>","target":"jane@corp.com","result":"ok","detail":"invitation 42"}
```

`result` is `ok`, `skipped`, `failed` or `not_attempted`. It contains emails and logins and **never any secret**. In Actions it is uploaded as an artifact even when the apply job fails, so it is subject to your artifact retention settings.

## Decisions

**Decided by** says whose call it was. **Owner** is the project owner, **Assistant** is the AI assistant that built this with them.

| # | Decision | Rationale | Decided by |
|---|---|---|---|
| 1 | **Apply re-plans and refuses a plan that differs from the reviewed one** (hash check). | State can change between approval and execution, so apply only runs exactly what was reviewed. | Owner |
| 2 | **`apply` refuses a plan of more than 100 actions**, before writing anything. | Guards against an accidentally broad Entra group sending a flood of invitations. | Owner |
| 3 | **Scheduled runs only plan.** Applying is manual, behind a required-reviewer environment. | No change reaches GitHub without a person approving it, until trust is built. | Owner |
| 4 | **Three commands: `plan`, `apply`, `status`.** `status` is read-only. | `status` surfaces people who never accept an invitation, which the README promised. | Assistant |
| 5 | **`plan` and `apply` share one `build_snapshot()`.** | They can't drift apart, so what you review is what apply computes. | Assistant |
| 6 | **Only `apply` ever creates a write-capable client**, and only after every check passes. | A bug in `plan` or `status` can't write, and an aborted apply never even holds a write client. | Assistant |
| 7 | **Check order: hash, then size, then confirmation, then write.** | Refuse before asking a person to approve something that will be refused anyway. | Assistant |
| 8 | **The first real failure in an org stops that org's remaining actions.** Other orgs continue. | A rate limit or the invitation cap would just repeat. Orgs are independent. | Assistant |
| 9 | **"Already a member" on an invite is a skip.** | Existing members can't always be matched (owner's decision in the diff). Matching on GitHub's wording is loose and unconfirmed. | Assistant (builds on an owner decision) |
| 10 | **`WriteDisabledError` and unexpected exceptions propagate.** They are not recorded as failures. | They mean a bug, and hiding them in the audit log would bury them. | Assistant |
| 11 | **The plan hash covers the actions only,** not the findings. | Findings don't change what gets executed. | Assistant |
| 12 | **The audit log is JSON Lines, appended per action, and keeps emails but no secrets.** | Crash-safe, easy to grep, and an operator needs to know who was invited. | Assistant |
| 13 | **Exit codes 0, 1 and 2.** | Lets a pipeline tell "partly wrong" from "refused". | Assistant |
| 14 | **A cap of `0` means no cap**, and both caps can come from environment variables. | Simple to disable, and convenient in Actions. | Assistant |
| 15 | **Outputs go to files named by flags** (`--json`, `--summary`, `--github-output`), not auto-detected from the environment. | Explicit and testable. The workflow passes `$GITHUB_STEP_SUMMARY` and `$GITHUB_OUTPUT`. | Assistant |
| 16 | **The Markdown summary is truncated** at 100 actions and 50 problems, with a note, and escapes pipes. | Job summaries have size limits, and a broken table is worse than a short one. | Assistant |
| 17 | **Problem lines include the org, and errors print first.** | With about 20 orgs, you need to know which one, and what is most urgent. | Assistant |
| 18 | **Two environments:** `provisioning-plan` (no reviewers) and `provisioning-apply` (required reviewers). | The approval gate lives on the apply environment. | Assistant |
| 19 | **Each job has its own Entra federated credential subject,** and `GH_APP_PRIVATE_KEY` is scoped to the environments. | OIDC subjects differ per environment, and the key stays away from other workflows. | Assistant |
| 20 | **The plan hash reaches the apply step through an environment variable,** not by interpolating it into the shell. | Standard protection against injection in workflows. | Assistant |
| 21 | **`concurrency` group with no cancellation, and artifacts are uploaded `always()`.** | Never two runs at once, never kill a run mid-apply, and keep the evidence when it fails. | Assistant |
| 22 | **A plan with an `error` problem fails the plan job, which blocks apply.** | Fail closed. Conservative, at the cost of one bad org holding up the rest. | Assistant |
| 23 | **Orgs come from the `GHPROV_ORGS` repository variable,** not a config file. | No file to edit, consistent with "Entra is the interface". | Assistant |
| 24 | **Notifications are deferred.** Only the Actions job summary for now. | The channel isn't chosen yet (README open question 8). | Assistant |
| 25 | **Tests use fakes, and mutation checks confirmed the safety checks are guarded.** Breaking the hash check, the size limit, the confirmation, or read-only reads makes a test fail. | A safety test that can't fail proves nothing. | Assistant |
| 26 | **The org list accepts commas as well as spaces, and rejects invalid names** (letters, digits and hyphens, 1 to 39 characters, no leading or trailing hyphen). The check runs before any config, network call or write. | A comma was silently read as part of an org name, which dropped orgs behind a misleading error. A comma can never be in an org name, so splitting on it is unambiguous. Anything else stray is rejected, because guessing would manage fewer orgs than intended. | Owner (raised it), Assistant (split and validate, not reject commas) |

## Known limitations

- **Never run for real.** The workflow in particular has only been structure-tested.
- **"Already a member" matching is loose.** GitHub's exact 422 wording isn't confirmed (README open question 16).
- **Actions are pinned by tag, not SHA.** Pin to SHAs before production use.
- **One unreadable org blocks CI apply** (decision 22).
- **No removals, cancellations or demotions.** Findings only.
- **No notifications beyond the job summary.**

## Testing

```bash
.venv/bin/pytest tests/test_apply.py tests/test_cli_commands.py tests/test_pipeline.py tests/test_report.py tests/test_workflow.py
```

- [test_apply.py](../../../tests/test_apply.py): the engine with a fake writer: ordering, per-org stopping, skips, the size and hash checks, and the audit log.
- [test_cli_commands.py](../../../tests/test_cli_commands.py): each command through `CliRunner` with fake Entra and GitHub. It checks that `plan` and `status` never write, that `apply` writes only with a write client created after the checks, and the exit codes.
- [test_workflow.py](../../../tests/test_workflow.py): the workflow's safety structure (scheduled runs only plan, apply is gated and uses the hash, secrets aren't hardcoded).
