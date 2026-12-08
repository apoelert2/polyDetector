#!/usr/bin/env bash
# Runs on the server. The off-site backup key may only run this script (forced command in authorized_keys).
# Writes one table as zstd-compressed CSV to stdout: one UTC day of a time series, or a whole small table.
# Usage: export.sh <table> <YYYY-MM-DD>
set -euo pipefail

request="${SSH_ORIGINAL_COMMAND:-$*}"
tables='markets|market_texts|market_resolutions|market_snapshots|spikes|trades|ws_events|price_changes'
# The only input from the other side: anything but a known table and a date is refused.
if [[ ! "$request" =~ ^($tables)\ ([0-9]{4}-[0-9]{2}-[0-9]{2})$ ]]; then
  echo "usage: export.sh <table> <YYYY-MM-DD>" >&2
  exit 2
fi
table="${BASH_REMATCH[1]}"
from="timestamptz '${BASH_REMATCH[2]} 00:00+00'"
to="$from + interval '1 day'"

case "$table" in
  # price_changes arrive within seconds of their event time, and the table is too big to scan more than the day.
  market_snapshots | spikes | price_changes) where="WHERE time >= $from AND time < $to" ;;
  # By arrival, so rows fetched later (new market, restart) are not missed. The time bound only skips chunks.
  trades) where="WHERE coalesce(recorded_at, time) >= $from AND coalesce(recorded_at, time) < $to AND time < $to + interval '1 day'" ;;
  # Book snapshots can carry an old event time, so by arrival too.
  # shortcut: rows whose event time is more than 3 days older than their arrival are missed; a full dump has them.
  ws_events) where="WHERE received_at >= $from AND received_at < $to AND time >= $from - interval '3 days' AND time < $to + interval '1 day'" ;;
  *) where="" ;;
esac

cd "$(dirname "$0")/.."
docker compose -f docker-compose.yaml exec -T timescaledb \
  sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "$1"' sh \
  "COPY (SELECT * FROM $table $where) TO STDOUT WITH (FORMAT csv, HEADER)" </dev/null |
  nice zstd -q -3
