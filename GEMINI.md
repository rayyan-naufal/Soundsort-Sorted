# SoundSort AI — Project Rules & Operational Guidelines

This document contains critical rules, learnings, and conventions established for this project. The AI assistant must strictly follow these guidelines in all future turns and sessions.

---

## 1. YouTube Music API & Synchronization Rules

### 1.1 Always Set `duplicates=True`
- **Rule**: When calling `ytmusic.add_playlist_items(playlistId, videoIds, duplicates=True)`, **always** pass `duplicates=True`.
- **Reason**: When `duplicates=False`, if even a single video ID in the batch already exists in the playlist (or appears multiple times in the batch), YouTube Music's API responds with `STATUS_FAILED` (prompting `confirmDialogRenderer: One or more of the tracks are already in your playlist`). The entire batch is rejected silently without throwing an exception. Setting `duplicates=True` sends `DEDUPE_OPTION_SKIP`, allowing all tracks to be added smoothly.
- **User Preference**: The user explicitly requires playlists to match CSV row counts **1:1**, including intended duplicate tracks.

### 1.2 Chunked Addition (Max 50 Tracks per Batch)
- **Rule**: Never send more than 50 track IDs in a single `add_playlist_items` call.
- **Implementation**:
  ```python
  chunk_size = 50
  for i in range(0, len(video_ids), chunk_size):
      chunk = video_ids[i:i + chunk_size]
      res = ytmusic.add_playlist_items(playlist_id, chunk, duplicates=True)
  ```
- **Reason**: Sending large batches (100+ items) frequently results in HTTP connection drops, payload timeouts, or empty JSON responses (`Expecting value: line 1 column 1`).

### 1.3 Response Validation (ytmusicapi Does Not Raise Exceptions on Failure)
- **Rule**: Never assume `add_playlist_items` succeeded just because it did not raise an Exception.
- **Implementation**: Always inspect the returned dictionary:
  ```python
  if isinstance(res, dict) and "SUCCEEDED" in res.get("status", ""):
      # Succeeded
  elif isinstance(res, str) and "SUCCEEDED" in res:
      # Succeeded
  else:
      # Failed or needs fallback
  ```
- **Tracking**: Only set `track.is_synced = True` or increment `added_count` for tracks that genuinely returned `STATUS_SUCCEEDED`.

### 1.4 Anti-Bloat & Pre-Sync Verification
- **Rule**: Never blindly upload full batches into an existing playlist ID without verifying current playlist tracks.
- **Reason**: If a script is interrupted and re-run on the same playlist with `duplicates=True`, all tracks will be added a second time, bloating the playlist beyond the CSV row count.
- **Implementation**:
  - If `current_count == 0`: safe to upload full batch.
  - If `0 < current_count <= target_count`: compute delta (`Counter(target) - Counter(current)`) and add only missing tracks.
  - If `current_count > target_count`: automatically rebuild the playlist cleanly (create new, add exact target tracks, delete old bloated playlist).

---

## 2. Smart Song Search & Matching Strategy

### 2.1 Multi-Stage Search Query Formatting
When matching Spotify / Exportify CSV songs to YouTube Music:
1. **Clean Metadata**: Strip junk tags from titles, e.g. `(Radio Edit)`, `(Remastered ...)`, `[Official Video]`, `(Deluxe Edition)`, `[HQ]`, `(feat. ...)`.
2. **Avoid Rigid Hyphen Search**: Do not use rigid `Artist - Title`. Replace ` - ` with spaces (`f"{artist} {title}"`), as YouTube Music search handles space-separated tokens much better.
3. **Multi-Artist Fallback**: If `artist` contains multiple names separated by `,`, `/`, `&`, or `;`, also try searching with the primary artist alone: `f"{primary_artist} {clean_title}"`.
4. **Filter Hierarchy**:
   - Attempt 1: `ytmusic.search(query, filter="songs", limit=2)`
   - Attempt 2: `ytmusic.search(query, filter="videos", limit=2)`
   - Attempt 3: `ytmusic.search(query, limit=2)` (unfiltered)

