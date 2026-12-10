"""spotify-bpm command line."""
from __future__ import annotations

import argparse
import csv
import json
import sys
from typing import Optional

from . import __version__, auth, core, paths
from .core import Options
from .errors import BpmError
from .spotify import SpotifyClient

CSV_FIELDS = ["order", "pos", "title", "artist", "album", "bpm", "bpm_raw", "fold_factor", "source", "confidence",
              "cached", "reason", "alternatives", "match", "selection_reason", "analysis_scope", "variability",
              "isrc", "uri"]


def eprint(*a, **kw):
    print(*a, file=sys.stderr, **kw)


def _clip(s: str, n: int) -> str:
    s = s or ""
    return s if len(s) <= n else s[: n - 1] + "…"


def fmt_bpm(r: dict) -> str:
    return "  ?  " if not r["bpm"] else f"{r['bpm']:5.1f}"


def print_rows(rows: list, start: int = 1) -> None:
    print(f"{'#':>4}  {'BPM':>6}  {'source':<12} {'conf':<6}  {'title':<36}  {'artist':<26}  note")
    for i, r in enumerate(rows, start):
        src = (r["source"] or "-") + ("*" if r["cached"] and r["source"] else "")
        note = r.get("reason") or ""
        if r.get("fold_factor") and r["fold_factor"] != 1:
            note = (f"folded x{r['fold_factor']:g} from {r['bpm_raw']:g}" + ("; " + note if note else ""))
        print(f"{i:>4}  {fmt_bpm(r):>6}  {src:<12} {(r.get('confidence') or '-'):<6}  {_clip(r['title'], 36):<36}  "
              f"{_clip(r['artist'], 26):<26}  {_clip(note, 60)}")


def print_explain(rows: list) -> None:
    for i, r in enumerate(rows, 1):
        head = f"{r['bpm']:g} BPM" if r["bpm"] else "unknown BPM"
        print(f"\n[{i}] {r['artist']} - {r['title']}  ->  {head}"
              + (f"  ({r['source']}, {r['confidence']} confidence)" if r["source"] else ""))
        if r.get("fold_factor") and r["fold_factor"] != 1:
            print(f"     folded x{r['fold_factor']:g} from raw {r['bpm_raw']:g} by --range")
        if r.get("match"):
            print(f"     matched: {r['match']}")
        if r.get("selection_reason"):
            print(f"     why: {r['selection_reason']}")
        if r.get("alternatives"):
            print(f"     alternatives: {r['alternatives']}")
        for e in r.get("evidence") or []:
            if e.get("bpm"):
                extra = f" ({e.get('confidence')}, {e.get('analysis_scope')})"
                print(f"     - {e['source']}: {e['bpm']:g}{extra}" + (f" - {e['detail']}" if e.get("detail") else ""))
            else:
                print(f"     - {e['source']}: {e.get('reason') or 'no result'}" + (f" ({_clip(e['detail'], 70)})" if e.get("detail") else ""))


def write_csv(path: str, rows: list) -> None:
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=CSV_FIELDS, extrasaction="ignore")
        w.writeheader()
        for i, r in enumerate(rows, 1):
            w.writerow({**r, "order": i})


def print_coverage(res: dict) -> None:
    c = res["coverage"]
    srcs = ", ".join(f"{k}: {v}" for k, v in sorted(c["by_source"].items()))
    rng = f" (folded into {res['range']})" if res.get("range") else ""
    print(f"\n{c['with_bpm']}/{c['total']} tracks have a BPM{rng}  [{srcs}]  (* = from cache)")
    if c.get("by_confidence"):
        print("confidence: " + ", ".join(f"{k}: {v}" for k, v in sorted(c["by_confidence"].items())))
    if c.get("unknown_reasons"):
        print("no BPM because: " + ", ".join(f"{k}: {v}" for k, v in sorted(c["unknown_reasons"].items())))
    if res["skipped"]:
        print(f"{len(res['skipped'])} item(s) skipped (local files / episodes / unavailable).")


