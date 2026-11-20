# Workflow templates

**These are templates, not active workflows.** GitHub only runs workflow files that live in `.github/workflows/` on a repository's default branch. Nothing in this folder runs. Someone has to copy a template into `.github/workflows/` when the project is ready to execute, and that step needs specific permissions.

| Template | What it does |
|---|---|
| [provision.yml](provision.yml) | An hourly **plan-only** run, and a manual **apply** run that waits for a reviewer's approval and refuses to run a plan that differs from the one reviewed. See [Running in GitHub Actions](../../README.md#running-in-github-actions) and [the apply README](../ghprov/apply/README.md). |

## Why these are templates and not live workflows

- **It acts on real people.** Once active, the workflow runs on a schedule, holds a GitHub App key that can invite people and promote them to org owner across about 20 orgs, and can send real emails. It must not go live before the prerequisites below exist.
- **Activating it is a privileged act.** GitHub deliberately blocks ordinary credentials from adding or changing files in `.github/workflows/`. Keeping the files here means the rest of the project can be pushed, reviewed and shared without anyone needing that privilege.
- **Whoever controls the file controls the secrets.** Anyone who can change a workflow on the default branch can change the commands it runs with the App key, including copying the key somewhere. The file placement is a security boundary, so it should be done on purpose, by the right people, and reviewed.

## Who should activate it

This is not a job for "whoever is available". Split it across roles, and avoid having one person do all of it.

