"""Download selected files of a torrent with libtorrent (the qBittorrent engine).

    python3 transfer_lt.py <file.torrent> <save_dir> <index,index,...>   # 1-based, as listed by inspect

Used instead of aria2 because the LEMON torrent's name is "." and aria2 rejects
it as directory traversal. Upload is capped at 50 KB/s (AWS bills egress) and the
torrent is removed as soon as the selected files are complete, so nothing seeds.
"""

import sys
import time

import libtorrent as lt

torrent, save_dir, wanted_arg = sys.argv[1:4]
wanted = [int(x) - 1 for x in wanted_arg.split(",")]

ses = lt.session({
    "listen_interfaces": "0.0.0.0:6881,[::]:6881",
    "upload_rate_limit": 50 * 1024,
    "connections_limit": 400,
    "enable_dht": True,
    "alert_mask": lt.alert.category_t.error_notification,
})
ti = lt.torrent_info(torrent)
files = ti.files()
atp = lt.add_torrent_params()
atp.ti = ti
atp.save_path = save_dir
prios = [0] * files.num_files()
for i in wanted:
    prios[i] = 4
atp.file_priorities = prios
h = ses.add_torrent(atp)

total = sum(files.file_size(i) for i in wanted)
for i in wanted:
    print(f"want #{i + 1} {files.file_path(i)} {files.file_size(i) / 1e9:.2f} GB", flush=True)

last = 0.0
while True:
    progress = h.file_progress(flags=lt.torrent_handle.piece_granularity)
    done = sum(min(progress[i], files.file_size(i)) for i in wanted)
    for a in ses.pop_alerts():
        print("alert:", a.message(), flush=True)
    if done >= total:
        break
    if time.time() - last > 120:
        s = h.status()
        print(
            f"{time.strftime('%H:%M:%S')} {done / 1e9:.1f}/{total / 1e9:.1f} GB "
            f"({100 * done / total:.1f}%) down {s.download_rate / 1e6:.1f} MB/s "
            f"up {s.upload_rate / 1e3:.0f} KB/s peers {s.num_peers} seeds {s.num_seeds}",
            flush=True,
        )
        last = time.time()
    time.sleep(5)

h.flush_cache()
ses.remove_torrent(h)
time.sleep(5)
print(f"complete: {total / 1e9:.1f} GB", flush=True)
