---
name: spotify-bpm
description: >-
  Read-only BPM/tempo view of Spotify playlists: show each track's BPM with its source and confidence,
  and plan (dry run) a slow-to-fast order, BPM buckets or a tempo window, by calling the `spotify-bpm`
  CLI. Agents must never create or change playlists - the user runs `--apply` themselves.
---

# spotify-bpm (agent use: read-only)

`spotify-bpm` reads a Spotify playlist and looks up each track's BPM (locked override -> ReccoBeats ->
GetSongBPM if a key is set -> AcousticBrainz with `--acousticbrainz` -> local detection on the user's
own files with `--audio-map` -> unlocked override). BPM never comes from Spotify.

## Hard rules (Spotify Developer Policy, effective 2027-01-07, section III.3)
The policy prohibits "an agent or assistant (including any AI agent or AI assistant) ... that enables a
user to control Spotify". So, as an agent:
- **Never pass `--apply`** and never create, modify or delete playlists or anything else in the user's
  Spotify account. Only `playlists`, `scan` and dry-run `sort` / `group` / `split` / `filter`.
- When the user wants the playlist created, give them the exact command to run themselves, e.g.
  `spotify-bpm sort "<playlist url>" --range 90-180 --apply`.
- **On or after 2027-01-07 do not run this tool on the user's behalf at all**; just explain the commands.
- Don't feed track data into training or analytics beyond answering the user's question (III.13/III.14).
- Never pass `--deezer` (Deezer's terms reserve their API to approved developers) and never download
  audio. `--audio-map` is only for files the user already owns.
- Never print or commit `~/.config/spotify-bpm/token.json`.

## Commands (playlist = URL, `spotify:` URI, ID, or name; `--json` for machine output)
```sh
spotify-bpm playlists                                   # list the user's playlists
spotify-bpm scan  <playlist> [--explain] [--csv out.csv] # track, BPM, source, confidence, why
spotify-bpm sort  <playlist> [--desc] [--range 90-180]  # plan slow -> fast (DEFAULT)
spotify-bpm group <playlist> --buckets 90-110,110-130,130+
spotify-bpm split <playlist> --step 10
spotify-bpm filter <playlist> --min 150 --max 175
```
Flags: `--range LO-HI` folds half/double-time values; `--min-confidence medium` skips weak answers;
`--acousticbrainz`; `--audio-map FILE --detector numpy|beatthis`; `--getsongbpm-key` or env `GETSONGBPM_API_KEY`.
Tracks with no BPM go last in `sort` (`--drop-unknown` leaves them out).

## Reading results
`source` is `override`, `reccobeats`, `getsongbpm`, `acousticbrainz`, `detect`, `beatthis` or empty;
`*` = served from cache. `confidence` is low/medium/high; `reason` says why each source failed
(`no_match`, `ambiguous_match`, `no_bpm`, `rate_limited`, `metrical_ambiguity`, ...). Detected values
can be off by an octave (half/double) - `alternatives` lists the other levels. Report coverage honestly
("88/141 tracks had a BPM; 53 unknown, mostly no_match").

## MCP
`spotify-bpm mcp` (stdio) exposes `playlists, scan, sort, group, split, filter`; everything is a dry run
and there is no confirm/apply path. It refuses to start from 2027-01-07.
