"""Tiny stdlib HTTP helper: User-Agent, retries, Retry-After, min spacing (thread-safe).

Adapted from music-buddy (MIT)."""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Optional

from . import __version__
from .errors import BpmError

USER_AGENT = f"spotify-bpm/{__version__} (+https://github.com/Karnaf0katom/spotify-bpm)"
RETRY_STATUSES = {429, 500, 502, 503, 504}
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


class UncertainWrite(BpmError):
    """A non-idempotent request (POST) timed out or got a 5xx: it may or may not have been applied.
    Callers must read back and verify before retrying."""

    def __init__(self, url: str, why: str):
        super().__init__("uncertain_write", f"write to {url.split('?')[0]} may or may not have succeeded ({why})")


class HttpError(BpmError):
    def __init__(self, status: int, url: str, body: str = ""):
        super().__init__(f"http_{status}", f"HTTP {status} from {url.split('?')[0]}")
        self.status = status
        self.body = body


def _retry_after(headers: Any, fallback: float) -> float:
    try:
        return max(0.0, float(headers.get("Retry-After")))
    except (TypeError, ValueError, AttributeError):
        return fallback


class Http:
    """One instance per service. ``min_interval`` spaces requests across threads."""

    def __init__(self, min_interval: float = 0.0, retries: int = 3, timeout: float = 20.0,
                 max_retry_after: float = 60.0,
                 sleep: Callable[[float], None] = time.sleep,
                 opener: Optional[Callable] = None):
        self.min_interval = min_interval
        self.retries = retries
        self.timeout = timeout
        self.max_retry_after = max_retry_after
        self.sleep = sleep
        self.opener = opener or urllib.request.urlopen
        self._next = 0.0
        self._lock = threading.Lock()

    def _space(self) -> None:
        if self.min_interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            wait = self._next - now
            self._next = max(now, self._next) + self.min_interval
        if wait > 0:
            self.sleep(wait)

    def request(self, method: str, url: str, params: Optional[dict] = None,
                headers: Optional[dict] = None, json_body: Any = None,
                data: Optional[bytes] = None) -> tuple:
        if params:
            q = {k: v for k, v in params.items() if v is not None}
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(q)
        hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        hdrs.update(headers or {})
        if json_body is not None:
            data = json.dumps(json_body).encode()
            hdrs["Content-Type"] = "application/json"
        attempt = 0
        safe = method.upper() in SAFE_METHODS
        while True:
            self._space()
            req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
            try:
                with self.opener(req, timeout=self.timeout) as r:
                    return r.status, dict(r.headers), r.read()
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "replace") if e.fp else ""
                if not safe and e.code != 429 and e.code >= 500:
                    # the server may have applied the write before failing: never blindly retry
                    raise UncertainWrite(url, f"HTTP {e.code}") from None
                if e.code in RETRY_STATUSES and attempt < self.retries:
                    delay = _retry_after(e.headers, 2 ** attempt)
                    if delay > self.max_retry_after:
                        raise HttpError(e.code, url, body) from None
                    self.sleep(delay)
                    attempt += 1
                    continue
                raise HttpError(e.code, url, body) from None
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if not safe:
                    raise UncertainWrite(url, str(getattr(e, "reason", e))) from None
                if attempt < self.retries:
                    self.sleep(2 ** attempt)
                    attempt += 1
                    continue
                raise BpmError("network", f"network error for {url.split('?')[0]}: {getattr(e, 'reason', e)}") from None

    def get_json(self, url: str, params: Optional[dict] = None,
                 headers: Optional[dict] = None) -> Any:
        _, _, body = self.request("GET", url, params=params, headers=headers)
        return json.loads(body) if body else None

    def get_bytes(self, url: str, headers: Optional[dict] = None) -> bytes:
        h = {"Accept": "*/*"}
        h.update(headers or {})
        return self.request("GET", url, headers=h)[2]
