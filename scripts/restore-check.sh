#!/usr/bin/env bash
# Restore check: takes a logical copy of a database, restores it into a fresh local Postgres
# container, measures the time and compares row counts and newest records. The source is only read.
#
#   DB_HOST=... DB_USER=... DB_PASSWORD=... DB_NAME=... bash scripts/restore-check.sh
#
# Source database, the same variable names as the application (on Neon use the direct host,
# not the pooled one):
#   DB_HOST, DB_USER, DB_PASSWORD, DB_NAME   required
#   DB_PORT       5432
#   DB_SSLMODE    require
# Optional:
#   PG_IMAGE            postgres:17.11-alpine. Its major version must equal the server's.
#   DOCKER_NETWORK      Docker network of the container, to reach a database that runs in Docker.
#   DUMP_FILE           also save the dump here. It contains personal data and password hashes.
#   RESTORE_CONTAINER   name of the temporary container (withlist-restore-check).
#   KEEP_CONTAINER      1 = leave the restored database running, to look at it.
#
# The dump and the source figures are taken from one database snapshot, so the comparison is exact
# even while the application keeps writing. Exit status 0 means the restored copy matches.
set -euo pipefail
# Git Bash on Windows must not rewrite the paths inside the container.
export MSYS_NO_PATHCONV=1

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

for name in DB_HOST DB_USER DB_PASSWORD DB_NAME; do
  [ -n "${!name:-}" ] || fail "$name is not set"
done
image=${PG_IMAGE:-postgres:17.11-alpine}
container=${RESTORE_CONTAINER:-withlist-restore-check}
key_tables='users wishlists wish_items wish_item_statuses'

# Connection settings of the source. "docker exec" receives them by name, so the password is not
# on any command line.
export PGHOST=$DB_HOST PGPORT=${DB_PORT:-5432} PGUSER=$DB_USER PGPASSWORD=$DB_PASSWORD PGDATABASE=$DB_NAME
export PGSSLMODE=${DB_SSLMODE:-require} PGCONNECT_TIMEOUT=15
source_env=(-e PGHOST -e PGPORT -e PGUSER -e PGPASSWORD -e PGDATABASE -e PGSSLMODE -e PGCONNECT_TIMEOUT)

now_ms() { date +%s%3N; }
seconds_since() { awk -v ms="$(($(now_ms) - $1))" 'BEGIN { printf "%.2f", ms / 1000 }'; }

# The figures compared on both sides: one line per fact.
figures_sql() {
  cat <<'SQL'
SET TimeZone = 'UTC';
SET DateStyle = 'ISO, YMD';
SELECT 'tables', string_agg(tablename, ',' ORDER BY tablename) FROM pg_tables WHERE schemaname = 'public';
SELECT 'alembic_version', string_agg(version_num, ',') FROM public.alembic_version;
SQL
  local table newest
  for table in $key_tables; do
    newest="FROM public.$table AS n ORDER BY n.created_at DESC NULLS LAST, n.id DESC LIMIT 1"
    cat <<SQL
SELECT '$table', 'rows=' || count(*),
       'newest_id=' || coalesce((SELECT n.id::text $newest), '-'),
       'newest_created_at=' || coalesce((SELECT n.created_at::text $newest), '-'),
       'newest_md5=' || coalesce((SELECT md5(n::text) $newest), '-'),
       'all_rows_md5=' || md5(coalesce(string_agg(t::text, E'\n' ORDER BY t.id), ''))
FROM public.$table AS t;
SQL
  done
}

if docker container inspect "$container" >/dev/null 2>&1; then
  fail "a container named $container already exists: remove it or set RESTORE_CONTAINER"
fi
cleanup() {
  if [ "${KEEP_CONTAINER:-0}" = 1 ]; then
    echo "The restored database stays in the container $container (database \"restored\", user postgres)."
    echo "Remove it afterwards: docker rm -f -v $container"
  else
    docker rm -f -v "$container" >/dev/null 2>&1 || true
  fi
}

total_started=$(now_ms)

