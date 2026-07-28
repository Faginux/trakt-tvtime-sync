# trakt-tvtime-sync

> ## ⚠️ Deprecated — TV Time has shut down
>
> As of July 15, 2026, [TV Time has shut down](https://tvtime.com) (see [coverage with date](https://www.macrumors.com/2026/07/02/show-tracking-app-tv-time-shutting-down/)). This project has nothing left to sync to — **it is archived and unmaintained.**
>
> Looking for a replacement? Consider:
> - **[Trakt](https://trakt.tv)** — the tracker this tool already reads from. Full watch-history tracking on its own, no TV Time required.
> - **[Movie Paradise](https://movieparadise.app)** — a tracker/diary for movies & TV shows that supports importing your history straight from TV Time. ⚠️ Make sure the domain is exactly `movieparadise.app` — similarly-named domains are unrelated and not affiliated with this app.
> - **[Yamtrack](https://github.com/FuzzyGrim/Yamtrack)** — a self-hosted alternative: tracks movies, TV, anime, manga, games and books on your own server, no third-party service involved.
>
> The code below is left as-is for reference.

---

A Docker container that automatically syncs your [Trakt.tv](https://trakt.tv) watch history to [TVTime](https://tvtime.com) every 30 minutes (configurable).

Inspired by and designed to complement [zggis/plex-tvtime](https://github.com/Zggis/plex-tvtime) — use that for Plex → TVTime scrobbling, and this for Netflix/Prime/streaming → TVTime via Trakt.

---

## How it works

```
Netflix / Prime / any Trakt scrobbler
        ↓
    Trakt.tv  (official API, read-only)
        ↓
 trakt-tvtime-sync  (this container)
        ↓
    TVTime  (unofficial mobile API)
```

- Polls `GET /users/{username}/history/episodes` and `/movies` on Trakt since the last sync timestamp
- Maps TVDB show IDs (from Trakt) directly to TVTime show IDs — no extra lookup needed, since [TVTime owns TVDB](https://en.wikipedia.org/wiki/TheTVDB)
- Maps TMDB movie IDs to TVTime movie IDs
- Marks episodes/movies as watched on TVTime via `POST /watched_episodes/episode/{id}`
- Persists state in `/data/state.json` (volume-mounted) — survives container restarts with no duplicate marks

### TVTime API

Uses the TVTime mobile API (`https://api2.tozelabs.com/v2`), the same endpoint used by the official TVTime app. Authentication is a simple `POST /signin` with username/password returning a `tvst_access_token` — no Selenium, no browser automation required.

---

## Prerequisites

- Docker + Docker Compose
- A [Trakt API application](https://trakt.tv/oauth/applications/new) (free) — you only need the **Client ID**
- A TVTime account

### Creating a Trakt API app

1. Go to [trakt.tv/oauth/applications/new](https://trakt.tv/oauth/applications/new)
2. Fill in:
   - **Name:** `trakt-tvtime-sync` (or anything)
   - **Redirect uri:** `urn:ietf:wg:oauth:2.0:oob`
   - **Permissions:** leave both unchecked (read-only history access needs no extra permissions)
3. Click **Save App** → copy the **Client ID**

---

## Setup

```bash
git clone https://github.com/Faginux/trakt-tvtime-sync
cd trakt-tvtime-sync

cp .env.example .env
# Edit .env with your credentials

docker compose up -d --build
docker compose logs -f trakt-tvtime-sync
```

---

## Configuration

| Variable | Required | Default | Description |
|---|---|---|---|
| `TRAKT_CLIENT_ID` | ✅ | — | Your Trakt API app Client ID |
| `TRAKT_USERNAME` | ✅ | — | Your Trakt username |
| `TVTIME_USERNAME` | ✅ | — | TVTime username or email |
| `TVTIME_PASSWORD` | ✅ | — | TVTime password |
| `SYNC_INTERVAL` | ❌ | `1800` | Sync interval in seconds |
| `TRACK_MOVIES` | ❌ | `true` | Set to `false` to skip movies |
| `INITIAL_LOOKBACK_HOURS` | ❌ | `24` | On first run, how many hours back to look |
| `TZ` | ❌ | UTC | Container timezone |

---

## Using with plex-tvtime

If you already use [zggis/plex-tvtime](https://github.com/Zggis/plex-tvtime), you can run both containers side by side in the same `docker-compose.yml`:

```yaml
services:
  plex-tvtime:
    image: zggis/plex-tvtime:latest
    # ... your existing plex-tvtime config

  trakt-tvtime-sync:
    build: ./trakt-tvtime-sync   # or image: ghcr.io/...
    # ... see docker-compose.yml in this repo
```

Both write to TVTime independently — no conflicts.

---

## Expected log output

```
2026-05-22 07:55:18 [INFO] ==================================================
2026-05-22 07:55:18 [INFO]   trakt-tvtime-sync  starting up
2026-05-22 07:55:18 [INFO]   Trakt user : youruser
2026-05-22 07:55:18 [INFO]   TVTime user: myuser
2026-05-22 07:55:18 [INFO]   Interval   : 1800s (30min)
2026-05-22 07:55:18 [INFO] ==================================================
2026-05-22 07:55:19 [INFO] TVTime auth OK (user_id=12345678)
2026-05-22 07:55:19 [INFO] ── Sync start ─ since 2026-05-21T05:55:18.000Z ──
2026-05-22 07:55:19 [INFO] Trakt: 14 new episode(s)
2026-05-22 07:55:20 [INFO]   ✓ Devil May Cry  S02E05
2026-05-22 07:55:21 [INFO]   ✓ The Boys  S05E08
2026-05-22 07:55:36 [INFO] Episodes: ✓13  skip=1  fail=0
2026-05-22 07:55:37 [INFO] ── Sync done ─ next in 1800s ──
```

---

## Known limitations

- **TVTime API stability:** TVTime does not publish a public API. The mobile API used here has been stable since at least 2020, but could break if TVTime changes their backend. If it breaks, so will [plex-tvtime](https://github.com/Zggis/plex-tvtime) — check that repo's issues for updates.
- **Movie tracking:** The movie endpoint (`msapi.tvtime.com`) is reverse-engineered and less documented than the TV episode endpoint. If movies don't mark correctly, open an issue or set `TRACK_MOVIES=false`.
- **OVA / specials:** Some anime OVAs are tracked by Trakt with episode numbers that TVTime doesn't have in its catalog. These are logged as `skip` and are harmless.
- **Trakt Client ID only:** This container only reads your watch history — it does not write to Trakt, does not need OAuth, and does not require your Trakt password.

---

## License

MIT
