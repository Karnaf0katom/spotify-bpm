# spotify-bpm

Sort and split your Spotify playlists by **BPM**: slow to fast, fast to slow, into tempo buckets, or filtered to a tempo window.
Stdlib-only Python (numpy optional), works from a terminal; agents get a **read-only** skill / MCP server (see [Spotify policy](#spotify-developer-policy-agents-are-read-only)).

```sh
spotify-bpm sort "https://open.spotify.com/playlist/<id>?si=..."          # dry run: plan, slow -> fast
spotify-bpm sort "https://open.spotify.com/playlist/<id>" --apply         # creates a NEW sorted playlist
spotify-bpm scan "https://open.spotify.com/playlist/<id>" --explain       # every source tried, per track
```

> **Safe by design.** Every write command is a dry run until you add `--apply`, and `--apply` only ever
> **creates new playlists**. Your original playlist is never modified, reordered or deleted
> (the code refuses to add tracks to any playlist it didn't create itself). Writes are not blindly retried:
> after a timeout the tool reads back what Spotify actually has before trying again, so a flaky network
> can't produce a duplicate playlist or doubled tracks.

## Where BPM comes from

Spotify removed `audio-features` / `audio-analysis` (which had `tempo`) for new apps in **November 2024**,
so there is no BPM in the Spotify API. For each track, in order (first acceptable answer wins):

| # | Source | Default | Notes |
|---|---|---|---|
| 0 | **Locked override** (`spotify-bpm override <track> --bpm 87 --lock`) | always | your value beats every source |
| 1 | **[ReccoBeats](https://reccobeats.com)** `/v1/audio-features` | **on** | free, no key, personal and commercial use ([terms](https://reccobeats.com/docs/documentation/terms-of-service)). Looked up by Spotify track ID in batches of 40; the returned ISRC is checked against Spotify's. `--no-reccobeats` to skip |
| 2 | **[GetSongBPM](https://getsongbpm.com)** | with a key | free key (`--getsongbpm-key` / `GETSONGBPM_API_KEY`). Their terms require a visible backlink to getsongbpm.com where you show the data. Spaced to stay under 3000 req/h; `Retry-After` is honoured |
| 3 | **[AcousticBrainz](https://acousticbrainz.org)** via MusicBrainz ISRC lookup | `--acousticbrainz` | CC0 data, **historical**: collection stopped in 2022, so new releases aren't there. MusicBrainz is queried at ≤1 req/s with a real User-Agent |
| 4 | **Local detection on your own audio** | `--audio-map FILE` | see below. `--detector numpy` (default, fast) or `--detector beatthis` (neural, more accurate, needs `[beat]`) |
| 5 | **Unlocked override** | always | used only when every source failed |
| – | Deezer metadata | `--deezer` | **opt-in, read the warning below** |

Every row records which source answered, its confidence (`low` / `medium` / `high`), why other
sources failed (`no_match`, `no_bpm`, `ambiguous_match`, `rate_limited`, `network_error`, `no_audio`,
`decode_failed`, `metrical_ambiguity`, `no_rhythm`, `low_confidence`) and, for detection, the
alternative tempi it considered. `--min-confidence medium` skips weak answers and tries the next source.
`--explain` prints all of it; `--export-json FILE` / `--csv FILE` save it.

### Matching rules (text sources)

Remixes, edits and live versions often have a very different tempo, so text matching is strict:
exact ISRC wins; otherwise title (Unicode-normalised, accents/casing ignored, Hebrew/Japanese/etc. kept)
+ artist must match **and the version must match**: `Sped Up`, `Slowed`, `Radio Edit`, `Extended Mix`,
`X Remix` vs `Y Remix`, `Live`, `Acoustic`, `Instrumental` are all different recordings, while
`Remastered 2011`, `feat. …`, `Original Mix` are treated as the same. Durations must agree within 3 s
when both are known. If two candidates score nearly the same but disagree on tempo, the answer is
`ambiguous_match` instead of a guess.

### Deezer: why it's no longer used by default

The [Deezer API Terms of Use](https://developers.deezer.com/termsofuse) (last updated 27 October 2026)
reserve API access to developers "expressly selected and approved by DEEZER", and say:

* III.3 – access to sound recordings "(whether excerpts or full-length …) is only authorised through the Deezer Widget, to the exclusion of any other use or access";
* III.4 – no "local copy" of any Content and no extracting Content "to make a separate database";
* III.8 – no use of Content "in connection with any artificial intelligence systems" and no "text or data mining on any Content".

So v0.2 **removed preview download + detection** (v0.1's `--detect`) entirely, and Deezer metadata
lookups are **off by default**, never cached and never used by the MCP server. Only pass `--deezer` if you
are an approved Deezer developer and your use fits their terms.

## Local detection on your own audio

Point the tool at audio files **you own** (it never downloads audio):

```sh
# CSV with columns spotify_id (or track / uri / url) and path; or JSON {"<track id or url>": "path"}
spotify-bpm scan "My Mix" --audio-map my-audio.csv --detector beatthis --explain
```

* `numpy` detector: multi-band spectral-flux onset envelopes, autocorrelation with harmonic/off-beat
  support, a perceptual tempo prior (log-normal around 115 BPM) for choosing between octave levels,
  comb-filter refinement to ~0.05 BPM, three windows (start / middle / end) to flag tempo changes.
  It abstains (`no_rhythm`) on silence, noise and beatless audio instead of inventing a tempo, and
  never averages competing levels (80 vs 160 never becomes 120).
* `beatthis` detector: [Beat This!](https://github.com/CPJKU/beat_this) (CPJKU, MIT; `small0` checkpoint,
  CPU) gives the beat grid and therefore the metrical level; the same comb refinement fixes precision.
  `pip install "spotify-bpm[beat]"` (pulls PyTorch).
* Results are cached by detector version + settings + audio file hash, so changing either re-analyses.

### Benchmark (`bench/`)

`python -m bench.groove --out bench-data/groove` renders 208 30-second excerpts of real, expressive
drum performances from the [Groove MIDI Dataset](https://magenta.tensorflow.org/datasets/groove)
(CC BY 4.0; 4/4 "beat" takes, ≤25 per style, built-in synth, no samples), and `python -m bench.run
bench-data/groove/manifest.csv --backend numpy|beatthis` scores a detector at the annotated level,
**without** `--range` folding. Your own set: any CSV with `id,path,bpm,genre,tags,offset_s,duration_s`.

| detector | Accuracy1 (±4 %) | ±1 BPM | Accuracy2 (×⅓,½,1,2,3) | half / double / 3-related errors | coverage | pairwise order | latency median / p95 |
|---|---|---|---|---|---|---|---|
| numpy-acf-2 | 68.8 % | 68.8 % | 84.6 % | 7.2 / 8.2 / 3.8 % | 97.6 % | 61.8 % | 0.09 / 0.11 s |
| beatthis-small0-2 | **75.5 %** | **73.6 %** | **92.8 %** | 2.9 / 13.0 / 2.4 % | 100 % | **75.4 %** | 0.53 / 3.3 s |

Beat This!'s `high` confidence label is meaningful (90 % Accuracy1 on the 94 excerpts it labelled
high); the numpy detector's labels are not well calibrated yet (its `high` was right 54 % of the time,
n = 13), so treat numpy results as estimates. Drum-only renders are a hard case for the metrical level
(no bass/harmony); this is not a full-mix benchmark. Per-style tables come out of `bench.run --report`.

### Manual overrides

```sh
spotify-bpm override https://open.spotify.com/track/<id> --bpm 87.5 --lock --note "tapped"
spotify-bpm override --list
spotify-bpm override <track> --clear
```
Stored in `~/.config/spotify-bpm/overrides.json`.

## Install

Python 3.10+.

```sh
pip install git+https://github.com/Karnaf0katom/spotify-bpm                                  # core, no dependencies
pip install "spotify-bpm[detect] @ git+https://github.com/Karnaf0katom/spotify-bpm"          # + numpy detector (needs ffmpeg)
pip install "spotify-bpm[beat] @ git+https://github.com/Karnaf0katom/spotify-bpm"            # + Beat This! (PyTorch)
# or from a clone:  pip install -e ".[dev]"
```

## Setup (2 minutes, one time)

Spotify requires each user to bring their own developer app.

1. Go to <https://developer.spotify.com/dashboard> → **Create app**.
   - **Redirect URI:** exactly `http://127.0.0.1:8888/callback`
   - APIs used: **Web API**.
2. In the app's **User Management**, add the name + email of the Spotify account you'll use (Personal-tier apps, formerly "Development Mode", only work for listed users).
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
   Override the directory with `SPOTIFY_BPM_CONFIG_DIR`, the cache with `SPOTIFY_BPM_CACHE_DIR`.

## Usage

A playlist can be a **URL** (with or without `?si=...`), a `spotify:playlist:` **URI**, a bare **ID**, or its **name**.

### The main thing: slow → fast

```sh
spotify-bpm sort "My Mix"                       # dry run: shows the playlist re-ordered slow -> fast
spotify-bpm sort "My Mix" --apply               # creates "My Mix (slow to fast)" as a NEW private playlist
spotify-bpm sort "My Mix" --desc                # fast -> slow
spotify-bpm sort "My Mix" --range 90-180 --csv sorted.csv   # fold half/double-time, save the order as CSV
```
Tracks with no BPM go to the end (or leave them out with `--drop-unknown`). Equal BPMs keep their original order.
`--range LO-HI` doubles/halves values into the range and the output says by how much (`fold_factor`).

### Everything else

```sh
spotify-bpm playlists                                     # list yours (id, name, size)
spotify-bpm scan "My Mix" --csv bpm.csv --explain         # table + every source's evidence; also --export-json FILE / --json
spotify-bpm group "My Mix" --buckets 90-110,110-130,130+  # ONE new playlist, tracks grouped by bucket
spotify-bpm split "My Mix" --step 10 --apply              # one NEW playlist per 10-BPM bucket
spotify-bpm split "My Mix" --buckets 80-100,100-120,120-140 --min-tracks 5
spotify-bpm filter "My Mix" --min 150 --max 175 --apply   # a "running pace" playlist
spotify-bpm cache stats                                   # cache size per source
```

* Buckets are half-open `[lo, hi)`: `110` lands in `110-130`. `130+` is open-ended, `-90` means under 90.
* New playlists are private unless you pass `--public`; rename with `--name`. If a playlist with that name already exists the command stops (`--allow-duplicates` to override).
* `--workers N`, `--no-cache`, `--show N` (print only the first N rows) are available everywhere.

### Cache

`~/.cache/spotify-bpm/bpm-cache-v2.json` stores every source's answer separately with its provider
version, settings and timestamp. Successful lookups are kept 180 days, misses 14 days, and transient
failures (rate limits, network errors) are never cached; a later miss never overwrites a good value.
The v0.1 cache file (`bpm-cache.json`) is ignored, because its values could come from Deezer previews.

## Spotify Developer Policy: agents are read-only

The [Spotify Developer Policy](https://developer.spotify.com/policy) effective **7 January 2027** lists,
under "Some prohibited applications":

> III.3 "Do not create an agent or assistant (including any AI agent or AI assistant) or any SDA that
> enables a user to control Spotify with their voice, eyes, haptics, or any other gesture or biological output"

It also says (III.13) "Do not analyze the Spotify Content or the Spotify Service for any purpose, including
without limitation, creating new or derived listenership metrics, benchmarking, …" and (III.14) not to
"ingest Spotify Content into a machine learning or AI model". Therefore:

* the **MCP server and the agent skill are read-only**: they can list, scan and *plan* (dry run) but cannot
  create playlists; a human runs `spotify-bpm … --apply` in a terminal;
* from **2027-01-07 the MCP server refuses to start** (`spotify-bpm mcp` exits with the policy text);
* BPM values come from third-party sources or your own audio, never from analysing Spotify content.

Whether a human-run CLI that reorders your own playlists is compatible with the policy is for you to judge
against the current text; this README is not legal advice.

### Agents / MCP

* **Skill:** [`skills/spotify-bpm/SKILL.md`](skills/spotify-bpm/SKILL.md) - read-only instructions for agents.
* **MCP server** (stdio, until 2027-01-07): tools `playlists`, `scan`, `sort`, `group`, `split`, `filter`; all plans are dry runs.
  ```json
  { "mcpServers": { "spotify-bpm": { "command": "spotify-bpm", "args": ["mcp"], "env": { "SPOTIFY_CLIENT_ID": "<id>" } } } }
  ```

## Limits & notes

* Reading a playlist you don't own: Spotify's [December 2026 changelog](https://developer.spotify.com/personal/documentation/web-api/references/changes/december-2026)
  corrected the earlier owner/collaborator-only restriction on *Get Playlist Items*: accessible user-owned
  playlists can be read "subject to playlist visibility and authorization". A 403 now usually means the
  playlist is private to someone else or your app/user isn't authorised.
* Local files and podcast episodes in a playlist are skipped.
* Text sources can still be wrong for obscure versions; check `--explain` and lock a value with `override`.

## Development

```sh
pip install -e ".[dev]" && pytest -q      # network is mocked; detection tests use synthetic audio
```

## License & credits

MIT. The PKCE login, token refresh and playlist client are adapted from [music-buddy](NOTICE) (MIT).
Tempo data: [ReccoBeats](https://reccobeats.com), [GetSongBPM](https://getsongbpm.com) (backlink required),
[AcousticBrainz](https://acousticbrainz.org) / [MusicBrainz](https://musicbrainz.org) (CC0).
Optional detector: [Beat This!](https://github.com/CPJKU/beat_this) (Foscarin, Schlüter, Widmer, ISMIR 2024; MIT).
Benchmark data: Groove MIDI Dataset (Gillick et al., ICML 2019; CC BY 4.0) - downloaded at run time, not redistributed.