# 1. A fresh, empty Postgres. No port is published; its random password is used by nobody.
POSTGRES_PASSWORD=$(od -An -N24 -tx1 /dev/urandom | tr -d ' \n')
export POSTGRES_PASSWORD
network=()
[ -z "${DOCKER_NETWORK:-}" ] || network=(--network "$DOCKER_NETWORK")
docker run -d --name "$container" ${network[@]+"${network[@]}"} -e POSTGRES_PASSWORD -e POSTGRES_DB=restored "$image" >/dev/null
trap cleanup EXIT
# Over TCP: the temporary server of the first initialisation listens on a socket only.
for attempt in $(seq 1 60); do
  docker exec "$container" pg_isready -q -h 127.0.0.1 -U postgres -d restored && break
  [ "$attempt" -lt 60 ] || fail "the local Postgres did not start"
  sleep 1
done
container_seconds=$(seconds_since "$total_started")

# 2. pg_dump and the server must have the same major version.
server_version=$(docker exec "${source_env[@]}" "$container" psql -X -At -c 'SHOW server_version') ||
  fail "cannot connect to the source database"
client_version=$(docker exec "$container" pg_dump --version | awk '{ print $3 }')
[ "${server_version%%.*}" = "${client_version%%.*}" ] ||
  fail "the server is Postgres $server_version, the image has pg_dump $client_version: set PG_IMAGE to a postgres:${server_version%%.*} image"
echo "Source server: Postgres $server_version, pg_dump $client_version ($image), sslmode=$PGSSLMODE"

# 3. In one read-only transaction: export the snapshot, dump it, and read the source figures from it.
{
  cat <<'SQL'
\set ON_ERROR_STOP on
SET idle_in_transaction_session_timeout = 0;
BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY;
SELECT pg_export_snapshot() AS snapshot \gset
\setenv DUMP_SNAPSHOT :snapshot
\! u=$(cut -d' ' -f1 /proc/uptime); pg_dump --format=custom --snapshot="$DUMP_SNAPSHOT" --file=/tmp/source.dump && awk -v a="$u" -v b="$(cut -d' ' -f1 /proc/uptime)" 'BEGIN { printf "%.2f", b - a }' > /tmp/dump.seconds
\o /tmp/source.figures
SQL
  figures_sql
  printf '%s\n' '\o' 'COMMIT;'
} | docker exec -i "${source_env[@]}" "$container" psql -X -q -At -F ' | ' >/dev/null ||
  fail "reading the source database failed"
dump_seconds=$(docker exec "$container" cat /tmp/dump.seconds 2>/dev/null) || fail "pg_dump failed"
dump_bytes=$(docker exec "$container" stat -c %s /tmp/source.dump)

if [ -n "${DUMP_FILE:-}" ]; then
  (umask 077 && docker exec "$container" cat /tmp/source.dump >"$DUMP_FILE")
  echo "Dump saved to $DUMP_FILE: keep it private and delete it when it is no longer needed"
fi

# 4. Restore. Owners and grants are left out: the roles of the source do not exist here.
restore_started=$(now_ms)
docker exec "$container" pg_restore -U postgres -d restored --no-owner --no-privileges --exit-on-error /tmp/source.dump ||
  fail "pg_restore failed"
restore_seconds=$(seconds_since "$restore_started")

# 5. Compare.
source_figures=$(docker exec "$container" cat /tmp/source.figures)
restored_figures=$(figures_sql | docker exec -i "$container" psql -X -q -At -F ' | ' -v ON_ERROR_STOP=1 -U postgres -d restored) ||
  fail "reading the restored database failed"
total_seconds=$(seconds_since "$total_started")

echo
echo "Source figures:"
echo "$source_figures"
echo
echo "Restored figures:"
echo "$restored_figures"
echo
echo "Time: local Postgres ready ${container_seconds} s, dump ${dump_seconds} s ($dump_bytes bytes), restore ${restore_seconds} s, whole check ${total_seconds} s"

expected_lines=$((2 + $(wc -w <<<"$key_tables")))
[ "$(wc -l <<<"$source_figures")" -eq "$expected_lines" ] ||
  fail "expected $expected_lines source figures, got a different number"
if [ "$source_figures" != "$restored_figures" ]; then
  echo
  diff <(echo "$source_figures") <(echo "$restored_figures") || true
  fail "the restored database differs from the source"
fi
echo "OK: tables, alembic revision, row counts, newest records and row checksums match"