| Role | What they do | Why them | What they need |
|---|---|---|---|
| **Workflow activator** (a repo admin or maintainer you trust) | Copies the template into `.github/workflows/` on a branch, opens a pull request, creates the two environments, and sets the variables and secrets | They need admin on the repo to configure environments, secrets and variables, and a credential with the workflow permission to push the file | Repo **Admin** role, and a credential with the **`workflow`** permission (see [Getting the permissions](#getting-the-permissions)) |
| **Second reviewer** (a different person) | Approves the pull request that adds the workflow, **and** is the required reviewer on the `provisioning-apply` environment | The person who writes the workflow should not be the only one who can approve it running. This is the human gate on every apply | Write access to the repo, and to be named a required reviewer on the environment |
| **Org owner of the repo's org** | Makes sure Actions is enabled for the repo and that the actions the workflow uses are allowed by the org's Actions policy (`actions/checkout`, `astral-sh/setup-uv`, `actions/upload-artifact`) | Org-wide Actions policy is an owner setting | Org owner role |
| **Identity team** | Creates the two Entra federated credentials for the app registration | They own the Entra app registration | Entra admin rights |
| **Owners of the managed orgs** | Install the GitHub App on each org | Only an org owner can install an App | Org owner role in each managed org |

Recommended guardrails once it's live: add a `CODEOWNERS` entry for `.github/workflows/` so changes to it need the second reviewer, and protect the default branch so nothing merges without review.

## Before you copy it

Don't activate the workflow until all of these are true. The [main README](../../README.md#running-in-github-actions) has the detail.

- [ ] The GitHub App is installed on every managed org, and `ghprov github check` passes.
- [ ] The Entra app registration is set up, and `ghprov entra check` passes.
- [ ] The identity team has created **two** federated credentials, one per environment:
  `repo:<owner>/<repo>:environment:provisioning-plan` and `repo:<owner>/<repo>:environment:provisioning-apply`.
- [ ] The repo has the environments `provisioning-plan` (no reviewers) and `provisioning-apply` (required reviewers, who are not the activator alone).
- [ ] The repository variables `ENTRA_TENANT_ID`, `ENTRA_CLIENT_ID`, `GH_APP_ID` and `GHPROV_ORGS` are set, and the secret `GH_APP_PRIVATE_KEY` is set on both environments.
- [ ] You have run `ghprov plan` locally and reviewed the output.

## Getting the permissions

### Repository access

- **Write** access is needed to push a branch, and **Admin** to create environments and set secrets and variables. Ask a repo admin or an org owner to add you (repo **Settings**, then **Collaborators and teams**), or to do the admin steps for you.

### The `workflow` permission (the one people miss)

To push a file under `.github/workflows/`, your **credential** needs the `workflow` permission. This is separate from your role on the repo:

> Scopes limit access for OAuth tokens. They do not grant any additional permission beyond that which the user already has.
>
> (GitHub docs, "Scopes for OAuth apps")

So even a repo admin gets rejected if their token lacks it. It is not something an admin can grant you in the repo settings. You add it to your own token:

| You push with | How to get it |
|---|---|
| **GitHub CLI** (`gh`) | Run `gh auth refresh -h github.com -s workflow`, finish the browser prompt, then check `gh auth status` lists `workflow`. Run `gh auth setup-git` so `git` uses these credentials |
| **Classic personal access token** | GitHub, **Settings**, **Developer settings**, **Personal access tokens**, **Tokens (classic)**. Generate a token with the **`repo`** and **`workflow`** scopes |
| **Fine-grained personal access token** | Select the repository, then under **Repository permissions** set **Contents** and **Workflows** to **Read and write**. Your org may require an admin to approve the token |
| **GitHub App** (only if automating this) | The App needs the **Workflows** repository permission, which is separate from **Contents** |

Two things trip people up afterwards:

1. **SAML SSO.** If the org enforces SSO, a personal access token must be authorized for it. Next to the token, choose **Configure SSO**, then **Authorize** the org. A token with the right scope is still refused until you do.
2. **A cached old token.** Git may keep using the old credential. On macOS, delete the stored `github.com` entry in Keychain Access, or run `gh auth setup-git` so `git` uses the GitHub CLI's credentials. Then push again and sign in with the new token.

Your organization may also restrict personal access tokens or require approval for them. If you can't create one, ask your org owner.

## Pushing without a push error

The error looks like this:

```
! [remote rejected] main -> main (refusing to allow a Personal Access Token to create or update workflow `.github/workflows/provision.yml` without `workflow` scope)
```

You may see "an OAuth App" or "a GitHub App" instead of "a Personal Access Token". It means a commit in the push adds or changes a file under `.github/workflows/`, and your credential lacks the permission above.

### Pushing this repository (you don't need the scope)

As long as **no commit in the push touches `.github/workflows/`**, an ordinary credential works. That is the point of keeping the templates here.

**Check before your first push.** If you ever committed the workflow into `.github/workflows/` and later moved it, the earlier commit is still part of what you'd push, so the push is still rejected. List the unpushed commits that touch it:

```bash
git log origin/main..HEAD --stat -- .github/workflows
```

If that prints anything, fix it before pushing. This rewrites **only commits you haven't pushed**, so it is safe in that case. It squashes them into one commit that no longer touches `.github/workflows/`. It assumes your branch is only *ahead* of `origin/main`, so run `git fetch origin` and `git status` first and check it says "ahead", not "diverged":

```bash
git fetch origin
git reset --soft origin/main     # undo the unpushed commits, keep all the changes staged
git add -A                       # includes moving the file to src/workflowtemplates/
git commit -m "Describe your change"
git log origin/main..HEAD --stat -- .github/workflows   # should print nothing now
git push
```

Never rewrite commits that are already pushed or shared.

Use a plain `git push`. Don't use `git push --mirror`, which also pushes non-branch refs. This repository contains `refs/agents/...` checkpoint refs, and some of them include the workflow file.

### Activating the workflow (this needs the scope)

Done by the **workflow activator**, with a credential that has the `workflow` permission:

```bash
git switch -c activate-provisioning-workflow
mkdir -p .github/workflows
cp src/workflowtemplates/provision.yml .github/workflows/provision.yml
git add .github/workflows/provision.yml
git commit -m "Activate the provisioning workflow"
git push -u origin activate-provisioning-workflow
```

Then open a pull request. The **second reviewer** approves it, and you merge. Nothing runs until the file is on the **default branch**, because scheduled runs and the manual "Run workflow" button only use the default branch.

If the push is rejected with the error above, add the `workflow` permission to your credential (the table above), authorize it for SSO, clear any cached credential, and push again.

**Alternative without a token scope:** a person with write access can create the file in the browser. In the repo, choose **Add file**, then **Create new file**, name it `.github/workflows/provision.yml`, paste the template, and commit to a branch. The web editor uses your signed-in session instead of a token, so the token-scope check doesn't apply. Your org's policies still do.

### Keeping the template and the live copy in sync

The template is the source of truth, and `tests/test_workflow.py` checks it. If you change the template, copy it over the live file again through a pull request. This should print nothing:

```bash
diff src/workflowtemplates/provision.yml .github/workflows/provision.yml
```

## Things to know

- **The workflow has never been run.** Its structure is tested, but a first real run needs watching: first plan-only runs, then the first approved apply.
- **Actions are pinned by version tag, not commit SHA.** Pin to SHAs before relying on this in production.
- **Don't activate it just to test the push.** Merging it starts the hourly plan-only schedule.
