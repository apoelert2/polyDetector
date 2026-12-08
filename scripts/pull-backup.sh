#!/usr/bin/env bash
# Runs on a machine at home (cron). Fetches every finished UTC day it does not have yet.
# Needs an ssh host "polydetector-backup" whose key is restricted to scripts/export.sh (docs/deploy.md).
# Usage: pull-backup.sh <existing directory on the backup disk>   (PING_URL: optional, called on success)
set -euo pipefail

dir="$1"
# Never created here: without the disk the directory is missing, and nothing may land on the SD card.
[[ -d "$dir" ]] || { echo "$dir is missing: disk not mounted?" >&2; exit 1; }

fetch() { # table day
  local file="$dir/$1-$2.csv.zst"
  [[ -s "$file" ]] && return
  ssh -n polydetector-backup "$1 $2" >"$file.part"
  mv "$file.part" "$file"
  echo "$file"
}

# One hour of slack: rows of a day may still be written just after midnight.
yesterday="$(date -u -d '25 hours ago' +%F)"
day=2026-11-26  # first day with data
while [[ ! "$day" > "$yesterday" ]]; do
  for table in market_snapshots spikes trades ws_events price_changes; do
    fetch "$table" "$day"
  done
  day="$(date -u -d "$day + 1 day" +%F)"
done
for table in markets market_texts market_resolutions; do
  fetch "$table" "$yesterday"
done

if [[ -n "${PING_URL:-}" ]]; then
  curl -fsS -m 30 "$PING_URL" >/dev/null
fi
echo "backup complete up to $yesterday"
