# Identity sources (Entra adapter)

This package reads who should be in which GitHub org and team from Microsoft Entra ID, and turns it into a provider-neutral `DesiredState` ([models.py](../models.py)). It is read-only. It never talks to GitHub.

> **Status:** Built and tested against mocked Graph responses only. It has **not** been run against a real Entra tenant.

| File | Responsibility |
|---|---|
| [naming.py](naming.py) | Parses group names into org, role and team |
| [graph.py](graph.py) | Microsoft Graph HTTP client: auth header, paging, retries, errors |
| [auth.py](auth.py) | Entra credentials and settings (`ENTRA_*` environment variables) |
| [entra.py](entra.py) | `EntraSource`: discovers groups, reads members, builds `DesiredState` |

## Decisions

These were settled with the project owner before building.

| Topic | Decision |
|---|---|
| Group naming | `gh-<org>-members`, `gh-<org>-admins`, `gh-<org>-team-<slug>`. The slug must equal the GitHub team slug. |
| Disabled Entra accounts | Treated as removals. They never appear in desired membership. |
| Guest users | Excluded. Set `ENTRA_INCLUDE_GUESTS=true` to include them. |
| Email attribute to invite | Configurable through `ENTRA_EMAIL_ATTRIBUTE` (`mail` by default, or `userPrincipalName`). Undecided until we compare against the SAML `NameID` GitHub stores. |
| Credentials | GitHub Actions OIDC (federated credential) in CI. Client secret or certificate for local runs. |
| Teams | Start in `additive` mode (applies to the diff stage, not this package). |

## Behavior to know about

The adapter fails closed. When something looks wrong, it manages less, not more.

- **Malformed names are errors, not warnings:** A group like `gh-org-a-membres` starts with a configured org's prefix but isn't a valid name. The org is skipped, so a typo in the members group can't leave an org "managed" with only its admins, which would plan removals for everyone else. The message says why the name is invalid and what the valid names are. A `gh-` group for an org that isn't configured is only a warning.
- **Ambiguous names:** A group name that matches more than one configured org is reported as an error and every candidate org is skipped. We do not guess. (Example: orgs `a` and `a-team-b` with a group `gh-a-team-b-members`.)
- **Security groups only:** Microsoft 365 groups can be created by any user, so a user-made `gh-<org>-admins` group could grant admin access. Non-security groups are rejected and their org is skipped.
- **Duplicate group names:** Entra allows them. The org is skipped, and the error lists both group IDs.
- **Orgs need a members or admins group.** An org with only team groups is skipped, so a renamed or missing members group can't look like "remove everyone".
- **Orgs not in the result are not managed.** The diff must treat a missing org as "do nothing", never as "remove all members".
- **Any Graph error aborts the run** instead of returning partial data. Errors name the request (`GET <url>`), and member-read failures name the group and its ID. Gave-up retries say how many were made.
- **No manageable orgs at all** raises `EntraEmptyError`. Its message lists the orgs and prefix searched, the expected names, and every problem found.
- **Credential failures** (wrong secret, expired certificate, bad tenant, GitHub OIDC unavailable) raise `CredentialError`, with the Entra `AADSTS` code when there is one. Bad configuration lists each setting with its reason and never echoes values.
- Problems with severity `error` exclude their org. `ghprov entra check` exits non-zero when any exist.

### Known limitations

- **Non-user group members are not reported.** Members are read through `transitiveMembers/microsoft.graph.user`, so service principals and devices in a group are filtered out by Graph without any message.
- **Info and warning problems don't change the exit code.** `entra check` prints them all, but the future `plan` and `apply` commands must also print them, or disabled users, guests and users without email would go unnoticed.

## Before it can run for real

These steps need people outside this repo.

1. **Identity team: register the Entra app** with application permissions `GroupMember.Read.All` and `User.Read.All`, and grant admin consent. I believe `GroupMember.Read.All` also covers listing groups, but that is unconfirmed. If listing fails, add `Group.Read.All`.
2. **Identity team: add a federated credential** to the app for the GitHub repo and environment that will run the workflow. The subject must match that repo and environment exactly.
3. **Workflow:** The Actions job needs `permissions: id-token: write` for OIDC. The workflow doesn't exist yet.
4. **Create the Entra groups** following the naming convention, using security groups, not Microsoft 365 groups.
5. **Set environment variables:** `ENTRA_TENANT_ID` and `ENTRA_CLIENT_ID`, plus `ENTRA_CLIENT_SECRET` or `ENTRA_CERTIFICATE_PATH` for local runs. Optionally set `ENTRA_AUTH_METHOD` to `secret`, `certificate` or `github_oidc` if auto-detection picks the wrong one.
6. **Run the check** and fix every error it reports:

   ```bash
   GHPROV_ORGS="org-a org-b" .venv/bin/ghprov entra check
   ```

7. **Pick the matching attribute** by comparing an existing user's SAML identity in GitHub (`NameID`, username, emails) with their Entra `mail` and `userPrincipalName`. The client keeps all of them, so the choice is made later, in the diff.

## Testing

```bash
.venv/bin/pytest tests/test_naming.py tests/test_graph.py tests/test_auth.py tests/test_entra.py
```

Tests use a fake `GraphReader` for the adapter and `respx` for the HTTP client, so no tenant is needed.
