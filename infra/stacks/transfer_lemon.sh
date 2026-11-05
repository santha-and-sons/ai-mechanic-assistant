#!/usr/bin/env bash
# LEMON only: text first, then images, each synced to S3 before the next step.
#   s3://<bucket>/raw/lemon-manuals/  INSTRUCTIONS.txt, README.NFO, source code,
#                                     lemon/index.json, lemon/pages.mtbl, lemon/images.mtbl
# File numbers are from the torrent listing (1-based):
#   1 INSTRUCTIONS.txt  2 README.NFO  8 source code  11 lemon/index.json
#   12 lemon/pages.mtbl (31.5 GB)  10 lemon/images.mtbl (481 GB)
# CHARM (3-5) is skipped. The instance shuts down (terminates) at the end.
set -euo pipefail
export PATH=$PATH:/snap/bin
B=__BUCKET__
LOG=/data/lemon.log
WORK=/data/work
exec > >(tee -a "$LOG") 2>&1
ship() { aws s3 cp "$LOG" "s3://$B/raw/_transfer-logs/lemon-$(date -u +%Y%m%dT%H%M%SZ).log" --only-show-errors || true; }
trap ship EXIT

echo "== $(date -u) start"
DEBIAN_FRONTEND=noninteractive apt-get install -y python3-libtorrent >/dev/null
aws s3 cp "s3://$B/raw/_torrents/lemon-manuals.torrent" /data/lemon.torrent --only-show-errors
mkdir -p "$WORK"

sync_files() {
  local src
  src=$(dirname "$(find "$WORK" -name INSTRUCTIONS.txt | head -1)")
  aws s3 sync "$src" "s3://$B/raw/lemon-manuals/" --only-show-errors --exclude '*' "$@"
}

echo "== $(date -u) step 1: text"
python3 /opt/transfer/transfer_lt.py /data/lemon.torrent "$WORK" 1,2,8,11,12
sync_files --include INSTRUCTIONS.txt --include README.NFO --include lemon-website-source-code.tar.gz \
  --include 'lemon/index.json' --include 'lemon/pages.mtbl'
echo "== $(date -u) step 1 synced"; ship

echo "== $(date -u) step 2: images"
python3 /opt/transfer/transfer_lt.py /data/lemon.torrent "$WORK" 10
sync_files --include 'lemon/images.mtbl'
echo "== $(date -u) step 2 synced"; ship

echo "== $(date -u) all done, shutting down"
shutdown -h now
