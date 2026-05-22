#!/usr/bin/env python3
"""
trakt-tvtime-sync
Polls Trakt watch history and marks episodes/movies as watched on TVTime.

TVTime API: https://api2.tozelabs.com/v2  (mobile API, no Selenium needed)
Auth: POST /signin → tvst_access_token
TVTime show IDs = TVDB IDs (TVTime owns TVDB → direct mapping from Trakt)
"""

import os
import json
import time
import logging
import requests
from datetime import datetime, timezone, timedelta
from pathlib import Path

# ─── Config from environment ────────────────────────────────────────────────
TRAKT_CLIENT_ID  = os.environ["TRAKT_CLIENT_ID"]
TRAKT_USERNAME   = os.environ["TRAKT_USERNAME"]
TVTIME_USERNAME  = os.environ.get("TVTIME_USERNAME") or os.environ["TVTIME_USER"]
TVTIME_PASSWORD  = os.environ["TVTIME_PASSWORD"]
SYNC_INTERVAL    = int(os.environ.get("SYNC_INTERVAL", "1800"))
TRACK_MOVIES     = os.environ.get("TRACK_MOVIES", "true").lower() == "true"
# How far back to look on first run (hours). Default 24h to avoid mass-importing.
INITIAL_LOOKBACK = int(os.environ.get("INITIAL_LOOKBACK_HOURS", "24"))

STATE_FILE   = Path("/data/state.json")
TVTIME_BASE  = "https://api2.tozelabs.com/v2"
TRAKT_BASE   = "https://api.trakt.tv"
UA           = "TVTime/5.0 (Android)"  # Mobile UA to hit the mobile API endpoint

# ─── Logging ────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("sync")

# ─── State ──────────────────────────────────────────────────────────────────
def load_state() -> dict:
    if STATE_FILE.exists():
        with open(STATE_FILE) as f:
            return json.load(f)
    start = (datetime.now(timezone.utc) - timedelta(hours=INITIAL_LOOKBACK))
    start_str = start.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    log.info(f"No state file found. Starting from {start_str} ({INITIAL_LOOKBACK}h ago).")
    return {
        "last_sync":      start_str,
        "tvtime_token":   None,
        "episode_cache":  {},   # "tvdb_show_id:SxxExx" → tvtime_episode_id
    }

def save_state(state: dict):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)

# ─── TVTime auth ─────────────────────────────────────────────────────────────
def tvtime_login() -> str:
    """Returns tvst_access_token string."""
    log.info(f"Authenticating TVTime as '{TVTIME_USERNAME}'...")
    r = requests.post(
        f"{TVTIME_BASE}/signin",
        data={"username": TVTIME_USERNAME, "password": TVTIME_PASSWORD},
        headers={"User-Agent": UA},
        timeout=15,
    )
    r.raise_for_status()
    data = r.json()
    if data.get("result") != "OK":
        raise RuntimeError(f"TVTime login failed: {data.get('message', data)}")
    log.info(f"TVTime auth OK (user_id={data.get('id')})")
    return data["tvst_access_token"]

def tvt_headers(token: str) -> dict:
    return {"TVST_ACCESS_TOKEN": token, "User-Agent": UA}

# ─── TVTime episode lookup (TVDB ID = TVTime show ID) ───────────────────────
def tvtime_get_episode_id(tvdb_show_id: int, season: int, episode: int,
                           token: str, cache: dict) -> str | None:
    """
    Returns TVTime episode ID for a given TVDB show + season + episode.
    Caches the entire season on first fetch (batch lookup).
    """
    key = f"{tvdb_show_id}:S{season:02d}E{episode:02d}"
    if key in cache:
        return cache[key]

    # Populate cache for the whole season in one request
    try:
        r = requests.get(
            f"{TVTIME_BASE}/show/{tvdb_show_id}/seasons/{season}",
            headers=tvt_headers(token),
            timeout=15,
        )
        if r.status_code == 404:
            log.warning(f"TVTime: show/season not found — tvdb_id={tvdb_show_id} S{season:02d}")
            cache[key] = None  # Negative-cache so we don't retry
            return None
        r.raise_for_status()
    except requests.RequestException as e:
        log.error(f"TVTime season fetch error: {e}")
        return None

    episodes = r.json()
    if not isinstance(episodes, list):
        log.warning(f"TVTime: unexpected season response for tvdb_id={tvdb_show_id} S{season:02d}: {episodes}")
        return None

    for ep in episodes:
        ep_key = f"{tvdb_show_id}:S{season:02d}E{int(ep['number']):02d}"
        cache[ep_key] = str(ep["id"])

    if key not in cache:
        log.warning(f"TVTime: episode not found in season data — {key}")
        cache[key] = None  # Negative-cache
    return cache.get(key)

