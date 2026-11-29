import os
import sys
import csv
import glob
import json

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend.services.ytmusic_sync import YTMusicSyncService

def main():
    s = YTMusicSyncService()
    if not s.is_authenticated():
        print("ERROR: YouTube Music not authenticated!")
        return

    yt = s._ytmusic
    exportify_dir = os.path.join(os.path.expanduser("~"), "Documents", "exportify")
    summary_file = r"backend\data\exportify_sync_summary.json"

    with open(summary_file, "r", encoding="utf-8") as f:
        summary_list = json.load(f)

    summary_map = {item["file"]: item for item in summary_list}
    csv_files = glob.glob(os.path.join(exportify_dir, "*.csv"))

    print(f"Auditing {len(csv_files)} playlists against YouTube Music...\n")

    results = []

    for cpath in sorted(csv_files):
        fname = os.path.splitext(os.path.basename(cpath))[0]
        
        # Count rows in CSV
        with open(cpath, "r", encoding="utf-8", errors="ignore") as f:
            reader = csv.DictReader(f)
            csv_rows = len(list(reader))
        
        summ = summary_map.get(fname, {})
        pl_id = summ.get("playlist_id")
        pl_title = summ.get("playlist_title", f"SS: {fname}")
        
        yt_count = None
        yt_status = "OK"
        
        if pl_id:
            try:
                pl_info = yt.get_playlist(pl_id, limit=1)
                yt_count = pl_info.get("trackCount")
            except Exception as e:
                yt_status = f"FETCH_ERR: {str(e)[:30]}"
        else:
            yt_status = "NO_PL_ID"
            
        diff = (yt_count - csv_rows) if yt_count is not None else None
        
        if yt_status != "OK":
            status_flag = yt_status
        elif diff == 0:
            status_flag = "PERFECT (1:1)"
        elif diff > 0:
            status_flag = f"OVER (+{diff})"
        else:
            status_flag = f"UNDER ({diff})"
            
        results.append({
            "name": fname,
            "title": pl_title,
            "csv_rows": csv_rows,
            "yt_count": yt_count,
            "diff": diff,
            "status": status_flag,
            "pl_id": pl_id
        })

    header = f"{'No':<3} | {'Playlist File':<20} | {'CSV Rows':<8} | {'YT Tracks':<9} | {'Status':<16} | {'Playlist ID':<15}"
    print(header)
    print("-" * len(header))
    for idx, r in enumerate(results, 1):
        yt_cnt_str = str(r["yt_count"]) if r["yt_count"] is not None else "N/A"
        print(f"{idx:<3} | {r['name']:<20} | {r['csv_rows']:<8} | {yt_cnt_str:<9} | {r['status']:<16} | {str(r['pl_id']):<15}")

if __name__ == "__main__":
    main()
