import os
import json
import time
import logging
from pathlib import Path
from typing import List, Dict, Any, Optional, Tuple
from ytmusicapi import YTMusic, OAuthCredentials
from ytmusicapi.auth.oauth import RefreshingToken
from backend.services.storage import (
    TrackItem,
    YTMUSIC_AUTH_FILE,
    YTMUSIC_OAUTH_FILE,
    get_settings,
    save_settings,
)

logger = logging.getLogger(__name__)


def parse_oauth_client_json(raw_json: str) -> Tuple[Optional[str], Optional[str]]:
    """
    Extracts (client_id, client_secret) from a Google Cloud Console downloaded
    client_secret_*.json string (handles 'installed', 'web', or flat object).
    """
    data = json.loads(raw_json)
    if not isinstance(data, dict):
        return None, None
    section = data.get("installed") or data.get("web") or data
    if isinstance(section, dict):
        cid = str(section.get("client_id", "")).strip()
        csec = str(section.get("client_secret", "")).strip()
        return cid or None, csec or None
    return None, None


class YTMusicSyncService:
    TV_CLIENT_NAME = "TVHTML5"
    TV_CLIENT_VERSION = "7.20250101.00.00"

    def __init__(self):
        self._ytmusic: Optional[YTMusic] = None
        self._search_ytmusic: Optional[YTMusic] = None
        self._auth_mode: str = "none"  # "oauth" | "browser" | "none"
        self._pending_oauth: Optional[Dict[str, Any]] = None
        self._init_client()

    def _get_active_browser_auth_file(self) -> Optional[str]:
        candidates = [
            YTMUSIC_AUTH_FILE,
            os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "data", "ytmusic_auth.json"),
            os.path.join(os.path.dirname(os.path.dirname(__file__)), "data", "ytmusic_auth.json"),
        ]
        for path in candidates:
            if os.path.exists(path) and os.path.getsize(path) > 10:
                return path
        return None

    def _get_active_oauth_file(self) -> Optional[str]:
        candidates = [
            YTMUSIC_OAUTH_FILE,
            os.path.join(os.path.dirname(YTMUSIC_AUTH_FILE), "oauth.json"),
            os.path.join(os.getcwd(), "oauth.json"),
            os.path.join(os.getcwd(), "data", "oauth.json"),
        ]
        for path in candidates:
            if os.path.exists(path) and os.path.getsize(path) > 10:
                return path
        return None

    def _build_authenticated_client(self) -> Tuple[Optional[YTMusic], str]:
        """
        Creates an authenticated YTMusic client using the preferred/available auth mode.
        Returns (client, auth_mode).
        """
        settings = get_settings()
        preferred = getattr(settings, "ytmusic_auth_method", "oauth") or "oauth"

        def try_oauth() -> Optional[YTMusic]:
            oauth_file = self._get_active_oauth_file()
            cid = (settings.ytmusic_oauth_client_id or "").strip()
            csec = (settings.ytmusic_oauth_client_secret or "").strip()
            if oauth_file and cid and csec:
                try:
                    creds = OAuthCredentials(client_id=cid, client_secret=csec)
                    yt = YTMusic(oauth_file, oauth_credentials=creds)
                    # YouTube Music InnerTube enforces TVHTML5 client for TV Device OAuth tokens
                    yt.context["context"]["client"]["clientName"] = self.TV_CLIENT_NAME
                    yt.context["context"]["client"]["clientVersion"] = self.TV_CLIENT_VERSION
                    return yt
                except Exception as e:
                    logger.warning(f"Failed to initialize YTMusic with OAuth file {oauth_file}: {e}")
            return None

        def try_browser() -> Optional[YTMusic]:
            browser_file = self._get_active_browser_auth_file()
            if browser_file:
                try:
                    return YTMusic(browser_file)
                except Exception as e:
                    logger.warning(f"Failed to initialize YTMusic with browser auth file {browser_file}: {e}")
            return None

        if preferred == "browser":
            client = try_browser()
            if client:
                return client, "browser"
            client = try_oauth()
            if client:
                return client, "oauth"
        else:
            client = try_oauth()
            if client:
                return client, "oauth"
            client = try_browser()
            if client:
                return client, "browser"

        return None, "none"

    def _init_client(self):
        client, mode = self._build_authenticated_client()
        if client:
            self._ytmusic = client
            self._auth_mode = mode
        else:
            self._auth_mode = "none"
            # Anonymous search fallback
            try:
                self._ytmusic = YTMusic()
            except Exception:
                self._ytmusic = None

        # Always keep an anonymous WEB_REMIX client for fast, unlimited native song search
        if not self._search_ytmusic:
            try:
                self._search_ytmusic = YTMusic()
            except Exception:
                self._search_ytmusic = None

    def get_auth_mode(self) -> str:
        return self._auth_mode

    def _parse_tv_playlists(self, resp: Dict[str, Any], limit: int = 100) -> List[Dict[str, Any]]:
        playlists: List[Dict[str, Any]] = []
        try:
            sections = (
                resp.get("contents", {})
                .get("tvBrowseRenderer", {})
                .get("content", {})
                .get("tvSecondaryNavRenderer", {})
                .get("sections", [])
            )
            items = []
            for sec in sections:
                tabs = sec.get("tvSecondaryNavSectionRenderer", {}).get("tabs", [])
                for t in tabs:
                    tr = t.get("tabRenderer", {})
                    if tr.get("selected") or tr.get("endpoint", {}).get("browseEndpoint", {}).get("browseId") == "FEmusic_liked_playlists":
                        items = (
                            tr.get("content", {})
                            .get("tvSurfaceContentRenderer", {})
                            .get("content", {})
                            .get("gridRenderer", {})
                            .get("items", [])
                        )
                        if items:
                            break
                if items:
                    break

            for it in items:
                tile = it.get("tileRenderer", {})
                meta = tile.get("metadata", {}).get("tileMetadataRenderer", {})
                title = "".join(r.get("text", "") for r in meta.get("title", {}).get("runs", [])).strip()
                bid = tile.get("onSelectCommand", {}).get("browseEndpoint", {}).get("browseId", "")
                pid = bid[2:] if bid.startswith("VL") else bid
                if title and pid:
                    playlists.append({"playlistId": pid, "title": title})
                if limit and len(playlists) >= limit:
                    break
        except Exception as e:
            logger.warning(f"Failed parsing TV playlists: {e}")
        return playlists

    def _parse_tv_track_tile(self, tile: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        meta = tile.get("metadata", {}).get("tileMetadataRenderer", {})
        title = "".join(r.get("text", "") for r in meta.get("title", {}).get("runs", [])).strip()
        if not title:
            return None
        lines = meta.get("lines", [])
        artist = ""
        if lines:
            artist = (
                lines[0]
                .get("lineRenderer", {})
                .get("items", [{}])[0]
                .get("lineItemRenderer", {})
                .get("text", {})
                .get("simpleText", "")
                .strip()
            )
        vid = (
            tile.get("onSelectCommand", {}).get("watchEndpoint", {}).get("videoId", "")
            or tile.get("contentId", "")
        )
        thumbs = (
            tile.get("header", {})
            .get("tileHeaderRenderer", {})
            .get("thumbnail", {})
            .get("thumbnails", [])
        )
        return {
            "title": title,
            "artists": [{"name": artist or "Unknown Artist"}],
            "album": {},
            "thumbnails": thumbs,
            "videoId": vid,
            "duration": "",
        }

    def get_library_playlists(self, limit: int = 100) -> List[Dict[str, Any]]:
        if not self._ytmusic:
            self._init_client()
        if self._auth_mode == "oauth":
            resp = self._ytmusic._send_request("browse", {"browseId": "FEmusic_liked_playlists"})
            return self._parse_tv_playlists(resp, limit=limit)
        return self._ytmusic.get_library_playlists(limit=limit)

    def get_liked_songs(self, limit: Optional[int] = None) -> Dict[str, Any]:
        if not self._ytmusic:
            self._init_client()
        if self._auth_mode != "oauth":
            return self._ytmusic.get_liked_songs(limit=limit)

        tracks: List[Dict[str, Any]] = []
        resp = self._ytmusic._send_request("browse", {"browseId": "VLLM"})
        pv = (
            resp.get("contents", {})
            .get("tvBrowseRenderer", {})
            .get("content", {})
            .get("tvSurfaceContentRenderer", {})
            .get("content", {})
            .get("twoColumnRenderer", {})
            .get("rightColumn", {})
            .get("playlistVideoListRenderer", {})
        )

        def collect_tiles(tile_list):
            for item in tile_list:
                tr = item.get("tileRenderer")
                if tr:
                    parsed = self._parse_tv_track_tile(tr)
                    if parsed:
                        tracks.append(parsed)
                        if limit and len(tracks) >= limit:
                            return True
            return False

        if collect_tiles(pv.get("contents", [])):
            return {"tracks": tracks}

        continuations = pv.get("continuations", [])
        max_pages = 250
        page = 0
        while continuations and page < max_pages:
            page += 1
            token = continuations[0].get("nextContinuationData", {}).get("continuation")
            if not token:
                break
            c_resp = self._ytmusic._send_request("browse", {}, additionalParams=f"&continuation={token}&ctoken={token}")
            cont = c_resp.get("continuationContents", {}).get("playlistVideoListContinuation", {})
            if collect_tiles(cont.get("contents", [])):
                break
            continuations = cont.get("continuations", [])

        return {"tracks": tracks}

    def is_authenticated(self) -> bool:
        client, mode = self._build_authenticated_client()
        if not client or mode == "none":
            self._auth_mode = "none"
            return False
        try:
            if mode == "oauth":
                resp = client._send_request("browse", {"browseId": "FEmusic_liked_playlists"})
                if "contents" not in resp:
                    raise ValueError("Empty response from YouTube Music OAuth browse")
            else:
                client.get_library_playlists(limit=1)
            self._ytmusic = client
            self._auth_mode = mode
            return True
        except Exception as e:
            logger.warning(f"is_authenticated check failed ({mode}): {e}")
            return False

    def start_oauth_device_flow(
        self,
        client_id: Optional[str] = None,
        client_secret: Optional[str] = None,
        client_json: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Initiates Google TV / Limited Input Device OAuth 2.0 flow.
        Returns user_code and verification_url for the user to approve in browser.
        """
        try:
            settings = get_settings()

            cid = (client_id or "").strip()
            csec = (client_secret or "").strip()

            if client_json and client_json.strip():
                try:
                    parsed_cid, parsed_csec = parse_oauth_client_json(client_json.strip())
                    if parsed_cid:
                        cid = parsed_cid
                    if parsed_csec:
                        csec = parsed_csec
                except Exception as e:
                    return {"success": False, "error": f"Invalid Google OAuth JSON file: {e}"}

            # Fallback to previously saved credentials if omitted in UI
            if not cid:
                cid = (settings.ytmusic_oauth_client_id or "").strip()
            if not csec:
                csec = (settings.ytmusic_oauth_client_secret or "").strip()

            if not cid or not csec:
                return {
                    "success": False,
                    "error": "Please provide both Google OAuth Client ID and Client Secret (TVs and Limited Input devices type).",
                }

            # Save client credentials for future auto-refresh
            settings.ytmusic_oauth_client_id = cid
            settings.ytmusic_oauth_client_secret = csec
            save_settings(settings)

            creds = OAuthCredentials(client_id=cid, client_secret=csec)
            code_data = creds.get_code()

            if not isinstance(code_data, dict) or not code_data.get("device_code") or not code_data.get("user_code"):
                err_desc = ""
                if isinstance(code_data, dict):
                    err_desc = code_data.get("error_description") or code_data.get("error") or str(code_data)
                return {
                    "success": False,
                    "error": (
                        f"Google rejected the OAuth client ({err_desc}). "
                        "Make sure you enabled YouTube Data API v3 and created an OAuth Client ID of type "
                        "'TVs and Limited Input devices'."
                    ),
                }

            verification_url = code_data.get("verification_url", "https://www.google.com/device")
            user_code = code_data["user_code"]
            device_code = code_data["device_code"]
            expires_in = int(code_data.get("expires_in", 1800))
            interval = max(int(code_data.get("interval", 5)), 3)

            self._pending_oauth = {
                "client_id": cid,
                "client_secret": csec,
                "device_code": device_code,
                "user_code": user_code,
                "verification_url": verification_url,
                "expires_at": time.time() + expires_in,
                "interval": interval,
            }

            return {
                "success": True,
                "device_code": device_code,
                "user_code": user_code,
                "verification_url": verification_url,
                "verification_url_complete": f"{verification_url}?user_code={user_code}",
                "expires_in": expires_in,
                "interval": interval,
            }
        except Exception as e:
            logger.error(f"start_oauth_device_flow failed: {e}")
            return {"success": False, "error": str(e)}

    def poll_oauth_device_flow(self, device_code: Optional[str] = None) -> Dict[str, Any]:
        """
        Polls Google OAuth token endpoint to check whether the user approved the device code.
        """
        pending = self._pending_oauth
        if not pending:
            if self._auth_mode == "oauth" and self.is_authenticated():
                return {
                    "status": "connected",
                    "success": True,
                    "auth_mode": "oauth",
                    "message": "Already connected to YouTube Music via OAuth 2.0 (Auto-Refresh)!",
                }
            return {"status": "error", "success": False, "error": "No active OAuth login session. Please generate a new code."}

        target_code = (device_code or pending.get("device_code") or "").strip()
        if not target_code:
            return {"status": "error", "success": False, "error": "Missing device_code."}

        if time.time() > pending.get("expires_at", 0):
            self._pending_oauth = None
            return {"status": "expired", "success": False, "error": "Login code expired. Please generate a new code."}

        try:
            creds = OAuthCredentials(
                client_id=pending["client_id"],
                client_secret=pending["client_secret"],
            )
            raw_token = creds.token_from_code(target_code)

            if not isinstance(raw_token, dict):
                return {"status": "error", "success": False, "error": "Unexpected response from Google OAuth."}

            if "error" in raw_token:
                err = raw_token.get("error")
                if err == "authorization_pending":
                    return {"status": "pending", "success": False}
                if err == "slow_down":
                    return {"status": "slow_down", "success": False}
                if err == "expired_token":
                    self._pending_oauth = None
                    return {"status": "expired", "success": False, "error": "Login code expired. Please generate a new code."}
                if err == "access_denied":
                    self._pending_oauth = None
                    return {"status": "denied", "success": False, "error": "Access was denied during Google login."}
                err_desc = raw_token.get("error_description") or err
                return {"status": "error", "success": False, "error": f"OAuth error: {err_desc}"}

            if not raw_token.get("access_token") or not raw_token.get("refresh_token"):
                return {
                    "status": "error",
                    "success": False,
                    "error": "Google did not return a refresh_token. Please try generating a new login code.",
                }

            # Persist token in ytmusicapi RefreshingToken format
            refresh_token_expires_in = raw_token.get("refresh_token_expires_in", raw_token.get("expires_in", 3600))
            ref_token = RefreshingToken(
                credentials=creds,
                access_token=raw_token["access_token"],
                refresh_token=raw_token["refresh_token"],
                scope=raw_token.get("scope", "https://www.googleapis.com/auth/youtube"),
                token_type=raw_token.get("token_type", "Bearer"),
                expires_in=refresh_token_expires_in,
            )
            ref_token.update(raw_token)
            ref_token.local_cache = Path(YTMUSIC_OAUTH_FILE)

            # Update app settings to prefer OAuth
            settings = get_settings()
            settings.ytmusic_auth_method = "oauth"
            settings.ytmusic_oauth_client_id = pending["client_id"]
            settings.ytmusic_oauth_client_secret = pending["client_secret"]
            settings.ytmusic_is_connected = True
            save_settings(settings)

            self._pending_oauth = None
            self._init_client()

            if self.is_authenticated():
                return {
                    "status": "connected",
                    "success": True,
                    "auth_mode": "oauth",
                    "message": "Successfully connected to YouTube Music via OAuth 2.0 (Auto-Refresh)!",
                }
            else:
                return {
                    "status": "error",
                    "success": False,
                    "error": "Token saved, but verification with YouTube Music failed. Make sure the selected Google account has a YouTube Music channel.",
                }
        except Exception as e:
            logger.error(f"poll_oauth_device_flow failed: {e}")
            return {"status": "error", "success": False, "error": str(e)}

    def cancel_oauth_device_flow(self):
        self._pending_oauth = None

    def disconnect_auth(self, clear_credentials: bool = False) -> Dict[str, Any]:
        """
        Disconnects active YouTube Music session (removes saved token/header files).
        Keeps OAuth Client ID/Secret by default so re-login with another account is instant.
        """
        self._pending_oauth = None
        for path in [YTMUSIC_OAUTH_FILE, YTMUSIC_AUTH_FILE]:
            if os.path.exists(path):
                try:
                    os.remove(path)
                except Exception as e:
                    logger.warning(f"Could not remove {path}: {e}")

        settings = get_settings()
        settings.ytmusic_is_connected = False
        if clear_credentials:
            settings.ytmusic_oauth_client_id = ""
            settings.ytmusic_oauth_client_secret = ""
        save_settings(settings)

        self._init_client()
        return {"success": True, "message": "Disconnected from YouTube Music."}

    def setup_browser_headers(self, raw_headers_text: str) -> Dict[str, Any]:
        """
        Accepts raw request headers copied from Chrome/Firefox DevTools
        when browsing music.youtube.com, and sets up headers_auth.json
        """
        try:
            headers_dict = {}
            lines = [l.strip() for l in raw_headers_text.strip().splitlines() if l.strip()]

            # 1. Try JSON parsing
            if raw_headers_text.strip().startswith("{") and raw_headers_text.strip().endswith("}"):
                try:
                    parsed_json = json.loads(raw_headers_text)
                    if isinstance(parsed_json, dict):
                        headers_dict.update(parsed_json)
                except Exception:
                    pass

            # 2. Try key: value single-line format
            if not headers_dict:
                for line in lines:
                    if ":" in line and not line.startswith("http"):
                        parts = line.split(":", 1)
                        k = parts[0].strip()
                        v = parts[1].strip()
                        headers_dict[k.lower()] = v

            # 3. Try Chrome/Edge DevTools alternating-line format (key \n value)
            if "cookie" not in headers_dict or "authorization" not in headers_dict:
                for i in range(len(lines) - 1):
                    key_candidate = lines[i].lower().strip().rstrip(":")
                    val_candidate = lines[i + 1].strip()
                    if key_candidate in ["cookie", "authorization", "x-goog-authuser", "x-origin", "user-agent", "x-goog-visitor-id", "origin"]:
                        headers_dict[key_candidate] = val_candidate

            # Normalize standard keys
            normalized = {}
            for k, v in headers_dict.items():
                k_clean = k.lower().strip()
                if k_clean in ["cookie", "authorization", "x-goog-authuser", "x-origin", "user-agent", "origin", "x-goog-visitor-id"]:
                    normalized[k_clean] = v

            if not normalized.get("cookie"):
                return {"success": False, "error": "Cookie header not found in the pasted text."}

            # Save to auth file
            with open(YTMUSIC_AUTH_FILE, "w", encoding="utf-8") as f:
                json.dump(normalized, f, indent=2)

            settings = get_settings()
            settings.ytmusic_auth_method = "browser"
            save_settings(settings)

            self._init_client()
            if self.is_authenticated():
                settings = get_settings()
                settings.ytmusic_is_connected = True
                settings.ytmusic_auth_method = "browser"
                save_settings(settings)
                return {"success": True, "auth_mode": "browser", "message": "Successfully connected to YouTube Music via Browser Headers!"}
            else:
                return {"success": False, "error": "Authentication failed. The cookie/authorization might be expired."}
        except Exception as e:
            return {"success": False, "error": str(e)}

    def search_best_match(self, track: TrackItem) -> Optional[Tuple[str, str]]:
        """
        Searches YouTube Music for the best match for artist & title.
        Returns (video_id, title)
        """
        if not self._ytmusic:
            self._init_client()

        search_client = self._search_ytmusic if self._auth_mode == "oauth" and self._search_ytmusic else self._ytmusic
        if not search_client:
            return None

        if track.matched_yt_id and track.source_platform == "youtube":
            return track.matched_yt_id, track.matched_yt_title or track.title

        query = f"{track.artist} {track.title}".strip()
        try:
            # 1. Search filter: songs
            results = search_client.search(query, filter="songs", limit=3)
            if results:
                top = results[0]
                return top.get("videoId"), f"{top.get('artists', [{}])[0].get('name', '')} - {top.get('title', '')}"

            # 2. Search filter: videos
            video_results = search_client.search(query, filter="videos", limit=3)
            if video_results:
                top = video_results[0]
                return top.get("videoId"), f"{top.get('artists', [{}])[0].get('name', '')} - {top.get('title', '')}"

            # 3. Generic search
            gen_results = search_client.search(query, limit=3)
            for res in gen_results:
                if res.get("videoId"):
                    return res.get("videoId"), res.get("title", "")
        except Exception as e:
            logger.warning(f"Error searching on YT Music for '{query}': {e}")

        return None

    def create_or_get_playlist(self, title: str, description: str = "") -> str:
        """
        Finds existing playlist with exact title, or creates a new one.
        Returns playlist_id.
        """
        if not self._ytmusic or not self.is_authenticated():
            raise ValueError("YouTube Music is not authenticated. Please connect your account in Settings.")

        # Check existing user playlists
        try:
            user_playlists = self.get_library_playlists(limit=100)
            for p in user_playlists:
                if p.get("title", "").strip().lower() == title.strip().lower():
                    return p["playlistId"]
        except Exception as e:
            logger.warning(f"Could not fetch existing playlists: {e}")

        # Create new playlist
        playlist_id = self._ytmusic.create_playlist(
            title=title,
            description=description or "Created automatically with SoundSort AI",
            privacy_status="PRIVATE"
        )
        return playlist_id

    def add_playlist_items(self, playlist_id: str, video_ids: List[str], duplicates: bool = True) -> int:
        if not self._ytmusic:
            self._init_client()
        if not video_ids:
            return 0

        added_count = 0
        chunk_size = 50
        for i in range(0, len(video_ids), chunk_size):
            chunk = video_ids[i:i + chunk_size]
            try:
                res = self._ytmusic.add_playlist_items(playlistId=playlist_id, videoIds=chunk, duplicates=duplicates)
                if isinstance(res, dict) and "SUCCEEDED" in res.get("status", ""):
                    added_count += len(chunk)
                elif isinstance(res, str) and "SUCCEEDED" in res:
                    added_count += len(chunk)
                else:
                    logger.warning(f"Batch add returned non-succeeded status: {res}. Falling back to single-track addition.")
                    for vid in chunk:
                        try:
                            one_res = self._ytmusic.add_playlist_items(playlistId=playlist_id, videoIds=[vid], duplicates=duplicates)
                            if (isinstance(one_res, dict) and "SUCCEEDED" in one_res.get("status", "")) or \
                               (isinstance(one_res, str) and "SUCCEEDED" in one_res):
                                added_count += 1
                        except Exception as ex:
                            logger.error(f"Failed to add track {vid}: {ex}")
            except Exception as e:
                logger.error(f"Error adding chunk to playlist {playlist_id}: {e}")
                for vid in chunk:
                    try:
                        one_res = self._ytmusic.add_playlist_items(playlistId=playlist_id, videoIds=[vid], duplicates=duplicates)
                        if (isinstance(one_res, dict) and "SUCCEEDED" in one_res.get("status", "")) or \
                           (isinstance(one_res, str) and "SUCCEEDED" in one_res):
                            added_count += 1
                    except Exception as ex:
                        logger.error(f"Failed to add single track {vid}: {ex}")
        return added_count

    def sync_subgenre_playlist(
        self, 
        subgenre_name: str, 
        tracks: List[TrackItem], 
        playlist_prefix: str = "SS: "
    ) -> Dict[str, Any]:
        """
        Syncs all tracks belonging to a subgenre into a YouTube Music playlist.
        """
        if not self.is_authenticated():
            raise ValueError("YouTube Music is not authenticated. Please connect your account first.")

        playlist_title = f"{playlist_prefix}{subgenre_name}".strip()
        description = f"Curated {subgenre_name} playlist generated by SoundSort AI. Contains {len(tracks)} tracks."

        # 1. Create or get playlist
        playlist_id = self.create_or_get_playlist(playlist_title, description)

        # 2. Match tracks to video IDs
        matched_tracks: List[Tuple[TrackItem, str]] = []
        unmatched_tracks: List[str] = []
        
        for track in tracks:
            vid_id, matched_title = self.search_best_match(track) or (None, None)
            if vid_id:
                track.matched_yt_id = vid_id
                track.matched_yt_title = matched_title
                matched_tracks.append((track, vid_id))
            else:
                unmatched_tracks.append(f"{track.artist} - {track.title}")

        # 3. Add tracks to playlist in chunks with duplicates=True
        added_count = 0
        chunk_size = 50
        successfully_added_vids = set()

        video_ids = [vid for _, vid in matched_tracks]
        for i in range(0, len(video_ids), chunk_size):
            chunk = video_ids[i:i + chunk_size]
            try:
                res = self._ytmusic.add_playlist_items(
                    playlistId=playlist_id,
                    videoIds=chunk,
                    duplicates=True
                )
                if isinstance(res, dict) and "SUCCEEDED" in res.get("status", ""):
                    added_count += len(chunk)
                    successfully_added_vids.update(chunk)
                elif isinstance(res, str) and "SUCCEEDED" in res:
                    added_count += len(chunk)
                    successfully_added_vids.update(chunk)
                else:
                    logger.warning(f"Batch add returned non-succeeded status: {res}. Falling back to single-track addition.")
                    for vid in chunk:
                        try:
                            one_res = self._ytmusic.add_playlist_items(
                                playlistId=playlist_id,
                                videoIds=[vid],
                                duplicates=True
                            )
                            if (isinstance(one_res, dict) and "SUCCEEDED" in one_res.get("status", "")) or \
                               (isinstance(one_res, str) and "SUCCEEDED" in one_res):
                                added_count += 1
                                successfully_added_vids.add(vid)
                        except Exception as ex:
                            logger.error(f"Failed to add track {vid}: {ex}")
            except Exception as e:
                logger.error(f"Failed adding chunk {i} to playlist {playlist_id}: {e}")
                for vid in chunk:
                    try:
                        one_res = self._ytmusic.add_playlist_items(
                            playlistId=playlist_id,
                            videoIds=[vid],
                            duplicates=True
                        )
                        if (isinstance(one_res, dict) and "SUCCEEDED" in one_res.get("status", "")) or \
                           (isinstance(one_res, str) and "SUCCEEDED" in one_res):
                            added_count += 1
                            successfully_added_vids.add(vid)
                    except Exception as ex:
                        logger.error(f"Failed to add track {vid}: {ex}")

        # 4. Mark is_synced accurately
        for track, vid in matched_tracks:
            if vid in successfully_added_vids:
                track.is_synced = True
            else:
                track.is_synced = False

        playlist_url = f"https://music.youtube.com/playlist?list={playlist_id}"
        return {
            "playlist_id": playlist_id,
            "playlist_title": playlist_title,
            "playlist_url": playlist_url,
            "total_requested": len(tracks),
            "added_count": added_count,
            "unmatched": unmatched_tracks
        }
