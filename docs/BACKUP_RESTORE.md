# Encrypted backup and restoration

This document is the operator guide for the portable local backup tooling added with
`backend/app/backup`. It covers what is captured, how the archive is encrypted, the exact
create/restore procedure, consistency guarantees, recovery-key custody, retention, failure
handling and the work still required for AWS S3 off-host delivery.

The tooling is part of the released backend image (`python -m app.backup`) and the
`backup` Compose service. It creates a PostgreSQL custom-format dump and an encrypted
archive, and restores into a freshly created PostgreSQL database and storage directory.

## Supported storage backends

| State | Backend | Backup support |
| --- | --- | --- |
| Installation database | PostgreSQL 16 + pgvector (Compose) | Yes, `pg_dump`/`pg_restore` custom format |
| Knowledge uploads and retained failed-job sources | Local filesystem (`knowledge_storage` volume) | Yes, gzip tar tree inside the encrypted payload |
| Application encryption key | `ONEONE_SECRET_KEY` environment secret | Yes, stored inside the encrypted payload |
| Published releases, conversations, transcripts, agents, provider credentials | PostgreSQL | Yes |
| Redis sessions, tickets, leases, rate-limit counters | Redis | No; rebuildable runtime state |
| Legacy recording links (`calls.recording_url`) | Provider-side URL | The archive contains the database field only |
| Private call recordings | Filesystem media inside the knowledge storage tree by default; metadata in PostgreSQL | Yes, on the default filesystem backend. S3-backed media is not archived locally |
| Licensing-service private signing keys | Separate service boundary | Never imported; only customer installation artifacts belong here |

The archive format is versioned (`backup_format_version: 1`) and database-agnostic within
the supported PostgreSQL major. SQLite is development-only and is rejected by the tooling.

## What is in a backup

A `.oneone` archive has three layers:

1. **Outer container** — ASCII magic `ONEONE-BACKUP`, a 4-byte header length, a small
   non-secret JSON header, then the encrypted payload. The header records the container
   version, cipher, tool marker, creation time, application version, migration revision and
   a base64 recovery envelope. It never contains customer content, provider keys, the
   application key or the passphrase.
2. **Recovery envelope** — the payload is encrypted to a fresh random age X25519 identity.
   That identity is wrapped with the operator passphrase using age passphrase mode
   (scrypt + ChaCha20-Poly1305) and stored in the header. All cryptography is provided by
   the maintained `age` implementation (`pyrage`); there is no custom cipher.
3. **Plaintext bundle** (only ever readable after decryption) — a JSON manifest followed by
   these required artifacts:
   - `database` — `pg_dump --format=custom --no-owner --no-privileges`
   - `knowledge-storage` — gzip tar of the private storage tree, including Unicode and
     space-containing names
   - `secrets/application-secret-key` — the exact `ONEONE_SECRET_KEY` value
   - `configuration` — non-secret installation settings such as limits, allowed hosts and
     model names

The manifest records the application version, PostgreSQL server/client versions, the
**dynamically read** `alembic_version` revision, capture timestamps, activity counts
(including document-job, index-build and active campaign-dispatch jobs), artifact sizes and
SHA-256 digests, expected row counts, published-release IDs/digests and a bounded sample of
stored-file digests. When
the installation has a licensing identity, the manifest also records the source
`installation.id` and non-secret clock/entitlement metadata (last observation, anomaly,
rotation and current entitlement id/expiry). Integrity is authenticated at the container
layer, and each artifact is size- and SHA-256-checked again on read.

Identity metadata is non-secret: it carries no signed entitlement, activation token, public
or private key. The signed entitlement and the clock state travel inside the database dump.
Licensing-service private signing keys are never part of a customer backup.

Environment-only secrets are **not** copied: database passwords, Redis URL, SMTP
credentials, Twilio/Telnyx keys, the voice-worker service secret and any licensing-signing
material must be provisioned separately on the target. Encrypted customer provider
credentials inside PostgreSQL are preserved and become usable again when the restored
application key is used.

## Recovery-key custody and loss

- The recovery passphrase is the only credential needed to decrypt the archive. Store it
  separately from the backup (different device/manager) with at least two trusted copies.
