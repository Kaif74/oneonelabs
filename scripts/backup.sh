#!/usr/bin/env bash
# Logical PostgreSQL backup for OneOne Labs.
#
# Usage:
#   ONEONE_DATABASE_URL='postgresql+psycopg://user:pass@host:5432/db' \
#     ./scripts/backup.sh [OUTPUT_DIR]
#
# The dump is PostgreSQL custom format, compressed, with ownership and privileges
# omitted. Restore it with scripts/restore.sh.
set -euo pipefail

umask 077

usage() {
  cat <<'EOF'
Usage: ONEONE_DATABASE_URL=postgresql+psycopg://... scripts/backup.sh [OUTPUT_DIR]

Creates a compressed custom-format pg_dump of the database referenced by
ONEONE_DATABASE_URL. OUTPUT_DIR defaults to ./backups.

The URL must be a PostgreSQL SQLAlchemy URL. SQLite URLs are rejected.
The dump contains all data, including password hashes and encrypted
integration credentials; store it as a production secret.
EOF
}

die() {
  printf 'error: %s\n' "$*" >&2
  exit 1
}

if [[ "${1:-}" == "-h" || "${1:-}" == "--help" ]]; then
  usage
  exit 0
fi

if [[ $# -gt 1 ]]; then
  usage >&2
  exit 2
fi

command -v pg_dump >/dev/null 2>&1 || die "pg_dump is not installed or not on PATH"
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

output_dir="${1:-./backups}"
mkdir -p -- "$output_dir"
[[ -d "$output_dir" ]] || die "output path is not a directory: $output_dir"

timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
destination="${output_dir%/}/oneone-${timestamp}.dump"
[[ ! -e "$destination" ]] || die "refusing to overwrite existing file: $destination"

temp_file="$(mktemp "${output_dir%/}/.oneone-${timestamp}.XXXXXX")"
cleanup() {
  rm -f -- "$temp_file"
}
trap cleanup EXIT

printf 'Backing up database to %s\n' "$destination"
pg_dump \
  --dbname="$url" \
  --format=custom \
  --compress=9 \
  --no-owner \
  --no-privileges \
  --file="$temp_file"

[[ -s "$temp_file" ]] || die "pg_dump produced an empty file"
pg_restore --list "$temp_file" >/dev/null || die "pg_dump output is not a readable archive"

mv -- "$temp_file" "$destination"
trap - EXIT

printf 'Backup complete: %s (%s bytes)\n' \
  "$destination" \
  "$(wc -c < "$destination" | tr -d ' ')"