def _options(a: argparse.Namespace) -> Options:
    return Options(
        detect=getattr(a, "detect", False), range=getattr(a, "range", None),
        getsongbpm_key=getattr(a, "getsongbpm_key", None), use_cache=not getattr(a, "no_cache", False),
        workers=getattr(a, "workers", 2), reccobeats=not getattr(a, "no_reccobeats", False),
        acousticbrainz=getattr(a, "acousticbrainz", False), deezer=getattr(a, "deezer", False),
        audio_map=getattr(a, "audio_map", None), detector=getattr(a, "detector", "numpy"),
        min_confidence=getattr(a, "min_confidence", "low"), desc=getattr(a, "desc", False),
        drop_unknown=getattr(a, "drop_unknown", False), buckets=getattr(a, "buckets", None),
        step=getattr(a, "step", None), include_unknown=getattr(a, "include_unknown", False),
        min_bpm=getattr(a, "min", None), max_bpm=getattr(a, "max", None), name=getattr(a, "name", None),
        public=getattr(a, "public", False), allow_duplicates=getattr(a, "allow_duplicates", False),
        min_tracks=getattr(a, "min_tracks", 1))


# ---- commands ---------------------------------------------------------------------------------
def cmd_login(a) -> int:
    if a.client_id:
        auth.save_client_id(a.client_id)
    url = auth.start_login()
    if a.manual:
        print("Open this URL in a browser and approve access:\n\n  " + url + "\n")
        print("The browser will then show 'can't connect' on 127.0.0.1:8888 - that is expected.\n"
              "Copy the full address from the address bar and run:\n\n  spotify-bpm finish \"<that URL>\"")
        return 0
    print("Open this URL in a browser and approve access:\n\n  " + url + "\n")
    print(f"Waiting for the redirect on {auth.REDIRECT_URI} ... (headless? Ctrl-C and use `login --manual`)")
    cb = auth.listen_for_redirect()
    auth.finish_login(cb)
    print("Logged in. Token saved to", paths.token_file())
    return 0


def cmd_finish(a) -> int:
    auth.finish_login(a.url)
    print("Logged in. Token saved to", paths.token_file())
    return 0


def cmd_whoami(a) -> int:
    me = SpotifyClient().me()
    print(f"{me.get('display_name') or me.get('id')} ({me.get('id')})")
    return 0


def cmd_playlists(a) -> int:
    pls = SpotifyClient().playlists()
    if a.json:
        print(json.dumps(pls, indent=1))
        return 0
    for p in pls:
        print(f"{p['id']}  {_clip(p['name'] or '', 48):<48}  {p.get('tracks', '')!s:>5}  {p['owner']}")
    return 0


def cmd_op(a) -> int:
    o = _options(a)
    apply = getattr(a, "apply", False)

    def progress(done, total):
        if done == total or done % 10 == 0:
            eprint(f"  looking up BPM {done}/{total}", end="\r" if done != total else "\n")

    res = core.execute(a.cmd, a.playlist, o, apply=apply, progress=progress)
    if a.json:
        print(json.dumps({k: v for k, v in res.items() if k != "rows" or a.cmd == "scan"}, indent=1, default=str))
    else:
        print(f"Playlist: {res['playlist']['name']}  ({res['playlist'].get('url')})")
        if a.cmd == "scan":
            (print_explain if getattr(a, "explain", False) else print_rows)(res["rows"])
        for p in res["plans"]:
            print(f"\n== {p['name']}  ({p['tracks']} tracks)")
            print_rows(p["rows"][: a.show if a.show else None])
            if a.show and p["tracks"] > a.show:
                print(f"     ... {p['tracks'] - a.show} more")
        print_coverage(res)
    if a.csv:
        rows = res["rows"] if a.cmd == "scan" or not res["plans"] else [r for p in res["plans"] for r in p["rows"]]
        write_csv(a.csv, rows)
        eprint(f"wrote {a.csv} ({len(rows)} rows)")
    if getattr(a, "export_json", None) and a.cmd == "scan":
        with open(a.export_json, "w", encoding="utf-8") as f:
            json.dump(res["rows"], f, indent=1, default=str)
        eprint(f"wrote {a.export_json}")
    if a.cmd != "scan" and not a.json:
        if res["applied"]:
            for c in res["created"]:
                print(f"created: {c['name']} ({c['tracks']} tracks) {c['url']}")
        else:
            print("\nDry run - nothing was created. Re-run with --apply to create the NEW playlist(s) above "
                  "(your source playlist is never modified).")
    return 0