# ─── TVTime mark episode watched ─────────────────────────────────────────────
def tvtime_watch_episode(ep_id: str, token: str) -> str:
    """Returns 'ok', 'reauth', or 'error'."""
    try:
        r = requests.post(
            f"{TVTIME_BASE}/watched_episodes/episode/{ep_id}",
            headers=tvt_headers(token),
            timeout=15,
        )
        if r.status_code == 401:
            return "reauth"
        if r.status_code in (200, 201):
            return "ok"
        log.warning(f"TVTime watch episode {ep_id}: HTTP {r.status_code} — {r.text[:120]}")
        return "error"
    except requests.RequestException as e:
        log.error(f"TVTime watch episode error: {e}")
        return "error"

# ─── TVTime mark movie watched ───────────────────────────────────────────────
# NOTE: TVTime movie tracking uses msapi.tvtime.com endpoints, not api2.tozelabs.com.
# The exact "mark watched" endpoint for movies is undocumented and subject to change.
# This implementation uses an educated guess based on the episode pattern.
# If movies don't mark correctly, check plex-tvtime-py source for the correct endpoint.

TVTIME_MSAPI = "https://msapi.tvtime.com/prod/v1"
TVTIME_API_KEY = "LhqxB7GE9a95beFHqiNC85GHdrX8hNi34H2uQ7QG"  # Public API key from TVTime docs

def tvtime_watch_movie(tmdb_id: int, title: str, token: str) -> str:
    """
    Attempt to mark a movie as watched via TVTime API.
    Returns 'ok', 'reauth', 'skip', or 'error'.
    Uses tmdb_id as TVTime movie ID (TVTime uses TMDB for movies).
    """
    try:
        r = requests.post(
            f"{TVTIME_MSAPI}/tracking/cgw/checkin/movies/{tmdb_id}",
            headers={
                "TVST_ACCESS_TOKEN": token,
                "x-api-key": TVTIME_API_KEY,
                "Authorization": f"Bearer {token}",
                "User-Agent": UA,
            },
            timeout=15,
        )
        if r.status_code == 401:
            return "reauth"
        if r.status_code in (200, 201):
            return "ok"
        if r.status_code == 404:
            log.warning(f"TVTime: movie not found — '{title}' (tmdb_id={tmdb_id})")
            return "skip"
        log.warning(f"TVTime watch movie '{title}': HTTP {r.status_code} — {r.text[:120]}")
        return "error"
    except requests.RequestException as e:
        log.error(f"TVTime watch movie error: {e}")
        return "error"

# ─── Trakt API ───────────────────────────────────────────────────────────────
def trakt_headers() -> dict:
    return {
        "trakt-api-key": TRAKT_CLIENT_ID,
        "trakt-api-version": "2",
        "Content-Type": "application/json",
    }

def trakt_history(media_type: str, start_at: str) -> list:
    """
    Fetches full paginated history of type 'episodes' or 'movies' since start_at.
    Trakt timestamps are ISO 8601 UTC.
    """
    url = f"{TRAKT_BASE}/users/{TRAKT_USERNAME}/history/{media_type}"
    params = {"start_at": start_at, "limit": 100, "page": 1}
    items = []
    while True:
        try:
            r = requests.get(url, headers=trakt_headers(), params=params, timeout=15)
            r.raise_for_status()
        except requests.RequestException as e:
            log.error(f"Trakt history fetch error: {e}")
            break
        data = r.json()
        if not data:
            break
        items.extend(data)
        total_pages = int(r.headers.get("X-Pagination-Page-Count", 1))
        if params["page"] >= total_pages:
            break
        params["page"] += 1
    return items

