# Confirm a workspace data purge

Settings → Data & privacy shows the exact confirmation phrase for the active
workspace. Choose the deletion scope and enter the full, case-sensitive
`PURGE <workspace>` phrase shown. The bare name, different case, extra spaces,
and a different workspace name do not count as confirmation.

For existing authorized clients of `POST /api/v1/data/purge`, use the literal
`purge_confirmation_phrase` returned by `GET /api/v1/data/retention`. The phrase
uses the workspace name on one line (or its slug if the stored name is blank).
Older clients that send a bare name or a normalized/lowercase phrase must update.

The browser also sends the retention response's `workspace_id` as the expected
target. The API rejects a mismatch with `409`, even if both workspaces have the
same name. Older exact-phrase clients may omit this field; it never selects or
authorizes a workspace. Server-side role, tenant and scope checks still apply.
This confirmation is an intent check, not an authorization credential.

