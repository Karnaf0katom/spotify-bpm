"""Spotify Authorization Code + PKCE. Every user brings their own Spotify app (client id).

No client secret is needed. The (rotated) refresh token is persisted on every refresh.
Adapted from music-buddy (MIT)."""
from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
import re
import secrets
import threading
import time
import urllib.parse
from typing import Callable, Optional

from . import paths
from .errors import BpmError
from .http import Http, HttpError

AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
REDIRECT_HOST, REDIRECT_PORT = "127.0.0.1", 8888
REDIRECT_URI = f"http://{REDIRECT_HOST}:{REDIRECT_PORT}/callback"
SCOPES = "playlist-read-private playlist-read-collaborative playlist-modify-private playlist-modify-public"
REFRESH_MARGIN_S = 60
_CLIENT_ID_RE = re.compile(r"[0-9a-f]{32}")


def normalize_client_id(raw: str) -> str:
    cid = (raw or "").strip().lower()
    if not _CLIENT_ID_RE.fullmatch(cid):
        raise BpmError("bad_client_id",
                       "That doesn't look like a Spotify client ID (32 characters, 0-9 and a-f). "
                       "Copy it from your app page at developer.spotify.com/dashboard.")
    return cid


def save_client_id(raw: str) -> str:
    cid = normalize_client_id(raw)
    cfg = paths.load_config()
    cfg["client_id"] = cid
    paths.save_config(cfg)
    return cid


def client_id() -> str:
    env = os.environ.get("SPOTIFY_CLIENT_ID")
    if env:
        return normalize_client_id(env)
    cid = paths.load_config().get("client_id")
    if not cid:
        raise BpmError("not_set_up", "No Spotify client ID. Set SPOTIFY_CLIENT_ID or run "
                                     "`spotify-bpm login --client-id <ID>`.")
    return cid


def code_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def start_login() -> str:
    cid = client_id()
    verifier = secrets.token_urlsafe(64)[:96]
    state = secrets.token_urlsafe(16)
    paths.write_secret_json(paths.pending_file(), {"verifier": verifier, "state": state,
                                                    "created": int(time.time())})
    q = {"client_id": cid, "response_type": "code", "redirect_uri": REDIRECT_URI,
         "code_challenge_method": "S256", "code_challenge": code_challenge(verifier),
         "state": state, "scope": SCOPES}
    return AUTH_URL + "?" + urllib.parse.urlencode(q)


def parse_callback(pasted: str) -> dict:
    s = (pasted or "").strip().strip("\"'")
    query = urllib.parse.urlparse(s).query if "?" in s else s
    q = {k: v[0] for k, v in urllib.parse.parse_qs(query).items()}
    if "error" in q:
        msg = ("You pressed Cancel on the Spotify page." if q["error"] == "access_denied"
               else f"Spotify refused the login: {q['error']}.")
        raise BpmError("login_denied", msg + " Run `spotify-bpm login` to try again.")
    if "code" not in q:
        raise BpmError("bad_callback", "No code in that URL. Paste the whole address from the "
                                       "browser bar, starting with http://127.0.0.1:8888/callback?code=")
    return q


def _token_post(http: Http, form: dict) -> dict:
    try:
        _, _, body = http.request("POST", TOKEN_URL, data=urllib.parse.urlencode(form).encode(),
                                  headers={"Content-Type": "application/x-www-form-urlencoded"})
    except HttpError as e:
        err = ""
        try:
            err = json.loads(e.body).get("error", "")
        except (ValueError, AttributeError):
            pass
        if err == "invalid_grant":
            raise BpmError("login_expired", "That login code or refresh token is no longer valid. "
                                            "Run `spotify-bpm login` again.") from None
        if err == "invalid_client":
            raise BpmError("bad_client_id", "Spotify doesn't recognize this client ID.") from None
        if e.status == 400 and "redirect" in (e.body or "").lower():
            raise BpmError("bad_redirect", f"Add exactly {REDIRECT_URI} as a Redirect URI in your "
                                           "Spotify app settings, save, and log in again.") from None
        raise
    return json.loads(body)


def _store(tok: dict, now: float, old: Optional[dict] = None) -> dict:
    out = {"access_token": tok["access_token"],
           "token_type": tok.get("token_type", "Bearer"),
           "scope": tok.get("scope", (old or {}).get("scope", "")),
           "expires_at": int(now + int(tok.get("expires_in", 3600))),
           # Spotify may rotate the refresh token; keep the old one only if none is returned.
           "refresh_token": tok.get("refresh_token") or (old or {}).get("refresh_token")}
    paths.write_secret_json(paths.token_file(), out)
    return out


def finish_login(pasted: str, http: Optional[Http] = None,
                 now: Callable[[], float] = time.time) -> dict:
    q = parse_callback(pasted)
    pending = paths.read_json(paths.pending_file())
    if not pending:
        raise BpmError("no_pending_login", "Run `spotify-bpm login` first.")
    if q.get("state") != pending["state"]:
        raise BpmError("state_mismatch", "That URL is from a different login attempt. "
                                         "Run `spotify-bpm login` again and use the newest link.")
    tok = _token_post(http or Http(retries=2), {
        "grant_type": "authorization_code", "code": q["code"], "redirect_uri": REDIRECT_URI,
        "client_id": client_id(), "code_verifier": pending["verifier"]})
    stored = _store(tok, now())
    try:
        paths.pending_file().unlink()
    except FileNotFoundError:
        pass
    return stored


def listen_for_redirect(timeout: float = 300.0) -> str:
    """Run a one-shot local server on 127.0.0.1:8888 and return the callback URL."""
    got: dict = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path.startswith("/callback"):
                got["url"] = f"http://{REDIRECT_HOST}:{REDIRECT_PORT}{self.path}"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"<h3>spotify-bpm: logged in. You can close this tab.</h3>")
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, *_a):
            pass

    srv = http.server.HTTPServer((REDIRECT_HOST, REDIRECT_PORT), H)
    srv.timeout = 1.0
    deadline = time.time() + timeout
    t = threading.current_thread()  # noqa: F841
    while "url" not in got and time.time() < deadline:
        srv.handle_request()
    srv.server_close()
    if "url" not in got:
        raise BpmError("login_timeout", "Timed out waiting for the Spotify redirect.")
    return got["url"]


def load_token() -> dict:
    tok = paths.read_json(paths.token_file())
    if not tok or not tok.get("access_token"):
        raise BpmError("not_logged_in", "Not logged in to Spotify. Run `spotify-bpm login`.")
    return tok


def refresh(tok: dict, http: Optional[Http] = None, now: Callable[[], float] = time.time) -> dict:
    if not tok.get("refresh_token"):
        raise BpmError("login_expired", "Spotify login expired. Run `spotify-bpm login`.")
    new = _token_post(http or Http(retries=2), {
        "grant_type": "refresh_token", "refresh_token": tok["refresh_token"], "client_id": client_id()})
    return _store(new, now(), old=tok)


def needs_refresh(tok: dict, now: float) -> bool:
    return now >= int(tok.get("expires_at", 0)) - REFRESH_MARGIN_S
