# Operating ghprov

Setting it up, running it, and activating the workflow. The code assumes nothing here has been done yet: see [verify-before-handoff.md](verify-before-handoff.md) before trusting it.

## Setup

These steps need people outside this repo.

| Who | What |
|---|---|
| **Identity team** | Register an Entra app with application permissions `GroupMember.Read.All` and `User.Read.All`, and grant admin consent. (`GroupMember.Read.All` should also cover listing groups. If listing fails, add `Group.Read.All`.) Add federated credentials for the workflow (see [Running in GitHub Actions](#running-in-github-actions)). |
| **Whoever manages Entra groups** | Create **security** groups (not Microsoft 365 groups) named `gh-<org>-members`, `gh-<org>-admins` and `gh-<org>-team-<slug>`. The slug must equal the GitHub team slug. |
| **You** | Create a GitHub App with Organization permission **Members: read and write**. A private app can only be installed on its owner, so either make it public ("Any account", which only changes who can install it) or create one app per org. |
| **An owner of each managed org** | Install the App. Orgs without an installation are skipped and reported. |

Then set the environment variables (or put them in a `.env` file):

| Variable | Meaning |
|---|---|
| `ENTRA_TENANT_ID`, `ENTRA_CLIENT_ID` | The Entra app registration |
| `ENTRA_AUTH_METHOD` | `auto` (default), `secret`, `certificate` or `github_oidc` |
| `ENTRA_CLIENT_SECRET` or `ENTRA_CERTIFICATE_PATH` | Local credentials. In CI, GitHub Actions OIDC is used instead |
| `ENTRA_EMAIL_ATTRIBUTE` | `mail` (default) or `userPrincipalName`: which address to invite |
| `ENTRA_INCLUDE_GUESTS` | `true` to include guest users (default false) |
| `GH_APP_ID` | The App's ID |
| `GH_APP_PRIVATE_KEY` or `GH_APP_PRIVATE_KEY_PATH` | The PEM contents (newlines or literal `\n`), or a path to it |
| `GHPROV_ORGS` | Orgs to manage, separated by spaces or commas |
| `GHPROV_MAX_INVITES_PER_ORG` | Invitations per org per run. Default 50, 0 for no cap |
| `GHPROV_MAX_ACTIONS` | `apply` refuses a bigger plan. Default 100, 0 for no limit |
| `GHPROV_PLAN_PROMOTIONS` | `true` to plan member-to-owner promotions instead of reporting them |

## Running it

```bash
uv sync
export GHPROV_ORGS="org-a org-b"
uv run ghprov check                          # can we reach Entra and each org? Fix every error first
uv run ghprov plan                           # what would change (read-only)
uv run ghprov plan --json plan.json          # and save it
uv run ghprov apply --audit-log audit.jsonl  # plan, safety checks, confirm, then write
uv run ghprov status                         # pending and failed invitations, with their age
uv run ghprov match                          # GitHub vs Entra, side by side, when a match fails
```

| Command | What it does |
|---|---|
| `check` | Reads Entra, then GitHub, and prints what it found. Both are always checked, so one failure doesn't hide the other. Read-only. |
| `plan` | Reads both and prints the plan and every problem. Read-only. `--json`, `--summary` and `--github-output` write the plan, a Markdown summary and Actions outputs. |
| `apply` | Plans again, then checks the plan hash (`--expect-plan-hash`), the size (`--max-actions`), and asks for confirmation (unless `--yes`), and only then writes. `--audit-log` records each action. |
| `status` | Pending and failed invitations per org. Read-only. |
| `match` | What GitHub holds for each member next to what Entra has, with hints. Read-only. `--all`, `--login <gh-login>` and `--person <email, UPN or object ID>` widen or narrow it. |

**Exit codes:** `0` success. `1` the run finished but something is wrong (an org couldn't be read, or an action failed). `2` the run was refused or failed outright (bad config, a changed plan, a plan over the limit).

**When an action fails,** the rest of that org's actions are marked `not_attempted`, and other orgs continue. An invite GitHub rejects because the person is already a member is a `skipped`.

**The audit log** is one JSON object per line, appended as each action happens, so a crash mid-run still leaves a record. `result` is `ok`, `skipped`, `failed` or `not_attempted`. It contains emails and logins and never a secret:

```json
{"time":"2026-11-20T12:00:03Z","org":"org-a","kind":"invite","person_id":"<entra object id>","target":"jane@corp.com","result":"ok","detail":"invitation 42"}
```

## Diagnosing a failed match

`ghprov match --org org-a` prints, for each org, a summary (members, how many have a linked SAML identity, how many matched, how many identifiers look like emails) and then only the rows that need attention. It reads exactly as `plan` does, using the planner's own matching code, so it can't disagree with the plan.

```
org-a: 5 GitHub member(s), 4 with a linked SAML identity, 1 matched to an Entra person.
  Identifiers on GitHub: 2 email-like, 2 not email-like.

GitHub members:
  sam-gh (member): not matched
      GitHub holds: NameID=e1002
      None of the values is email-like, so Oracle may be sending an ID instead of the email or UPN.
```

| Hint | Likely cause | What to do |
|---|---|---|
| None of the values is email-like | Oracle sends an ID (an employee ID, say) as the `NameID` | Ask the identity team to send the email or UPN. Matching another attribute is a code change |
| Equals the part before the `@` | Oracle sends a username | Same |
| Same name, different domain or alias | Oracle's address differs from Entra's `mail` and UPN | Compare the two with the identity team and align them |
| No Entra person has any of these values | The member isn't in the Entra groups | Add them, or ignore them if they aren't meant to be managed |
| No linked SAML identity | They haven't signed in through SSO, or it's a bot or an account outside SSO | Nothing to fix for bots. Others need to sign in once |
| Invited, and has not accepted yet | Not a mismatch | Wait, or check `ghprov status` |

The hints are for you. They never affect matching.

## Running in GitHub Actions

The workflow is a **template**: [provision.yml](../src/workflowtemplates/provision.yml). It does nothing until someone copies it into `.github/workflows/` ([Activating the workflow](#activating-the-workflow)). It has two jobs:

| Job | Runs | Does |
|---|---|---|
| `plan` | Every hour, and on manual start | `ghprov plan`: writes the plan to the job summary and exposes `has_changes` and `plan_hash`. Never writes to GitHub |
| `apply` | Only on a **manual** start with "apply" checked, and only if the plan has changes | Waits for a reviewer to approve the `provisioning-apply` environment, then runs `ghprov apply --expect-plan-hash`. Refuses if the re-plan differs from the reviewed plan. Uploads the audit log |

Set up:

1. **Create two environments:** `provisioning-plan` (no reviewers) and `provisioning-apply` (**required reviewers**: the approval gate).
2. **Set repository variables:** `ENTRA_TENANT_ID`, `ENTRA_CLIENT_ID`, `GH_APP_ID` and `GHPROV_ORGS`.
3. **Set the secret `GH_APP_PRIVATE_KEY`** on both environments, not the whole repo, to keep it from other workflows.
4. **Ask the identity team for two federated credentials** on the Entra app, one per job, because each job's OIDC token has a different subject:
   - `repo:<owner>/<repo>:environment:provisioning-plan`
   - `repo:<owner>/<repo>:environment:provisioning-apply`
5. **Review the first plans** for a couple of weeks before ever applying.

Things to know:

- A plan with an `error` problem fails the `plan` job, which blocks `apply`. Fix it, or remove that org from `GHPROV_ORGS`. One unreadable org holds up all orgs.
- The audit log and plan JSON are run artifacts containing emails and logins, so they follow your artifact retention settings.
- Actions are pinned by version tag, not commit SHA. Pin to SHAs before relying on this in production.
- The workflow has never run. A test checks its structure (scheduled runs only plan, apply is gated and uses the hash, secrets aren't hardcoded), but that can't prove it executes.

## Activating the workflow

GitHub only runs workflow files in `.github/workflows/` on the default branch, so the template does nothing until it's copied there. Activating it is a privileged act, on purpose: it runs on a schedule with an App key that can invite people and promote them to owner across about 20 orgs, and whoever can change the file can change what runs with that key. Keeping it out of `.github/workflows/` also means the rest of the project can be pushed and reviewed without anyone needing that privilege.

### Who does what

Split this across roles. Don't let one person do all of it.

| Role | Does | Needs |
|---|---|---|
| **Workflow activator** (a trusted repo admin) | Copies the template in on a branch, opens a pull request, creates the environments, sets variables and secrets | Repo **Admin**, and a credential with the **`workflow`** permission |
| **Second reviewer** (a different person) | Approves that pull request, **and** is the required reviewer on `provisioning-apply` | Write access, and to be named a required reviewer. The person who writes the workflow shouldn't be the only one who can approve it running |
| **Org owner of the repo's org** | Ensures Actions is enabled and the actions used (`actions/checkout`, `astral-sh/setup-uv`, `actions/upload-artifact`) are allowed | Org owner role |
| **Identity team** | Creates the two federated credentials | Entra admin rights |
| **Owners of the managed orgs** | Install the GitHub App | Org owner role in each org |

Once it's live, add a `CODEOWNERS` entry for `.github/workflows/` so changes need the second reviewer, and protect the default branch.

### Before you copy it

- [ ] The App is installed on every managed org, and `ghprov check` passes.
- [ ] The identity team has created **both** federated credentials.
- [ ] The two environments exist, and the reviewers on `provisioning-apply` aren't the activator alone.
- [ ] The variables and the `GH_APP_PRIVATE_KEY` secret are set.
- [ ] You have run `ghprov plan` locally and reviewed the output.

### Getting the `workflow` permission

To push a file under `.github/workflows/`, your **credential** needs the `workflow` permission. It's separate from your role on the repo, so even a repo admin is rejected without it, and an admin can't grant it in repo settings. You add it to your own credential:

| You push with | How to get it |
|---|---|
| **GitHub CLI** | `gh auth refresh -h github.com -s workflow`, finish the browser prompt, check `gh auth status` lists `workflow`, then run `gh auth setup-git` |
| **Classic personal access token** | Settings, Developer settings, Tokens (classic). Generate one with the **`repo`** and **`workflow`** scopes |
| **Fine-grained personal access token** | Select the repo, then set **Contents** and **Workflows** to **Read and write**. Your org may need an admin to approve it |
| **GitHub App** (if automating this) | Needs the **Workflows** repository permission, separate from **Contents** |

Two things trip people up afterwards:

1. **SAML SSO.** If the org enforces SSO, authorize the token for it (next to the token, **Configure SSO**, then **Authorize**). A token with the right scope is refused until you do.
2. **A cached old token.** On macOS, delete the stored `github.com` entry in Keychain Access, or run `gh auth setup-git`, then push again.

### The push error

```
! [remote rejected] main -> main (refusing to allow a Personal Access Token to create or update workflow `.github/workflows/provision.yml` without `workflow` scope)
```

("An OAuth App" or "a GitHub App" may appear instead.) A commit in the push adds or changes a file under `.github/workflows/`, and your credential lacks the permission above.

**Pushing this repository needs no scope,** as long as no commit in the push touches `.github/workflows/`. If you ever committed the workflow there and later moved it, the earlier commit is still in what you'd push. Check:

```bash
git log origin/main..HEAD --stat -- .github/workflows
```

If that prints anything, squash your **unpushed** commits (never rewrite pushed ones). Run `git fetch origin` and `git status` first and confirm the branch is only *ahead*, not *diverged*:

```bash
git fetch origin
git reset --soft origin/main     # undo the unpushed commits, keep the changes staged
git add -A
git commit -m "Describe your change"
git log origin/main..HEAD --stat -- .github/workflows   # should print nothing now
git push
```

Use a plain `git push`, not `--mirror`, which also pushes non-branch refs that may include the workflow file.

**Activating** (the workflow activator, with the `workflow` permission):

```bash
git switch -c activate-provisioning-workflow
mkdir -p .github/workflows
cp src/workflowtemplates/provision.yml .github/workflows/provision.yml
git add .github/workflows/provision.yml
git commit -m "Activate the provisioning workflow"
git push -u origin activate-provisioning-workflow
```

Open a pull request, have the second reviewer approve it, and merge. Nothing runs until the file is on the default branch. **Without a token scope:** create the file in the browser (**Add file**, **Create new file**, `.github/workflows/provision.yml`, paste the template, commit to a branch). The web editor uses your session, not a token. Your org's policies still apply.

The template is the source of truth, and `tests/test_workflow.py` checks it. After changing it, copy it over the live file through a pull request. This should print nothing:

```bash
diff src/workflowtemplates/provision.yml .github/workflows/provision.yml
```

Don't activate it just to test the push: merging it starts the hourly plan-only schedule.