def cmd_config(a) -> int:
    cfg = paths.load_config()
    allowed = ("client_id", "getsongbpm_key")
    if a.action == "show":
        print(json.dumps({k: ("***" if "key" in k and v else v) for k, v in cfg.items()}, indent=1))
    elif a.action == "set":
        if a.key not in allowed:
            raise BpmError("bad_key", f"Settable keys: {', '.join(allowed)}")
        cfg[a.key] = auth.normalize_client_id(a.value) if a.key == "client_id" else a.value
        paths.save_config(cfg)
    else:
        cfg.pop(a.key, None)
        paths.save_config(cfg)
    return 0


def cmd_cache(a) -> int:
    from .cache import BpmCache
    c = BpmCache()
    if a.action == "clear":
        c.clear()
        print("cache cleared")
    else:
        print(json.dumps(c.stats(), indent=1))
    return 0


def cmd_override(a) -> int:
    from . import overrides
    if a.list:
        print(json.dumps(overrides.load(), indent=1, ensure_ascii=False))
        return 0
    if not a.track:
        raise BpmError("need_track", "Give a Spotify track URL/URI/ID.")
    if a.clear:
        print("removed" if overrides.clear_override(a.track) else "no override for that track")
        return 0
    if a.bpm is None:
        raise BpmError("need_bpm", "Give --bpm X (or --clear).")
    o = overrides.set_override(a.track, a.bpm, a.lock, note=a.note or "")
    print(f"override saved: {o['track_id']} = {o['bpm']:g} BPM" + (" (locked)" if o["locked"] else " (unlocked fallback)"))
    return 0


def cmd_mcp(a) -> int:
    from .mcp import serve
    return serve()


