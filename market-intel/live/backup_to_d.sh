#!/usr/bin/env bash
# Nightly copy of the data the live system records (cannot all be re-downloaded) to the external D: drive.
# Copy only — the live system keeps reading/writing its local files. Skips quietly if D: is not mounted.
#   cron: 30 4 * * * /home/kyi/LuminaV2/market-intel/live/backup_to_d.sh
set -u
cd "$(dirname "$0")/.." || exit 1
DST=/mnt/d/LuminaV2/market-intel
LOG=live/logs/backup_to_d.log
if ! mountpoint -q /mnt/d || [ ! -d /mnt/d/LuminaV2 ]; then
  echo "$(date -u +%FT%TZ) D: not mounted — skipped" >> "$LOG"; exit 0
fi
exec 9> live/logs/.backup_to_d.lock
flock -n 9 || exit 0
mkdir -p "$DST/backup/data" "$DST/backup/live"
start=$(date +%s)
# SQLite: consistent snapshot through the backup API, then copy
.venv/bin/python - <<'EOF' || echo "$(date -u +%FT%TZ) live.db snapshot FAILED" >> "$LOG"
import sqlite3
src = sqlite3.connect("file:live/live.db?mode=ro", uri=True)
dst = sqlite3.connect("live/logs/.live_snapshot.db")
src.backup(dst); dst.close(); src.close()
EOF
cp live/logs/.live_snapshot.db "$DST/backup/live/live.db" && rm -f live/logs/.live_snapshot.db
for d in klines live_research; do
  nice -n 15 ionice -c3 rsync -r --update --delete "data/$d/" "$DST/backup/data/$d/" 2>> "$LOG" \
    || echo "$(date -u +%FT%TZ) rsync $d FAILED" >> "$LOG"
done
# .env (API keys) is deliberately NOT copied: secrets stay on the local disk only.
echo "$(date -u +%FT%TZ) backup ok in $(( $(date +%s) - start ))s: $(du -sh "$DST/backup" | cut -f1)" >> "$LOG"
