# spotify-bpm

Sort and split your Spotify playlists by **BPM** — slow to fast, fast to slow, into tempo buckets, or filtered to a tempo window.
Stdlib-only Python (numpy optional), works from a terminal, from an AI agent (skill included) or as an MCP server.

```sh
spotify-bpm sort "https://open.spotify.com/playlist/<id>?si=..."          # dry run: plan, slow -> fast
spotify-bpm sort "https://open.spotify.com/playlist/<id>" --apply         # creates a NEW sorted playlist
```

> **Safe by design.** Every write command is a dry run until you add `--apply`, and `--apply` only ever
> **creates new playlists**. Your original playlist is never modified, reordered or deleted
> (the code refuses to add tracks to any playlist it didn't create itself).

## Why not Spotify's own tempo data?

Spotify removed the `audio-features` / `audio-analysis` endpoints (which had `tempo`) for new apps in
**November 2024**, so there is no BPM in the Spotify API any more. `spotify-bpm` gets tempo elsewhere, in this order:

1. **Local cache** (`~/.cache/spotify-bpm/bpm-cache.json`) - every BPM is remembered with its source.
2. **Deezer public API** - no key. Looked up by ISRC (`/track/isrc:<ISRC>`), then by artist + title. Values of `0` are ignored.
3. **GetSongBPM** - optional, if you give a free API key (`--getsongbpm-key` / `GETSONGBPM_API_KEY`; the service asks for a backlink to getsongbpm.com).
4. **Local detection** - optional (`--detect`): downloads Deezer's 30-second preview and estimates tempo with ffmpeg + numpy (onset envelope → autocorrelation).

Every row shows where its BPM came from (`deezer`, `getsongbpm`, `detect`; `*` = served from cache).
Deezer simply has no tempo for many tracks (especially niche / new electronic releases), so for those
use `--detect`. Detected values are estimates: expect about ±3 BPM and the occasional half/double-time error —
fold those with `--range 90-180` (any tempo outside the range is doubled/halved into it).

## Install

Python 3.10+.

```sh
pip install git+https://github.com/Karnaf0katom/spotify-bpm        # core, no dependencies
pip install "spotify-bpm[detect] @ git+https://github.com/Karnaf0katom/spotify-bpm"   # + numpy for --detect (also needs ffmpeg)
# or from a clone:  pip install -e ".[dev]"
```

## Setup (2 minutes, one time)

Spotify requires each user to bring their own developer app.

1. Go to <https://developer.spotify.com/dashboard> → **Create app**.
   - **Redirect URI:** exactly `http://127.0.0.1:8888/callback`
   - APIs used: **Web API**.
2. In the app's **User Management**, add the name + email of the Spotify account you'll use (development-mode apps only work for listed users).
3. Copy the **Client ID** (no client secret is needed - login uses PKCE).
4. Log in:
   ```sh
   export SPOTIFY_CLIENT_ID=<your client id>      # or: spotify-bpm login --client-id <id>
   spotify-bpm login                              # opens a URL; approve; the redirect is caught on 127.0.0.1:8888
   ```
   **Headless / over SSH?**
   ```sh
   spotify-bpm login --manual                     # prints the URL
   # open it on your laptop and approve. The browser shows "can't connect" - that's expected.
   # copy the full address from the address bar:
   spotify-bpm finish "http://127.0.0.1:8888/callback?code=...&state=..."
   ```
   The token (and any rotated refresh token) is stored in `~/.config/spotify-bpm/token.json` (mode 600).
   Override the directory with `SPOTIFY_BPM_CONFIG_DIR`.

## Usage

A playlist can be a **URL** (with or without `?si=...`), a `spotify:playlist:` **URI**, a bare **ID**, or its **name**.

### The main thing: slow → fast

```sh
spotify-bpm sort "My Mix"                       # dry run: shows the playlist re-ordered slow -> fast
spotify-bpm sort "My Mix" --apply               # creates "My Mix (slow to fast)" as a NEW private playlist
spotify-bpm sort "My Mix" --desc                # fast -> slow
spotify-bpm sort "My Mix" --detect --range 90-180 --csv sorted.csv   # fill gaps by detection, save the order as CSV
```
Tracks with no BPM go to the end (or leave them out with `--drop-unknown`). Equal BPMs keep their original order.

### Everything else

```sh
spotify-bpm playlists                                     # list yours (id, name, size)
spotify-bpm scan "My Mix" --csv bpm.csv                   # table of tracks + BPM + source; also --export-json FILE / --json
spotify-bpm group "My Mix" --buckets 90-110,110-130,130+  # ONE new playlist, tracks grouped by bucket
spotify-bpm split "My Mix" --step 10 --apply              # one NEW playlist per 10-BPM bucket
spotify-bpm split "My Mix" --buckets 80-100,100-120,120-140 --min-tracks 5
spotify-bpm filter "My Mix" --min 150 --max 175 --apply   # a "running pace" playlist
```

* Buckets are half-open `[lo, hi)`: `110` lands in `110-130`. `130+` is open-ended, `-90` means under 90.
* New playlists are private unless you pass `--public`; rename with `--name`. If a playlist with that name already exists the command stops (`--allow-duplicates` to override).
* `--workers N`, `--no-cache`, `--show N` (print only the first N rows) are available everywhere.

### Agents / MCP

* **Skill:** [`skills/spotify-bpm/SKILL.md`](skills/spotify-bpm/SKILL.md) - copy it into `~/.claude/skills/` (or your agent's skills dir).
* **MCP server** (stdio): tools `playlists`, `scan`, `sort`, `group`, `split`, `filter`. Writes are dry runs unless `confirm=true`.
  ```json
  { "mcpServers": { "spotify-bpm": { "command": "spotify-bpm", "args": ["mcp"], "env": { "SPOTIFY_CLIENT_ID": "<id>" } } } }
  ```

## Limits & notes

* Spotify (since Feb 2026) restricts development-mode apps; reading another user's playlist items can return 403. If a playlist isn't yours, add it to your own library/copy it first.
* BPM coverage depends on Deezer; detection fills gaps but is an estimate. Remixes/"Original Mix" versions are matched by title + artist + duration (±6 s), so a few mismatches are possible.
* Local files and podcast episodes in a playlist are skipped.
* Deezer's API is unofficial for this use and rate-limited (~50 req / 5 s); the client spaces requests out and retries.

## Development

```sh
pip install -e ".[dev]" && pytest -q      # network is mocked; detection tests use synthetic beats
```

## License

MIT. The PKCE login, token refresh and playlist client are adapted from [music-buddy](NOTICE) (MIT).