- The application encryption key (`ONEONE_SECRET_KEY`) is inside the encrypted payload, so
  a lost passphrase makes both the backup and the credentials inside it unrecoverable.
  There is no backdoor, escrow or provider recovery.
- Losing the passphrase means losing the ability to decrypt customer provider credentials
  and to restore the installation. Keep the existing deployment's `ONEONE_SECRET_KEY`
  backed up separately as well; it is the only way to read credentials from an older
  database dump that has no matching archive.
- Rotation of `ONEONE_SECRET_KEY` is **not** a credential-rotation procedure. It makes
  previously stored credentials unreadable. Provider credential rotation replaces the
  customer's provider API key while keeping the installation key.

Protected inputs:

- passphrase: `--passphrase-file` (0600, first line) or an interactive terminal prompt;
- PostgreSQL URL: `ONEONE_DATABASE_URL` or `--database-url-file`; never a command argument;
- application key: `ONEONE_SECRET_KEY` in the environment (for capture only).

Passwords and decrypted contents are never written to logs or handed to child processes on
the command line. `pg_dump`/`pg_restore` receive credentials through a temporary
`PGPASSFILE` that is removed afterwards.

## Consistency procedure

PostgreSQL gives the database dump a single consistent snapshot. The storage tree is a
separate filesystem, so the two stores are made consistent by a short bounded maintenance
window: pause campaigns, stop API admission, drain voice sessions and let in-flight
knowledge and recording jobs finish, then capture. No new API write is accepted while the dump runs.

`create` refuses to run when `runtime_sessions.status='active'`, `knowledge_jobs.status`
is `queued`/`running`, `knowledge_index_jobs.status` is `queued`/`running`, a call is
`in_progress`, an `outbound_campaigns` row is `running`, or a campaign dispatch job is
`queued`/`claimed`/`dialing`/`accepted`/`ambiguous`, or a recording job is
`queued`/`running`.
`--allow-in-flight` captures anyway and records the counts. Restore quarantines captured
in-flight work **unconditionally**, whether or not the flag was used; the flag only relaxes
the capture-time gate and downgrades row-count/release drift to warnings. Capture also
re-reads the installation identity after the dump and refuses the archive if an identity
rotation or activation raced the capture.

Recommended sequence (Compose): pause campaigns in the UI first, and let queued
recording transfers/deletions finish. Resolve any failed cleanup separately; the
backup retains its intent but cannot complete provider deletion without credentials.

```powershell
# 1. Stop new UI/API writes.
docker compose stop frontend backend
# Prevent durable dispatch/recovery from admitting new calls or scheduling media work.
docker compose stop campaign-worker campaign-recovery recording-recovery

# 2. Drain voice workers; SIGTERM stops admission and lets active calls finish.
docker compose stop -t 180 voice-worker-a voice-worker-b

# 3. Let document and index-build jobs finish, then stop the workers and recovery loop.
#    knowledge-worker serves both job kinds; no separate index worker exists.
docker compose stop -t 600 knowledge-worker knowledge-recovery recording-worker

# 4. Confirm the database is idle and capture.
# preflight exits 6 when in-flight or dispatch-capable work remains.
docker compose --profile backup run --rm backup preflight --wait-idle 300 --json
docker compose --profile backup run --rm backup create `
  --passphrase-file /backup-secrets/passphrase --retain 7 --label "before-upgrade" --json

# 5. Restart the installation.
docker compose up -d
```

Expected downtime is the time to drain voice sessions plus the database dump; it is
bounded by `ONEONE_VOICE_WORKER_DRAIN_SECONDS` (default 30) and the dump size. Voice
sessions that do not finish within the drain deadline are ended and their transcripts are
preserved. Business tool calls already executed are never repeated by backup/restore.

Consistency guarantees:

- the database rows are a single recoverable snapshot; the storage tree is captured after
  writers stop, so every file referenced by the captured database exists in the archive;
- `ONEONE_KNOWLEDGE_STORAGE_DIR` must exist; capture fails if the database references
  stored sources but the directory contains no files;
- a process crash between writing an upload and committing its job can leave an
  unreferenced storage file; it is captured harmlessly;
- Redis leases/tickets are intentionally not captured; restored runtime and knowledge rows
  are quarantined (below) rather than resumed.

## Create

On the live installation (Compose, from the repository root):

```powershell
Copy-Item .env.example .env   # once, then set required secrets
New-Item -ItemType Directory -Force backup-secrets,restore-secrets,backups | Out-Null
# Put the recovery passphrase on one line in backup-secrets/passphrase (0600).
docker compose --profile backup run --rm backup create `
  --passphrase-file /backup-secrets/passphrase --retain 7 --json
```

