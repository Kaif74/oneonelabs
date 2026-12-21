# Integration readiness

Integrations returns a local readiness result for each saved connection. Test
connection and Sync now use the same required inputs. A not-ready result tells
you what is missing, invalid, or unsupported; neither action calls a provider
before those local checks pass. A valid Custom or Webhook health URL can be
used without credentials.

Ready means the saved inputs are complete enough to try. It does not claim the
provider accepted the credentials, resolved publicly, or granted the needed
scopes. Test or Sync performs the existing destination and provider checks.
Saving a working connection and running Sync directly remains supported. Viewer
access remains read-only, and actions are always checked in the active workspace.

Config is public workspace metadata. Put tokens and passwords in the encrypted
Credentials inputs, not in Config, URL user info, or query/fragment parameters.
For an older entry with misplaced credentials, replace the affected Config
through the authenticated integration update and save the credentials separately.
Reads redact recognized secret fields and drop raw legacy transport diagnostics
without changing saved configuration or safe sync counters.
