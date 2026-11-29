import os
import sys
import csv
import glob
import json
import time
import logging
from typing import Dict, Any, List, Set, Optional, Tuple

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from ytmusicapi import YTMusic
from backend.services.importer import clean_track_metadata
from backend.services.ytmusic_sync import YTMusicSyncService

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)
logger = logging.getLogger("like_songs")

EXPORTIFY_DIR = os.path.join(os.path.expanduser("~"), "Documents", "exportify")
LIKED_CSV_PATH = os.path.join(EXPORTIFY_DIR, "Liked_Songs.csv")
CACHE_FILE = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "yt_match_cache.json")
PROGRESS_FILE = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "liked_songs_progress.json")

def load_cache() -> Dict[str, Optional[Dict[str, str]]]:
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.warning(f"Could not load cache: {e}")
    return {}

def load_liked_progress() -> Set[str]:
    if os.path.exists(PROGRESS_FILE):
        try:
            with open(PROGRESS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                return set(data.get("liked_video_ids", []))
        except Exception:
            pass
    return set()

def save_liked_progress(liked_ids: Set[str]):
    os.makedirs(os.path.dirname(PROGRESS_FILE), exist_ok=True)
    temp = PROGRESS_FILE + ".tmp"
    with open(temp, "w", encoding="utf-8") as f:
        json.dump({"liked_video_ids": list(liked_ids)}, f, indent=2)
    os.replace(temp, PROGRESS_FILE)

def main():
    sync_service = YTMusicSyncService()
    if not sync_service.is_authenticated():
        logger.error("YTMusic is not authenticated! Check backend/data/ytmusic_auth.json.")
        return

    yt = sync_service._ytmusic
    if not yt:
        logger.error("YTMusic client failed to initialize.")
        return

    # 1. Load Liked_Songs.csv criteria
    logger.info("Reading Liked_Songs.csv...")
    liked_uris: Set[str] = set()
    liked_tuples: Set[Tuple[str, str]] = set()

    with open(LIKED_CSV_PATH, encoding="utf-8", errors="ignore") as f:
        reader = csv.DictReader(f)
        for row in reader:
            uri_key = [k for k in row.keys() if "Track URI" in k][0]
            uri = row.get(uri_key, "").strip()
            if uri:
                liked_uris.add(uri)
            t, a = clean_track_metadata(row.get("Track Name", ""), row.get("Artist Name(s)", ""))
            if t:
                liked_tuples.add((t.lower(), a.lower()))

    logger.info(f"Loaded {len(liked_uris)} liked songs from Liked_Songs.csv")

    # 2. Scan all transferred playlists (excluding Liked_Songs.csv)
    cache = load_cache()
    other_csvs = [
        f for f in glob.glob(os.path.join(EXPORTIFY_DIR, "*.csv"))
        if "Liked_Songs" not in os.path.basename(f)
    ]

    tracks_to_like: Dict[str, str] = {}  # videoId -> title description
    unmatched_liked_tracks = []

    logger.info(f"Scanning {len(other_csvs)} playlist CSV files...")
    for csv_file in sorted(other_csvs):
        file_name = os.path.basename(csv_file)
        with open(csv_file, encoding="utf-8", errors="ignore") as f:
            reader = csv.DictReader(f)
            for row in reader:
                uri_key = [k for k in row.keys() if "Track URI" in k][0]
                uri = row.get(uri_key, "").strip()
                raw_title = row.get("Track Name", "") or ""
                raw_artist = row.get("Artist Name(s)", "") or ""
                t, a = clean_track_metadata(raw_title, raw_artist)

                # Check if this track is in Liked_Songs.csv
                is_liked = (uri and uri in liked_uris) or ((t.lower(), a.lower()) in liked_tuples)
                if not is_liked:
                    continue

                q = f"{a} - {t}".strip()
                cached = cache.get(q)
                if cached and cached.get("videoId"):
                    vid = cached["videoId"]
                    desc = cached.get("title", f"{a} - {t}")
                    tracks_to_like[vid] = desc
                else:
                    unmatched_liked_tracks.append((file_name, a, t))

    total_unique_to_like = len(tracks_to_like)
    logger.info(f"Total unique songs to LIKE across all 15 playlists: {total_unique_to_like}")
    if unmatched_liked_tracks:
        logger.warning(f"Unmatched tracks count: {len(unmatched_liked_tracks)}")

    # 3. Load previous progress if any
    already_liked = load_liked_progress()
    logger.info(f"Previously marked as liked in progress file: {len(already_liked)}")

    remaining_ids = [vid for vid in tracks_to_like.keys() if vid not in already_liked]
    logger.info(f"Remaining songs to rate LIKE: {len(remaining_ids)}")

    if not remaining_ids:
        logger.info("All tracks have already been liked!")
        return

    success_count = 0
    fail_count = 0
    consecutive_auth_errors = 0

    for idx, vid in enumerate(remaining_ids, 1):
        desc = tracks_to_like[vid]
        try:
            yt.rate_song(vid, "LIKE")
            already_liked.add(vid)
            success_count += 1
            consecutive_auth_errors = 0
            if idx % 25 == 0 or idx == len(remaining_ids):
                logger.info(f"[{idx}/{len(remaining_ids)}] Liked: '{desc}' ({vid}) - Total success: {success_count} / {len(already_liked)} total")
                save_liked_progress(already_liked)
        except Exception as e:
            fail_count += 1
            logger.error(f"Failed to like '{desc}' ({vid}): {e}")
            if "401" in str(e) or "Unauthorized" in str(e):
                consecutive_auth_errors += 1
                if consecutive_auth_errors >= 3:
                    logger.error("Authentication expired (401 Unauthorized)! Halting run to preserve session.")
                    save_liked_progress(already_liked)
                    break
            else:
                consecutive_auth_errors = 0
            time.sleep(1.0)

        time.sleep(0.2)

    save_liked_progress(already_liked)
    logger.info(f"\n{'='*50}\nFinished! Successfully liked {success_count} songs. Failed: {fail_count}. Total liked set: {len(already_liked)}\n{'='*50}")

if __name__ == "__main__":
    main()