The archive appears in `ONEONE_BACKUP_HOST_DIR` (default `./backups`) as
`oneone-backup-<UTC>-<random>.oneone`, mode 0600. `--output` allows a different filename;
spaces and Unicode are supported. The container runs as root, so on a Linux host the
mounted backup, passphrase and restore-secret directories and the restored key are
root-owned; read them with `sudo`/`docker` or `chown` them to the operator before use.
The Compose project also builds its own service image tag, so the tooling always matches
the backend source in this checkout rather than a stale local tag.

Outside Compose, with `pg_dump`/`pg_restore` on `PATH`:

```powershell
cd backend
$env:ONEONE_DATABASE_URL='postgresql+psycopg://oneone_app:...@127.0.0.1:5432/oneone'
$env:ONEONE_SECRET_KEY='<current installation key>'
uv run python -m app.backup create --backup-dir .\backups --passphrase-file .\backup-secrets\passphrase
```

## Verify and inspect

```powershell
# Full authentication, decryption and artifact digest check; --deep also lists the dump TOC.
docker compose --profile backup run --rm backup verify /backups/<archive>.oneone `
  --deep --passphrase-file /backup-secrets/passphrase --json

# Non-secret outer header only (no passphrase prompt).
docker compose --profile backup run --rm backup inspect /backups/<archive>.oneone --public --json

# Authenticated safe manifest metadata.
docker compose --profile backup run --rm backup inspect /backups/<archive>.oneone `
  --passphrase-file /backup-secrets/passphrase --json
```

`inspect` and `verify` print sizes, hashes, migration revision, row counts and release
counts; they never print the application key, provider keys or decrypted file contents.

## Restore into a fresh installation

A restore requires an empty PostgreSQL database and an empty storage directory. Use a new
Compose project so nothing touches the source installation, unique ports, its own database
and its own storage volume.

```powershell
# 1. Create a target env file with a different project, port, DB password and frontend URL.
Copy-Item .env.example .env.restore
#    Set POSTGRES_DB/ONEONE_APP_DB_PASSWORD/ONEONE_SECRET_KEY as placeholders for now;
#    the restore writes the real key to restore-secrets/oneone-secret-key.

# 2. Start only the fresh database (creates the runtime role and empty schema).
docker compose -p oneone-restore --env-file .env.restore up -d db

# 3. Restore the archive. The target DB must be empty.
#    --expected-installation-id asserts the intended deployment identity; a
#    mismatch fails before anything is changed unless --allow-identity-change
#    is also passed for an explicit replacement.
docker compose -p oneone-restore --env-file .env.restore --profile backup run --rm backup restore `
  "/backups/<archive>.oneone" `
  --storage-dir /app/knowledge-storage `
  --secret-key-out /restore-secrets/oneone-secret-key `
  --runtime-role oneone_app `
  --expected-installation-id inst_<source installation id> `
  --passphrase-file /backup-secrets/passphrase --json

# 4. Load the restored application key and start the target stack.
$env:ONEONE_SECRET_KEY = (Get-Content restore-secrets/oneone-secret-key -Raw).Trim()
docker compose -p oneone-restore --env-file .env.restore up -d --build
```

The restore verifies the archive before applying anything, refuses non-empty targets,
runs `pg_restore --single-transaction --exit-on-error`, quarantines captured in-flight
rows, installs files with 0600/0700 permissions, writes the application key with 0600, and
then compares restored row counts, published-release digests, a storage-file digest sample
and provider-credential decryption. If a stored credential cannot be decrypted it reports
the failure (counts only) and exits non-zero while telling the operator to confirm the
application is using the restored key.

## Installation identity and recovery contract

The archive is bound to the source installation:

