import os
import sys
import csv
import json
import time
import logging

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from backend.services.importer import clean_track_metadata
from backend.services.ytmusic_sync import YTMusicSyncService

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)
logger = logging.getLogger("rebuild_rn78s")

EXPORTIFY_DIR = os.path.join(os.path.expanduser("~"), "Documents", "exportify")
CSV_PATH = os.path.join(EXPORTIFY_DIR, "rn78s.csv")
DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")
CACHE_FILE = os.path.join(DATA_DIR, "yt_match_cache.json")
SUMMARY_FILE = os.path.join(DATA_DIR, "exportify_sync_summary.json")

OLD_PLAYLIST_ID = "PLQeh3MvWbhqc"

def main():
    yt_service = YTMusicSyncService()
    if not yt_service.is_authenticated():
        logger.error("YouTube Music is not authenticated. Please check credentials.")
        return

    yt = yt_service._ytmusic
    if not yt:
        logger.error("YTMusic client failed to initialize.")
        return

    # 1. Load target video IDs from rn78s.csv
    logger.info(f"Reading target tracks from {CSV_PATH}...")
    with open(CACHE_FILE, "r", encoding="utf-8") as f:
        cache = json.load(f)

    target_vids = []
    with open(CSV_PATH, "r", encoding="utf-8", errors="ignore") as f:
        reader = csv.DictReader(f)
        for row in reader:
            t = str(row.get("Track Name", "") or "").strip()
            a = str(row.get("Artist Name(s)", "") or "").strip()
            ct, ca = clean_track_metadata(t, a)
            q = f"{ca} - {ct}".strip()
            m = cache.get(q)
            if m and m.get("videoId"):
                target_vids.append(m["videoId"])
            else:
                logger.error(f"Missing cache entry for {q}")

    logger.info(f"Resolved {len(target_vids)} target video IDs (Target: 1790 tracks)")
    if len(target_vids) != 1790:
        logger.error(f"Expected 1790 tracks, but got {len(target_vids)}. Aborting.")
        return

    # 2. Create fresh clean playlist
    title = "SS: rn78s"
    description = "Curated playlist 'rn78s' synced with SoundSort AI. Total tracks: 1790."
    logger.info(f"Creating fresh playlist: '{title}'...")
    new_pl_id = yt.create_playlist(
        title=title,
        description=description,
        privacy_status="PRIVATE"
    )
    logger.info(f"Successfully created playlist! New ID: {new_pl_id}")

    # 3. Add tracks in chunks of 50
    logger.info(f"Uploading {len(target_vids)} tracks in chunks of 50...")
    added_count = yt_service.add_playlist_items(new_pl_id, target_vids, duplicates=True)
    logger.info(f"Successfully added {added_count} tracks to playlist '{title}' (ID: {new_pl_id})")

    # 4. Delete old bloated playlist
    try:
        logger.info(f"Deleting old bloated playlist (ID: {OLD_PLAYLIST_ID})...")
        yt.delete_playlist(OLD_PLAYLIST_ID)
        logger.info(f"Old playlist {OLD_PLAYLIST_ID} deleted successfully!")
    except Exception as e:
        logger.warning(f"Could not delete old playlist {OLD_PLAYLIST_ID}: {e}")

    # 5. Update summary file
    if os.path.exists(SUMMARY_FILE):
        try:
            with open(SUMMARY_FILE, "r", encoding="utf-8") as f:
                summary_data = json.load(f)
            for item in summary_data:
                if item.get("file") == "rn78s":
                    item["playlist_id"] = new_pl_id
                    item["playlist_url"] = f"https://music.youtube.com/playlist?list={new_pl_id}"
                    item["total_tracks"] = 1790
                    item["matched"] = 1790
                    item["added"] = added_count
                    item["unmatched"] = 0
            with open(SUMMARY_FILE, "w", encoding="utf-8") as f:
                json.dump(summary_data, f, indent=2)
            logger.info("Updated exportify_sync_summary.json successfully.")
        except Exception as e:
            logger.error(f"Failed to update summary file: {e}")

    logger.info("\n" + "="*70)
    logger.info(f"REBUILD COMPLETE! SS: rn78s now has exactly {added_count}/1790 tracks.")
    logger.info(f"URL: https://music.youtube.com/playlist?list={new_pl_id}")
    logger.info("="*70)

if __name__ == "__main__":
    main()