### 2.2 Search Caching (`backend/data/yt_match_cache.json`)
- All search matches must be cached in `backend/data/yt_match_cache.json` under `{"query": {"videoId": "...", "title": "..."}}`.
- **Do not cache transient network errors as `None`**. Only mark as unmatched after all fallback attempts fail.
- Periodically save cache to disk during large batch operations so progress is never lost.

---

## 3. Exportify CSV & Playlist Naming Conventions

### 3.1 Playlist Naming Standard
- **Format**: `SS: <FileNameWithoutExtension>`
- **Examples**:
  - `EDM.csv` ➔ `SS: EDM`
  - `Liked_Songs.csv` ➔ `SS: Liked_Songs`
  - `rn1990s.csv` ➔ `SS: rn1990s`
  - `rn.78s.csv` ➔ `SS: rn.78s`
  - `internieche.csv` ➔ `SS: internieche`
- **Source Directory**: `~/Documents/exportify`
- **Target Count**: Strict **1:1** row matching with the CSV file.

---

## 4. Automation Scripts in `backend/scripts/`

- [`sync_exportify_all.py`](file:///c:/Rayyans/01_Rayyan/Music%20Transfer/backend/scripts/sync_exportify_all.py): Complete pipeline to process all CSVs in the exportify folder, search YouTube Music, create playlists, and add tracks in 50-item chunks.
- [`sync_to_exact_1to1.py`](file:///c:/Rayyans/01_Rayyan/Music%20Transfer/backend/scripts/sync_to_exact_1to1.py): Verifies current tracks in YouTube Music playlists against CSV rows and adds only missing instances (including intended duplicates) to guarantee a 1:1 match without creating unwanted duplicate tracks.
- [`smart_top_up.py`](file:///c:/Rayyans/01_Rayyan/Music%20Transfer/backend/scripts/smart_top_up.py): Recovers previously unmatched or dropped tracks using multi-stage smart search.
- [`like_songs_from_csv.py`](file:///c:/Rayyans/01_Rayyan/Music%20Transfer/backend/scripts/like_songs_from_csv.py): Cross-references songs in all 15 transferred playlists against `Liked_Songs.csv` and applies thumbs-up (`LIKE`) ratings via `ytmusic.rate_song(videoId, 'LIKE')`. Tracks progress in `backend/data/liked_songs_progress.json`.

---

## 5. Authentication & Environment

- **Auth File**: `backend/data/ytmusic_auth.json` (contains parsed headers/cookies from YouTube Music DevTools).
- **Session Expiry**: If calls return `Expecting value: line 1 column 1` or 401 errors, prompt the user to update request headers in the web UI (`http://127.0.0.1:8000/api/settings` -> Settings modal).
- **Check Status**: `yt_service.is_authenticated()` checks connectivity by calling `get_library_playlists(limit=1)`.

---

## 6. Incremental Playlist Updates (Deduplication Rules)

When the user updates CSV files in `~/Documents/exportify`:
1. **Never Recreate Playlists**: Retain existing YouTube Music playlist IDs mapped in `backend/data/exportify_sync_summary.json`.
2. **Delta Addition Only**:
   - Query current tracks directly from the existing YouTube playlist using `ytmusic.get_playlist(pl_id, limit=None)`.
   - Calculate frequency of each video ID in the updated CSV vs. current playlist (`Counter(target_vids) - Counter(current_vids)`).
   - Only call `add_playlist_items` for the delta tracks (`tgt_count > cur_count`).
   - This ensures existing songs are untouched, no duplicate songs are added, and playlists stay 1:1 with updated CSVs.
3. **Follow-Up Liking**: If new songs are added to playlists that are also present in `Liked_Songs.csv`, run `like_songs_from_csv.py` to like newly added matching tracks.

