#!/usr/bin/env bash
# CHARM from the LEMON torrent: text first, then images, each synced to S3 before the next step.
#   s3://<bucket>/raw/lemon-manuals/charm/  index.json, pages.mtbl, images.mtbl
# File numbers are from the torrent listing (1-based):
#   4 charm/index.json (14 MB)  5 charm/pages.mtbl (34.1 GB)  3 charm/images.mtbl (547.5 GB)
# Same MTBL format as LEMON, so mechanic_rag.lemon reads it. The instance shuts down
# (terminates, deleting its disk) at the end.
set -euo pipefail
export PATH=$PATH:/snap/bin
B=__BUCKET__
LOG=/data/charm.log
WORK=/data/work
exec > >(tee -a "$LOG") 2>&1
ship() { aws s3 cp "$LOG" "s3://$B/raw/_transfer-logs/charm-$(date -u +%Y%m%dT%H%M%SZ).log" --only-show-errors || true; }
trap ship EXIT

echo "== $(date -u) start"
DEBIAN_FRONTEND=noninteractive apt-get install -y python3-libtorrent >/dev/null
aws s3 cp "s3://$B/raw/_torrents/lemon-manuals.torrent" /data/lemon.torrent --only-show-errors
mkdir -p "$WORK"

sync_charm() {
  local src
  src=$(find "$WORK" -type d -name charm | head -1)
  aws s3 sync "$src" "s3://$B/raw/lemon-manuals/charm/" --only-show-errors --exclude '*' "$@"
}

echo "== $(date -u) step 1: text"
python3 /opt/transfer/transfer_lt.py /data/lemon.torrent "$WORK" 4,5
sync_charm --include index.json --include pages.mtbl
echo "== $(date -u) step 1 synced"; ship

echo "== $(date -u) step 2: images"
python3 /opt/transfer/transfer_lt.py /data/lemon.torrent "$WORK" 3
sync_charm --include images.mtbl
echo "== $(date -u) step 2 synced"; ship

echo "== $(date -u) all done, shutting down"
shutdown -h now
