#!/usr/bin/env bash
# Pull top-level folders of one torrent, one folder at a time, and copy each to S3.
#
#   sudo /opt/transfer/run.sh <torrent-url> <folder>[,<folder>...] [--keep-running]
#   e.g. run.sh https://lemon-manuals.la/lemon-manuals.torrent charm,lemon
#
# Each folder lands in s3://__BUCKET__/raw/<folder>/ and is then deleted locally,
# so the disk only has to hold the largest folder. Seeding is off and upload is
# capped at 50 KB/s, because upload to peers is billed as AWS internet egress.
# Progress: /data/transfer.log (also copied to S3). The instance powers off at the
# end (and is terminated with its disk) unless --keep-running is passed.
set -euo pipefail

URL="$1"; FOLDERS="$2"; KEEP="${3:-}"
WORK=/data/work
LOG=/data/transfer.log
TORRENT=/data/source.torrent
mkdir -p "$WORK"
exec > >(tee -a "$LOG") 2>&1

ship_log() { aws s3 cp "$LOG" "s3://__BUCKET__/raw/_transfer-logs/$(date -u +%Y%m%dT%H%M%SZ).log" --only-show-errors || true; }
trap ship_log EXIT

echo "== $(date -u) fetching torrent $URL"
curl -fsSL --retry 5 -A "Mozilla/5.0" -o "$TORRENT" "$URL"

# Index -> path listing, e.g. "  12|./lemon-manuals/charm/Toyota/....zip"
LISTING=$(aria2c -S "$TORRENT" | awk -F'|' '/^ *[0-9]+\|/ {gsub(/ /,"",$1); print $1"|"$2}')

IFS=',' read -ra LIST <<< "$FOLDERS"
for FOLDER in "${LIST[@]}"; do
  # Files whose path has $FOLDER as its first or second component (torrent root dir).
  IDX=$(echo "$LISTING" | awk -F'|' -v f="$FOLDER" '{n=split($2,p,"/"); s=(p[1]=="."?2:1); if (p[s]==f || p[s+1]==f) print $1}' | paste -sd, -)
  if [ -z "$IDX" ]; then echo "!! no files for folder $FOLDER"; continue; fi
  echo "== $(date -u) folder $FOLDER: $(echo "$IDX" | tr ',' '\n' | wc -l) files"

  aria2c --dir="$WORK" --select-file="$IDX" \
    --seed-time=0 --max-overall-upload-limit=50K \
    --file-allocation=none --bt-max-peers=200 --check-integrity=false \
    --summary-interval=300 --console-log-level=warn \
    "$TORRENT"

  SRC=$(find "$WORK" -mindepth 1 -maxdepth 2 -type d -name "$FOLDER" | head -1)
  echo "== $(date -u) syncing $SRC to raw/$FOLDER/"
  aws s3 sync "$SRC" "s3://__BUCKET__/raw/$FOLDER/" --only-show-errors
  echo "== $(date -u) folder $FOLDER done: $(du -sh "$SRC" | cut -f1)"
  # Clear the whole work dir (also partial neighbour files from shared pieces).
  rm -rf -- "${WORK:?}" && mkdir -p "$WORK"
  ship_log
done

echo "== $(date -u) all folders done"
if [ "$KEEP" != "--keep-running" ]; then
  ship_log
  shutdown -h now
fi