# ─── Main sync loop ──────────────────────────────────────────────────────────
def do_sync(state: dict) -> dict:
    # Re-auth if missing token
    if not state.get("tvtime_token"):
        state["tvtime_token"] = tvtime_login()

    token = state["tvtime_token"]
    last_sync = state["last_sync"]
    ep_cache = state.setdefault("episode_cache", {})

    log.info(f"── Sync start ─ since {last_sync} ──")

    # ── Episodes ──────────────────────────────────────────────────────────────
    episodes = trakt_history("episodes", last_sync)
    log.info(f"Trakt: {len(episodes)} new episode(s)")

    ok_ep = skip_ep = fail_ep = 0
    for item in episodes:
        show   = item["show"]
        ep     = item["episode"]
        title  = show["title"]
        season = ep["season"]
        epnum  = ep["number"]
        tvdb   = show["ids"].get("tvdb")

        if not tvdb:
            log.warning(f"Skipping '{title}' — no TVDB ID in Trakt data")
            skip_ep += 1
            continue

        ep_id = tvtime_get_episode_id(tvdb, season, epnum, token, ep_cache)
        if not ep_id:
            log.warning(f"Skipping '{title}' S{season:02d}E{epnum:02d} — not found on TVTime")
            skip_ep += 1
            continue

        result = tvtime_watch_episode(ep_id, token)
        if result == "reauth":
            log.info("TVTime token expired — re-authenticating...")
            token = tvtime_login()
            state["tvtime_token"] = token
            result = tvtime_watch_episode(ep_id, token)

        if result == "ok":
            log.info(f"  ✓ {title}  S{season:02d}E{epnum:02d}")
            ok_ep += 1
        else:
            fail_ep += 1

        time.sleep(0.4)  # Be polite to TVTime

    log.info(f"Episodes: ✓{ok_ep}  skip={skip_ep}  fail={fail_ep}")

    # ── Movies ────────────────────────────────────────────────────────────────
    if TRACK_MOVIES:
        movies = trakt_history("movies", last_sync)
        log.info(f"Trakt: {len(movies)} new movie(s)")

        ok_mv = skip_mv = fail_mv = 0
        for item in movies:
            movie = item["movie"]
            title = movie["title"]
            tmdb  = movie["ids"].get("tmdb")

            if not tmdb:
                log.warning(f"Skipping movie '{title}' — no TMDB ID")
                skip_mv += 1
                continue

            result = tvtime_watch_movie(tmdb, title, token)
            if result == "reauth":
                log.info("TVTime token expired — re-authenticating...")
                token = tvtime_login()
                state["tvtime_token"] = token
                result = tvtime_watch_movie(tmdb, title, token)

            if result == "ok":
                log.info(f"  ✓ Movie: {title} (tmdb={tmdb})")
                ok_mv += 1
            elif result == "skip":
                skip_mv += 1
            else:
                fail_mv += 1

            time.sleep(0.4)

        log.info(f"Movies:  ✓{ok_mv}  skip={skip_mv}  fail={fail_mv}")
    else:
        log.info("Movies: disabled (TRACK_MOVIES=false)")

    # Update last_sync timestamp
    state["last_sync"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
    state["episode_cache"] = ep_cache
    log.info(f"── Sync done ─ next in {SYNC_INTERVAL}s ──")
    return state


def main():
    log.info("=" * 50)
    log.info("  trakt-tvtime-sync  starting up")
    log.info(f"  Trakt user : {TRAKT_USERNAME}")
    log.info(f"  TVTime user: {TVTIME_USERNAME}")
    log.info(f"  Interval   : {SYNC_INTERVAL}s ({SYNC_INTERVAL//60}min)")
    log.info(f"  Movies     : {'yes' if TRACK_MOVIES else 'no'}")
    log.info("=" * 50)

    state = load_state()
    save_state(state)  # Verify /data is writable at startup

    while True:
        try:
            state = do_sync(state)
            save_state(state)
        except Exception as e:
            log.error(f"Unhandled sync error: {e}", exc_info=True)
        time.sleep(SYNC_INTERVAL)


if __name__ == "__main__":
    main()