| Situation | Behaviour |
| --- | --- |
| Archive has an identity, no `--expected-installation-id` | Fresh recovery of the same installation: the identity, signed entitlement and clock high-water mark are restored unchanged. |
| `--expected-installation-id` matches the archive | Same as above, with an explicit assertion; the report records `action="preserved"`. |
| `--expected-installation-id` differs, without `--allow-identity-change` | Exit 2 (`CompatibilityError`) **before** any target change. |
| `--expected-installation-id` differs, with `--allow-identity-change` | Explicit replacement: the restored database is pointed at the expected identity, `previous_installation_id` records the archive identity, the entitlement pointer is cleared and the clock observation is preserved. The report records `action="replaced"`. |
| Archive predates identity metadata | Restored through the compatibility path with a warning; `--expected-installation-id` is not applied. |

Invariants preserved by both paths:

* the signed entitlement rows are never rewritten, so an offline entitlement keeps its
  original signature;
* `last_observed_at` never moves backwards, and a replacement keeps the high-water mark, so
  a restore or identity change cannot reset an expired pass or extend one;
* a replacement clears the old entitlement pointer so the previous pass cannot verify under
  the new identity;
* private licensing signing keys are never read, recorded or restored.

Restored in-flight work is quarantined, never replayed:

| Captured state | Restored state |
| --- | --- |
| `runtime_sessions.status='active'` | `ended`, `ended_at` set, voice ownership cleared |
| `knowledge_jobs` `queued`/`running` | `failed` with "Interrupted by backup restore; review and retry manually" |
| `knowledge_index_jobs` `queued`/`running` | `failed`, lease/claim/dispatch cleared |
| `knowledge_index_versions.status='building'` | `failed`; copied document/chunk rows removed |
| `knowledge_indexes.building_job_id` | cleared; ready versions and the active pointer untouched |
| `calls.status='in_progress'` | `interrupted`, `ended_at` set |
| `outbound_campaigns.status='running'` | `paused`, `pause_reason='restore'` |
| `campaign_dispatch_jobs` `queued`/`claimed`/`dialing`/`accepted`/`ambiguous` | `blocked`, `pause_reason='restore_review'`, claim/lease cleared |
| active campaign attempts | `ambiguous`; terminal attempts unchanged |
| contacts with an active attempt | `ambiguous` (not eligible for automatic redial) |
| `campaign_contacts.status='in_progress'` | `interrupted` (legacy state) |
| active conversations | `outcome='Interrupted by restore'` when still "In progress" |
| unconsumed `installation_setup_codes` | deleted, so a captured setup code cannot be claimed |

The installation-administrator binding (`installation_administrator`) is ordinary
database state and survives restore unchanged, so the restored installation keeps
its designated administrator. Only outstanding one-time setup codes are discarded;
issue a fresh code after a restore if the administrator needs to change.

The knowledge recovery loop only republishes `queued`/`running` rows, so a restored
installation cannot automatically repeat indexing, an index build, tool calls or outbound
dispatch. A workspace whose build was interrupted keeps serving its previous ready version
(or the live draft) and is rebuilt only when an operator requests a new build. Campaign
recovery likewise never re-publishes blocked jobs or ambiguous attempts: an operator must
review the carrier state and explicitly resume the campaign before restored work can dial.
Quarantine is idempotent; a repeated restore pass does not double-count or reopen terminal
records.

## Compatibility

Identity and format compatibility:

- An archive captured from a licensing-capable installation records
  `installation.id`. Restoring it into a target that declares a different
  identity requires `--allow-identity-change`, which performs an explicit
  replacement (see above). An archive with no identity metadata is a legacy
  format and restores through the documented compatibility path with a warning.
- `backup_format_version` must be `1`; unknown container or manifest versions are rejected.
- The migration revision is read from `alembic_version` at capture time, never hard-coded.
  Restore accepts an exact revision match by default. If the archive is from a known
  ancestor revision, pass `--upgrade-schema` to restore and then run `alembic upgrade head`
  in the same operation. A revision newer than the local head is rejected.
- `pg_dump`/`pg_restore` major must match the PostgreSQL server major. The released image
  installs client 16 for the Compose PostgreSQL 16 database; install the matching client
  major for other deployments.
- Target database, migration head and storage requirements are checked before any change;
  identity compatibility is checked before the destructive restore as well.

## Retention

