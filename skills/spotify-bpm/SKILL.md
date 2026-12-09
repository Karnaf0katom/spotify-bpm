---
name: spotify-bpm
description: >-
  Organize Spotify playlists by BPM/tempo: show each track's BPM, sort a playlist slow to fast
  (or fast to slow), group or split it into BPM buckets, or filter to a tempo window - by calling
  the `spotify-bpm` CLI. Use for running / workout / DJ / mood playlists. Always creates NEW playlists.
---

# spotify-bpm

`spotify-bpm` reads a Spotify playlist, looks up each track's BPM (local cache -> Deezer -> optional
GetSongBPM -> optional local detection from Deezer's 30 s preview) and plans new playlists.
**Spotify no longer provides audio-features/tempo to new apps, so BPM never comes from Spotify.**

## Safety rules
- Every write command is a **dry run** unless `--apply` is passed. Show the user the plan first
  and only add `--apply` after they say yes.
- `--apply` only ever **creates new playlists**. The source playlist is never modified or deleted.
- Never print or commit `~/.config/spotify-bpm/token.json`.

## Commands (all accept a playlist URL, `spotify:` URI, ID, or name; add `--json` for machine output)
```sh
spotify-bpm playlists                                  # list the user's playlists
spotify-bpm scan  <playlist> [--csv out.csv]           # table: track, BPM, source
spotify-bpm sort  <playlist>                           # slow -> fast (DEFAULT). dry run
spotify-bpm sort  <playlist> --desc                    # fast -> slow
spotify-bpm sort  <playlist> --apply [--name "Warm-up"]# create the new sorted playlist
spotify-bpm group <playlist> --buckets 90-110,110-130,130+   # one playlist, grouped
spotify-bpm split <playlist> --step 10 --apply         # one new playlist per 10-BPM bucket
spotify-bpm filter <playlist> --min 150 --max 175      # only that tempo window
```
Useful flags: `--range 80-160` folds half/double-time values (60 -> 120, 200 -> 100);
`--detect` estimates tempo from the Deezer preview for tracks nobody has a BPM for (needs ffmpeg + numpy);
`--getsongbpm-key KEY` (or env `GETSONGBPM_API_KEY`) enables GetSongBPM; `--csv FILE`, `--show N`.
Tracks with no BPM go last in `sort`; use `--drop-unknown` to leave them out.

## First-time setup (needs the user)
Each user needs their own free Spotify app (client ID, redirect URI `http://127.0.0.1:8888/callback`).
`export SPOTIFY_CLIENT_ID=...; spotify-bpm login` (opens a URL for the user to approve). On a headless
machine use `spotify-bpm login --manual`, have the user open the URL and paste back the final address
(the browser shows "can't connect" - expected), then `spotify-bpm finish "<url>"`.

## MCP
`spotify-bpm mcp` serves tools `playlists, scan, sort, group, split, filter` over stdio. Write tools are dry
runs unless `confirm=true`; ask the user first.
```json
{ "mcpServers": { "spotify-bpm": { "command": "spotify-bpm", "args": ["mcp"], "env": { "SPOTIFY_CLIENT_ID": "..." } } } }
```

## Reading results
`source` is `deezer`, `getsongbpm`, `detect` (estimate - treat +-3 BPM and octave errors as normal) or empty.
`*` after a source in the table means it came from the local cache. Report coverage honestly
("84/100 tracks had a BPM").