# ---- parser -------------------------------------------------------------------------------------
def _common(p, write: bool = False, order: bool = True):
    p.add_argument("playlist", help="playlist URL, spotify: URI, ID, or name")
    p.add_argument("--audio-map", metavar="FILE",
                   help="CSV/JSON mapping Spotify track IDs to YOUR audio files; enables local detection")
    p.add_argument("--detector", choices=["numpy", "beatthis"], default="numpy",
                   help="local detection backend (beatthis needs the [beat] extra)")
    p.add_argument("--min-confidence", choices=["low", "medium", "high"], default="low",
                   help="treat BPMs below this confidence as unknown (default low = accept all)")
    p.add_argument("--no-reccobeats", action="store_true", help="skip the ReccoBeats lookup")
    p.add_argument("--acousticbrainz", action="store_true",
                   help="also try MusicBrainz -> AcousticBrainz (CC0, historical; 1 request/s)")
    p.add_argument("--deezer", action="store_true",
                   help="also read Deezer's bpm metadata field (opt-in; read the README note on Deezer's terms)")
    p.add_argument("--detect", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--range", metavar="LO-HI", help="fold half/double tempo into this range, e.g. 80-160")
    p.add_argument("--getsongbpm-key", help="GetSongBPM API key (or env GETSONGBPM_API_KEY)")
    p.add_argument("--no-cache", action="store_true", help="ignore and don't write the local BPM cache")
    p.add_argument("--workers", type=int, default=2, help="parallel local analyses (default 2)")
    p.add_argument("--csv", metavar="FILE", help="write the result as CSV")
    p.add_argument("--json", action="store_true", help="print JSON instead of a table")
    p.add_argument("--show", type=int, default=0, metavar="N", help="only print the first N rows of each plan")
    if write:
        p.add_argument("--apply", action="store_true",
                       help="actually create the NEW playlist(s) (default is a dry run)")
        p.add_argument("--name", help="name for the new playlist (split: base name)")
        p.add_argument("--public", action="store_true", help="make new playlists public (default private)")
        p.add_argument("--allow-duplicates", action="store_true", help="allow a name that already exists")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="spotify-bpm", description="Organize Spotify playlists by BPM. "
                                 "Main use: `spotify-bpm sort <playlist>` = slow to fast.")
    ap.add_argument("--version", action="version", version=f"spotify-bpm {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("login", help="log in to Spotify (PKCE)")
    p.add_argument("--client-id", help="your Spotify app's client ID (saved to config)")
    p.add_argument("--manual", action="store_true", help="print the URL only; finish with `spotify-bpm finish <url>`")
    p.set_defaults(fn=cmd_login)
    p = sub.add_parser("finish", help="finish a --manual login with the pasted callback URL")
    p.add_argument("url")
    p.set_defaults(fn=cmd_finish)
    sub.add_parser("whoami", help="show the logged-in account").set_defaults(fn=cmd_whoami)
    p = sub.add_parser("playlists", help="list your playlists")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_playlists)

    p = sub.add_parser("scan", help="show tracks with BPM + source; export CSV/JSON")
    _common(p)
    p.add_argument("--export-json", metavar="FILE", help="also write rows (with all evidence) as JSON")
    p.add_argument("--explain", action="store_true",
                   help="per track: source, matched recording, why, alternatives, confidence, failures")
    p.set_defaults(fn=cmd_op)

    p = sub.add_parser("sort", help="new playlist sorted by BPM - slow to fast by default")
    _common(p, write=True)
    p.add_argument("--desc", action="store_true", help="fast to slow instead")
    p.add_argument("--drop-unknown", action="store_true", help="leave out tracks with no BPM (default: put them last)")
    p.set_defaults(fn=cmd_op)

    for name, hlp in (("group", "one new playlist, tracks grouped by BPM bucket"),
                      ("split", "one new playlist per BPM bucket")):
        p = sub.add_parser(name, help=hlp)
        _common(p, write=True)
        g = p.add_mutually_exclusive_group()
        g.add_argument("--buckets", help="e.g. 90-110,110-130,130+  (half-open [lo,hi))")
        g.add_argument("--step", type=float, help="equal-width buckets, e.g. 10")
        p.add_argument("--drop-unknown", action="store_true")
        if name == "split":
            p.add_argument("--include-unknown", action="store_true", help="also create a playlist for tracks without BPM")
            p.add_argument("--min-tracks", type=int, default=1, help="skip buckets with fewer tracks")
        p.set_defaults(fn=cmd_op)

    p = sub.add_parser("filter", help="new playlist with only tracks in a BPM window")
    _common(p, write=True)
    p.add_argument("--min", type=float)
    p.add_argument("--max", type=float)
    p.add_argument("--desc", action="store_true")
    p.set_defaults(fn=cmd_op)

    p = sub.add_parser("config", help="show/set config (client_id, getsongbpm_key)")
    p.add_argument("action", choices=["show", "set", "unset"])
    p.add_argument("key", nargs="?")
    p.add_argument("value", nargs="?")
    p.set_defaults(fn=cmd_config)
    p = sub.add_parser("override", help="pin a BPM for one track: override <track> --bpm X [--lock]")
    p.add_argument("track", nargs="?", help="Spotify track URL / URI / ID")
    p.add_argument("--bpm", type=float)
    p.add_argument("--lock", action="store_true", help="always win over every source (else: fallback only)")
    p.add_argument("--note", help="free text, e.g. 'tapped by hand'")
    p.add_argument("--clear", action="store_true", help="remove the override")
    p.add_argument("--list", action="store_true", help="list all overrides")
    p.set_defaults(fn=cmd_override)
    p = sub.add_parser("cache", help="BPM cache: stats | clear")
    p.add_argument("action", choices=["stats", "clear"])
    p.set_defaults(fn=cmd_cache)
    sub.add_parser("mcp", help="read-only MCP server on stdio (disabled from 2027-01-07, see README)").set_defaults(fn=cmd_mcp)
    return ap


def main(argv: Optional[list] = None) -> int:
    a = build_parser().parse_args(argv)
    try:
        return a.fn(a)
    except BpmError as e:
        eprint(f"error: {e.message}")
        return 2
    except KeyboardInterrupt:
        eprint("interrupted")
        return 130


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
