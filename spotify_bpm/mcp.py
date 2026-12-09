"""Minimal stdio MCP server (JSON-RPC, newline-delimited). Writes require confirm=true."""
from __future__ import annotations

import json
import sys
from typing import Optional

from . import __version__, core
from .core import Options
from .errors import BpmError
from .spotify import SpotifyClient

PROTOCOL = "2024-11-05"
_COMMON = {
    "playlist": {"type": "string", "description": "Playlist URL, spotify: URI, ID or name"},
    "detect": {"type": "boolean", "description": "Also estimate tempo from Deezer previews when no BPM is found (slow)"},
    "range": {"type": "string", "description": "Fold half/double tempo into LO-HI, e.g. 80-160"},
    "max_rows": {"type": "integer", "description": "Max rows returned per list (default 60)"},
}
_WRITE = {
    "confirm": {"type": "boolean", "description": "Must be true to create the NEW playlist(s). Otherwise dry run."},
    "name": {"type": "string", "description": "Name for the new playlist"},
    "public": {"type": "boolean"},
}


def _schema(extra: dict, required=("playlist",)) -> dict:
    return {"type": "object", "properties": {**_COMMON, **extra}, "required": list(required)}


TOOLS = {
    "playlists": ("List the user's playlists (id, name, owner).", {"type": "object", "properties": {}}),
    "scan": ("Read a playlist and show every track's BPM and where it came from. Never writes.", _schema({})),
    "sort": ("Plan (and with confirm=true create) a NEW playlist sorted by BPM. Default slow to fast; desc=true for fast to slow. The source playlist is never modified.",
             _schema({**_WRITE, "desc": {"type": "boolean"}, "drop_unknown": {"type": "boolean"}})),
    "group": ("Plan/create ONE new playlist with tracks grouped by BPM bucket. Give buckets ('90-110,110-130,130+') or step.",
              _schema({**_WRITE, "buckets": {"type": "string"}, "step": {"type": "number"}})),
    "split": ("Plan/create one NEW playlist per BPM bucket. Give buckets or step.",
              _schema({**_WRITE, "buckets": {"type": "string"}, "step": {"type": "number"},
                       "include_unknown": {"type": "boolean"}, "min_tracks": {"type": "integer"}})),
    "filter": ("Plan/create a NEW playlist with only tracks within min..max BPM.",
               _schema({**_WRITE, "min": {"type": "number"}, "max": {"type": "number"}, "desc": {"type": "boolean"}})),
}


def _trim(rows: list, n: int) -> list:
    return [{k: r[k] for k in ("pos", "title", "artist", "bpm", "source")} for r in rows[:n]]


def call_tool(name: str, args: dict, client: Optional[SpotifyClient] = None) -> dict:
    client = client or SpotifyClient()
    if name == "playlists":
        return {"playlists": client.playlists()}
    if name not in TOOLS:
        raise BpmError("unknown_tool", f"Unknown tool {name}")
    o = Options(detect=bool(args.get("detect")), range=args.get("range"), desc=bool(args.get("desc")),
                drop_unknown=bool(args.get("drop_unknown")), buckets=args.get("buckets"), step=args.get("step"),
                include_unknown=bool(args.get("include_unknown")), min_bpm=args.get("min"), max_bpm=args.get("max"),
                name=args.get("name"), public=bool(args.get("public")), min_tracks=int(args.get("min_tracks") or 1))
    confirm = bool(args.get("confirm"))
    n = int(args.get("max_rows") or 60)
    res = core.execute(name, args["playlist"], o, apply=(confirm and name != "scan"), client=client)
    out = {"playlist": res["playlist"]["name"], "coverage": res["coverage"], "skipped": len(res["skipped"]),
           "applied": res["applied"]}
    if name == "scan":
        out["rows"] = _trim(res["rows"], n)
    else:
        out["plans"] = [{"name": p["name"], "tracks": p["tracks"], "preview": _trim(p["rows"], n)} for p in res["plans"]]
        out["created"] = res["created"]
        if not confirm:
            out["note"] = "DRY RUN - nothing created. Ask the user, then call again with confirm=true."
    return out


def _result(id_, result):
    return {"jsonrpc": "2.0", "id": id_, "result": result}


def _error(id_, code, msg):
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": msg}}


def handle(msg: dict, client: Optional[SpotifyClient] = None) -> Optional[dict]:
    method, id_ = msg.get("method"), msg.get("id")
    if method == "initialize":
        return _result(id_, {"protocolVersion": PROTOCOL, "capabilities": {"tools": {}},
                             "serverInfo": {"name": "spotify-bpm", "version": __version__}})
    if method in ("notifications/initialized", "initialized") or id_ is None:
        return None
    if method == "ping":
        return _result(id_, {})
    if method == "tools/list":
        return _result(id_, {"tools": [{"name": k, "description": d, "inputSchema": s} for k, (d, s) in TOOLS.items()]})
    if method == "tools/call":
        p = msg.get("params") or {}
        try:
            data = call_tool(p.get("name", ""), p.get("arguments") or {}, client)
            payload, is_err = {"ok": True, "data": data}, False
        except BpmError as e:
            payload, is_err = {"ok": False, "error": e.code, "message": e.message}, True
        except Exception as e:  # keep the server alive
            payload, is_err = {"ok": False, "error": "internal", "message": str(e)}, True
        return _result(id_, {"content": [{"type": "text", "text": json.dumps(payload)}], "isError": is_err})
    return _error(id_, -32601, f"Method not found: {method}")


def serve(stdin=None, stdout=None) -> int:
    stdin, stdout = stdin or sys.stdin, stdout or sys.stdout
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            reply = handle(json.loads(line))
        except ValueError:
            reply = _error(None, -32700, "Parse error")
        if reply is not None:
            stdout.write(json.dumps(reply) + "\n")
            stdout.flush()
    return 0
