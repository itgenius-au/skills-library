#!/bin/bash
# Read-only weekly disk check for the Claude VM.
# Prints one line that starts with OK or ALERT. ALERT when free space is under 100 GB, or under
# 14 days at the growth rate since the last reading (a reading less than a day old gives no rate).
# Appends each reading to a log: "<epoch> <date> <used GB> <free GB> <use %>".
# Usage: disk_weekly.sh [LOG]     (default ~/.claude/vm-ops/disk-weekly.log)
# Exit 0 always: the first word of the line is the verdict.
case "${1:-}" in
  -h|--help)
    sed -n '2,7p' "$0" | sed 's/^# \{0,1\}//'
    exit 0
    ;;
esac
LOG="${1:-${HOME:-/root}/.claude/vm-ops/disk-weekly.log}"
now=$(date -u +%s)
read -r size used avail pct < <(df -B1G --output=size,used,avail,pcent / 2>/dev/null | tail -1 | tr -d 'G%')
case "$size$used$avail$pct" in
  ''|*[!0-9\ ]*)
    echo "ALERT Claude VM disk: cannot read df. Run the claude-vm-ops disk-full branch."
    exit 0
    ;;
esac
rate=""
days=""
if [ -s "$LOG" ]; then
  read -r t0 used0 < <(tail -1 "$LOG" | awk '{print $1, $3}')
  # A damaged or short last line (not two whole numbers) gives no rate.
  if [[ "$t0" =~ ^[0-9]+$ && "$used0" =~ ^[0-9]+$ ]]; then
    dt=$(( now - t0 ))
    if [ "$dt" -gt 86400 ]; then
      rate=$(awk -v u="$used" -v u0="$used0" -v dt="$dt" 'BEGIN{printf "%.1f", (u-u0)/(dt/86400)}')
      days=$(awk -v a="$avail" -v r="$rate" 'BEGIN{ if (r>0) printf "%.0f", a/r; else print "" }')
    fi
  fi
fi
mkdir -p "$(dirname "$LOG")" 2>/dev/null
echo "$now $(date -u +%F) $used $avail $pct" >> "$LOG" 2>/dev/null
msg="Claude VM disk: ${pct}% used, ${avail} GB free of ${size} GB"
[ -n "$rate" ] && msg="$msg; growth ${rate} GB/day since last check"
[ -n "$days" ] && msg="$msg; about ${days} days left"
if [ "$avail" -lt 100 ] || { [ -n "$days" ] && [ "$days" -lt 14 ]; }; then
  echo "ALERT $msg. Run the claude-vm-ops disk-full branch."
else
  echo "OK $msg"
fi