`create --retain N` and `python -m app.backup prune --keep N` remove only regular files
whose name matches the tool pattern **and** whose authenticated header identifies this
tooling. Unrelated files, foreign archives and directories are never deleted. Retention
runs only after the new archive is fully written and verified. `--retain 0` disables pruning
during create; `prune --keep 0` removes all tool-owned archives.

## Storage space

Budget approximately:

- free space in the backup directory: staging holds the dump and storage tar, then the
  assembled bundle and the encrypted `.pending` archive, so peak use is roughly **2×
  (dump + tree)**; `create` checks free space before assembling the bundle and adds
  16 MiB headroom;
- free space on the target storage filesystem: the uncompressed storage tree plus at
  least 16 MiB headroom, checked before extraction;
- free space on the target PostgreSQL filesystem: at least the restored database size. The
  target database is created empty and grows during `pg_restore`; monitor the volume.

## Failure handling

| Failure | Behavior |
| --- | --- |
| Wrong passphrase | Exit 3, no plaintext written, no staging left behind |
| Truncated or tampered archive | Exit 4, integrity check fails before any target change |
| Missing/corrupt artifact | Exit 4 during verification |
| Unsupported format/container version | Exit 2 before decryption |
| Unknown or newer migration revision | Exit 2 before target changes |
| Archive identity differs and `--allow-identity-change` is absent | Exit 2 (`CompatibilityError`) before target changes |
| Archive has no identity metadata | Legacy compatibility path; restore continues with a warning |
| Restored clock observation moved backwards | Exit 5 after restore; drop and recreate the target and use a consistent archive |
| Replacement restore retained the old entitlement pointer | Exit 5 after restore; drop and recreate the target and retry |
| Target database not empty | Exit 5, existing data untouched |
| Insufficient storage | Exit 1 before extraction, with the required/free byte counts |
| Preflight not ready | Exit 6 when runtime/knowledge work or dispatch-capable calls/campaigns remain |
| Interrupted create | Partial staging and `.pending` files are removed; no complete archive appears |
| `pg_restore` failure | Single transaction; empty target remains empty |
| Credential decryption failure after restore | Exit 5 with counts only; verify `ONEONE_SECRET_KEY`, then drop/recreate the target and retry |
| Database restored but file installation failed | Clear diagnostic; no auto-retry against a non-empty target |

Never rerun a restore into a database that already has data. Drop and recreate the target
database, then retry.

## Remaining work: AWS S3 and cloud acceptance

This foundation is deliberately local and portable. It does **not** implement:

- off-host delivery to AWS S3, S3 server-side encryption/KMS, bucket policies or lifecycle
  rules;
- instance-role qualification, IAM least-privilege review, VPC endpoints or cross-region
  copy;
- snapshot-consistent capture of a live multi-instance installation without the drain
  window documented above;
- automated backups for S3 recording media, recording roots outside the archived storage
  tree, and provider-side media. The default filesystem recording directory is included
  in the encrypted archive;
- licensing-service artifacts beyond customer-visible files (no private signing keys).

The `create` command already produces a single self-contained encrypted file, so an S3
delivery layer can upload it unchanged after a successful local verification and retention
run. Cloud acceptance must still cover IAM, KMS, integrity of the uploaded object,
multi-tenant key custody and restore in an isolated environment.

## Verification

Deterministic checks (no Docker required):

```powershell
cd backend
uv run pytest tests/test_backup_format.py tests/test_backup_database.py tests/test_backup_service.py -p no:cacheprovider
uv run ruff check app tests ../scripts
```

End-to-end PostgreSQL acceptance on disposable containers:

```powershell
docker build --load -t oneone-backup-review:local backend
backend/.venv/Scripts/python.exe scripts/smoke_backup_restore.py
```

The harness creates two `pgvector/pgvector:pg16` containers on a private network, migrates
and seeds synthetic content (including a licensing identity, a synthetic entitlement, a
ready index version and an interrupted index build), creates and verifies an encrypted
archive, exercises wrong credentials/truncation/tampering and an identity-mismatch refusal,
restores into a fresh target and proves login, agent configuration, published-release
identity, knowledge retrieval, conversations, stored-file integrity, encrypted
provider-credential usability, preserved installation identity/entitlement/clock state, and
index-build quarantine. It prints measured sizes and durations and cleans up unless
`--keep` is passed. See [verification notes](VERIFICATION.md) for recorded results.
