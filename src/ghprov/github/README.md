# GitHub client

Reads the current state of GitHub organizations and, only when explicitly enabled, performs membership writes. It is built on [githubkit](https://github.com/yanyongyu/githubkit), but the rest of the code only sees the interfaces in [base.py](base.py) and the models in [models.py](../models.py).

> **Status:** Built and tested against mocked GitHub responses only. It has **not** been run against a real GitHub organization or App. Scope is **provision-only**: invites, roles and team membership. There are no removals.

| File | Responsibility |
|---|---|
| [base.py](base.py) | `OrgReader` and `OrgWriter` interfaces |
| [app.py](app.py) | App settings (`GH_APP_*`), installation discovery, and one installation-authenticated client per org |
| [client.py](client.py) | `GitHubOrgs`: reads org state, performs guarded writes |
| [errors.py](errors.py) | GitHub exceptions, and the one place githubkit's exceptions are translated |

## What it reads

`fetch_actual(orgs, managed_teams)` returns an `ActualState` with, for each org:

- Members, with role (two REST list calls using `role=admin` and `role=member`).
- Pending and failed invitations (email, login, role, created time, failure reason).
- Teams with their numeric IDs. Team **members** are loaded only for the slugs in `managed_teams`, to keep API calls down.
- SAML identities per member, through GraphQL (`organization.samlIdentityProvider.externalIdentities`): `NameID`, username and emails. This is how existing members are matched to Entra people. **It assumes SAML SSO is configured on each organization.** With enterprise-level SAML the App cannot read these (see below).

Logins and emails are lowercased.

## What it writes

| Method | GitHub endpoint | Notes |
|---|---|---|
| `invite(org, email=, role=, team_ids=)` | `POST /orgs/{org}/invitations` | `team_ids` are **numeric** IDs (`ActualTeam.id`), not slugs |
| `set_role(org, login, role)` | `PUT /orgs/{org}/memberships/{login}` | For a non-member, GitHub sends an invitation instead |
| `add_to_team(org, slug, login)` | `PUT /orgs/{org}/teams/{slug}/memberships/{login}` | Adds as a `member` |

There is no remove, cancel or demote-to-nothing method yet, by design.

## Behavior to know about

- **Read-only by default.** Writes raise `WriteDisabledError` unless the client was created with `allow_writes=True`. Writes send emails and change access.
- **Writes are paced.** At least `write_interval` seconds (1.0 by default) between writes, because the invitation endpoints trigger notifications and GitHub rate-limits bursts.
- **Invitation cap.** GitHub allows 50 invitations per org per 24 hours (500 for orgs older than a month or on a paid plan). There is no API for the remaining quota, so hitting the cap raises `GitHubValidationError` with a hint naming the cap.
- **One failing org doesn't stop the rest.** An org that can't be read is skipped and reported as an `error` problem (`read_failed` or `app_not_installed`). It is absent from `ActualState.orgs`, and the diff must not plan for it.
- **Identity-read failures only warn.** If the SAML read fails, the org is still returned with an `identities_unavailable` warning. New invitations still work, but existing members can't be matched.
- **No org-level SAML provider** (`saml_not_configured` warning). This is what you'll see if SAML is configured on the enterprise, or if the App lacks the Members permission. The message says so. Invitations still work, but existing members can't be matched.
- **Missing teams are reported, never created** (`team_not_found`).
- **Suspicious results warn.** An org with no visible members (`no_members_visible`), or members but no linked SAML identities (`no_saml_identities`, usually because nobody has signed in through SSO yet), gets a warning that names the likely causes.
- **Errors say what failed.** They name the action, the request (`GET /orgs/x/members`), GitHub's own message and validation details, and a hint (for example, which App permission to check). Rate limits include the retry time. Unexpected response shapes say the API may have changed.
- **githubkit retries** once on a rate limit (after GitHub's suggested wait) and up to three times on 5xx errors. We don't add a second retry layer.

## Before it can run for real

1. **Create a GitHub App** with Organization permission **Members: read and write**. Confirm the minimal permission set (see the README's open questions).
2. **Make it installable on every org.** A private app can only be installed on its owner. Either make it public ("Any account"), which only changes who can install it, or create one app per org.
3. **Have an owner of each org install it.** Orgs without an installation are skipped and reported.
4. **Set environment variables:** `GH_APP_ID`, and either `GH_APP_PRIVATE_KEY` (the PEM contents, with newlines or literal `\n`) or `GH_APP_PRIVATE_KEY_PATH`. The prefix is `GH_APP_`, not `GITHUB_`, because GitHub Actions reserves `GITHUB_` for secret names.
5. **Run the read-only check and fix every error:**

   ```bash
   GHPROV_ORGS="org-a org-b" .venv/bin/ghprov github check
   ```

6. **Check the unverified assumptions** on a real org. They're listed in the README's open questions (#11 to #15), mainly which SAML level is configured, whether the App can read `externalIdentities`, and whether it sees concealed members. `ghprov github check` prints how many members have a linked SAML identity.

## Dependency notes

**githubkit and `httpx`.** githubkit currently emits a `DeprecationWarning` stating that its use of `httpx` is deprecated in favor of `httpx2`. This has no effect on current behavior. The test suite mocks HTTP traffic with `respx`, which targets `httpx`, so a future githubkit release that moves to `httpx2` may require a different mocking approach. Review the githubkit changelog and re-run the tests before upgrading it.

## Testing

```bash
.venv/bin/pytest tests/test_github_client.py tests/test_github_app.py
```

Tests mock GitHub with `respx` using full-schema payloads, because githubkit validates responses. The app tests generate a real RSA key and exercise the full chain: app JWT, installation discovery, installation token, then org reads using that token.
