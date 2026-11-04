#!/usr/bin/env bash
# Pull one torrent (or a selection of its files) and copy it to S3.
#
#   sudo /opt/transfer/run.sh <dataset> <torrent-url|magnet|path.torrent> [--select-file=1-500] [--keep-running]
#
# Seeding is off and upload is capped at 50 KB/s, because upload to peers is
# billed as AWS internet egress. Finished files are synced to
# s3://__BUCKET__/raw/<dataset>/ and then deleted locally, so the disk only
# needs to hold one batch. The instance powers off at the end unless
# --keep-running is passed.
set -euo pipefail

DATASET="$1"; SOURCE="$2"; shift 2
SELECT=""; KEEP=0
for arg in "$@"; do
  case "$arg" in
    --select-file=*) SELECT="$arg" ;;
    --keep-running) KEEP=1 ;;
  esac
done

WORK="/data/$DATASET"
DEST="s3://__BUCKET__/raw/$DATASET/"
LOG="/data/$DATASET.log"
mkdir -p "$WORK"

aria2c \
  --dir="$WORK" \
  --seed-time=0 \
  --max-overall-upload-limit=50K \
  --file-allocation=none \
  --bt-max-peers=200 \
  --max-concurrent-downloads=1 \
  --summary-interval=60 \
  --console-log-level=warn \
  ${SELECT:+"$SELECT"} \
  "$SOURCE" 2>&1 | tee -a "$LOG"

aws s3 sync "$WORK" "$DEST" --only-show-errors --storage-class STANDARD 2>&1 | tee -a "$LOG"
aws s3 cp "$LOG" "${DEST}_transfer-logs/$(date -u +%Y%m%dT%H%M%SZ).log" --only-show-errors

# Free the disk for the next batch (only the local copy; S3 keeps it).
find "$WORK" -type f ! -name '*.torrent' -delete

if [ "$KEEP" -eq 0 ]; then
  shutdown -h now
fi
