#!/usr/bin/env bash
# Runs on the backup machine after pull-backup.sh. Writes a small status page from the copied files.
# Counts only: no market names, wallets or outcomes, so looking at it cannot bias a running test.
# Usage: status-page.sh <backup dir> <web dir>
set -euo pipefail
dir="$1" web="${2%/}"
cache="$web.cache"  # one line per day: every file is counted once
[[ -d "$dir" ]] || { echo "$dir is missing: disk not mounted?" >&2; exit 1; }
test_start=2026-12-10  # first UTC day of the test period (shortcut: hard-coded for the one test run)
mkdir -p "$web" "$cache"

rows() { zstd -dc "$1" | awk 'END { print NR - 1 }'; }  # minus the CSV header

# price_changes is fetched last, so a day that has it is complete.
for file in "$dir"/price_changes-*.csv.zst; do
  [[ -e "$file" ]] || continue
  day="${file##*/price_changes-}"
  day="${day%.csv.zst}"
  [[ -s "$cache/$day" ]] && continue
  spikes="$(rows "$dir/spikes-$day.csv.zst")"
  markets="$(zstd -dc "$dir/market_snapshots-$day.csv.zst" | awk -F, 'NR > 1 && !seen[$2]++ { n++ } END { print n + 0 }')"
  trades="$(rows "$dir/trades-$day.csv.zst")"
  size="$(du -ch "$dir"/*-"$day".csv.zst | tail -1 | cut -f1)"
  echo "<tr><td>$day</td><td>$spikes</td><td>$markets</td><td>$trades</td><td>$size</td></tr>" >"$cache/$day.tmp"
  mv "$cache/$day.tmp" "$cache/$day"
done

days=("$cache"/????-??-??)  # sorted by name, so by date
{
  cat <<EOF
<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>polyDetector status</title>
<style>body{font-family:sans-serif;margin:1em}td,th{padding:.2em .6em;text-align:right}.test{background:#dbe9ff}</style>
<h1>polyDetector status</h1>
<p>Page written $(date '+%F %H:%M'). Free on the backup disk: $(df -h --output=avail "$dir" | tail -1 | tr -d ' ').</p>
<p>Blue rows: test period, from $test_start.</p>
<table><tr><th>Day (UTC)</th><th>Spikes</th><th>Markets</th><th>Trades</th><th>Copy size</th></tr>
EOF
  for ((i = ${#days[@]} - 1; i >= 0; i--)); do
    [[ -e "${days[i]}" ]] || continue
    if [[ "${days[i]##*/}" < "$test_start" ]]; then cat "${days[i]}"; else sed 's/^<tr>/<tr class="test">/' "${days[i]}"; fi
  done
  echo "</table>"
} >"$web/index.html.tmp"
mv "$web/index.html.tmp" "$web/index.html"
