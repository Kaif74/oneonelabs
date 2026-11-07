#!/usr/bin/env bash
# Restore a OneOne Labs PostgreSQL custom-format dump.
#
# Usage:
#   ONEONE_DATABASE_URL='postgresql+psycopg://user:pass@host:5432/db' \
#     ./scripts/restore.sh --yes DUMP_FILE
#
# Use --clean only when you intend to drop existing objects in the target.
set -euo pipefail

umask 077

usage() {
  cat <<'EOF'
Usage: ONEONE_DATABASE_URL=postgresql+psycopg://... scripts/restore.sh [--clean] --yes DUMP_FILE

Restores a custom-format dump created by scripts/backup.sh.

  --clean   Drop existing objects before restoring (DESTRUCTIVE; requires --yes).
  --yes     Confirm that you intend to write to the target database.
  -h, --help

The target database must already exist and must have the pgvector extension
available (use the pgvector/pgvector:pg16 image). The script refuses to restore
into a non-empty database unless --clean is supplied, and always requires --yes.
EOF
}

die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

clean=false
confirmed=false
dump_file=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --clean)
      clean=true
      shift
      ;;
    --yes)
      confirmed=true
      shift
      ;;
    -h | --help)
      usage
      exit 0
      ;;
    --)
      shift
      break
      ;;
    -*)
      die "unknown option: $1"
      ;;
    *)
      [[ -z "$dump_file" ]] || die "only one dump file may be supplied"
      dump_file="$1"
      shift
      ;;
  esac
done

if [[ $# -gt 0 ]]; then
  [[ -z "$dump_file" ]] || die "only one dump file may be supplied"
  dump_file="$1"
  shift
fi
[[ $# -eq 0 ]] || die "unexpected arguments: $*"

if [[ -z "$dump_file" ]]; then
  usage >&2
  exit 2
fi
[[ -f "$dump_file" ]] || die "dump file not found: $dump_file"
[[ -s "$dump_file" ]] || die "dump file is empty: $dump_file"
[[ "$confirmed" == true ]] || die "refusing to restore without --yes (this writes to the target database)"

command -v psql >/dev/null 2>&1 || die "psql is not installed or not on PATH"
command -v pg_restore >/dev/null 2>&1 || die "pg_restore is not installed or not on PATH"

url="${ONEONE_DATABASE_URL:-}"
[[ -n "$url" ]] || die "ONEONE_DATABASE_URL is not set"

# SQLAlchemy URLs include a driver suffix that libpq does not understand.
case "$url" in
  postgresql+psycopg://*) url="postgresql://${url#postgresql+psycopg://}" ;;
  postgresql+psycopg2://*) url="postgresql://${url#postgresql+psycopg2://}" ;;
  postgres://* | postgresql://*) ;;
  *) die "ONEONE_DATABASE_URL must be a PostgreSQL URL (SQLite is not supported)" ;;
esac

pg_restore --list "$dump_file" >/dev/null \
  || die "not a readable pg_dump custom/tar archive: $dump_file"

target_db="$(psql "$url" -v ON_ERROR_STOP=1 -tAc 'SELECT current_database()')" \
  || die "could not connect to the target database"
[[ -n "$target_db" ]] || die "could not determine the target database name"

existing_tables="$(psql "$url" -v ON_ERROR_STOP=1 -tAc \
  "SELECT count(*) FROM pg_catalog.pg_tables WHERE schemaname NOT IN ('pg_catalog','information_schema')")" \
  || die "could not inspect the target database"
existing_tables="${existing_tables//[[:space:]]/}"

printf 'Target database: %s\n' "$target_db"
printf 'Existing non-system tables: %s\n' "$existing_tables"

if [[ "$existing_tables" != "0" && "$clean" != true ]]; then
  die "target database is not empty; re-run with --clean to replace existing objects (destructive)"
fi

restore_args=(
  --dbname="$url"
  --no-owner
  --no-privileges
  --single-transaction
  --verbose
)
if [[ "$clean" == true ]]; then
  restore_args+=(--clean --if-exists)
fi

printf 'Restoring %s ...\n' "$dump_file"
pg_restore "${restore_args[@]}" "$dump_file"

revision="$(
  psql "$url" -v ON_ERROR_STOP=1 -tAc 'SELECT version_num FROM alembic_version' 2>/dev/null \
    || true
)"
if [[ -n "$revision" ]]; then
  printf 'Restore complete. Alembic revision: %s\n' "$revision"
else
  printf 'Restore complete. Warning: alembic_version was not found in the restored database.\n' >&2
fi
