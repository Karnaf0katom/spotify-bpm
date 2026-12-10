"""Recording identity: Unicode-safe normalization, version labels as structured evidence,
candidate scoring and ranking.

Version labels (remix, live, edit, radio edit, sped up, ...) are *kept* and compared, never
stripped away, so different mixes of one song stay different recordings with distinct cache keys.
"""
from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Optional

# Labels that change the recording (and usually the tempo or arrangement).
_VERSION_PATTERNS = [
    ("sped_up", r"sped[\s-]*up|speed[\s-]*up|nightcore"),
    ("slowed", r"slowed|slowed down"),
    ("radio_edit", r"radio\s*(?:edit|version|mix)"),
    ("extended", r"extended|club\s*mix|12\"?\s*(?:mix|version)"),
    ("remix", r"remix|rmx|re-?edit|rework|bootleg|\bvip\b|\bdub\b"),
    ("live", r"\blive\b|en\s+vivo|ao\s+vivo|unplugged"),
    ("acoustic", r"acoustic|unplugged"),
    ("instrumental", r"instrumental|karaoke"),
    ("demo", r"\bdemo\b"),
    ("edit", r"\bedit\b"),
]
# Labels that do NOT change the recording identity for tempo purposes.
_NEUTRAL = re.compile(r"remaster(?:ed)?|\d{4}\s*remaster|original(?:\s*mix|\s*version)?|mono|stereo|"
                      r"deluxe|bonus(?:\s*track)?|explicit|clean|single(?:\s*version)?|album\s*version|"
                      r"from\s.+|feat\.?|ft\.?|featuring|with\s.+", re.I)
_FEAT = re.compile(r"\s*[\(\[]?\s*(?:feat\.?|ft\.?|featuring)\s+[^\)\]]*[\)\]]?", re.I)
_BRACKETS = re.compile(r"[\(\[]([^\)\]]*)[\)\]]")


def norm(s: str) -> str:
    """NFKC + casefold. Keeps letters, digits and combining marks of every script; strips accents
    only from Latin letters (so "Beyoncé" == "Beyonce", while Devanagari/Thai vowel signs survive).
    Everything else becomes a single space."""
    s = unicodedata.normalize("NFKC", s or "").casefold()
    out = []
    prev_latin = False
    for ch in unicodedata.normalize("NFKD", s):
        cat = unicodedata.category(ch)
        if cat.startswith("M"):
            if not prev_latin:
                out.append(ch)
            continue
        if cat[0] in "LN":
            out.append(ch)
            prev_latin = unicodedata.name(ch, "").startswith("LATIN")
        else:
            out.append(" ")
            prev_latin = False
    return " ".join(unicodedata.normalize("NFKC", "".join(out)).split())


@dataclass(frozen=True)
class TitleInfo:
    base: str                     # normalized title without version / feat labels
    tags: frozenset               # e.g. {"remix"} {"live"} {"radio_edit"}
    detail: str                   # normalized version phrase(s), e.g. "kobosil kartell mix"

    @property
    def version_key(self) -> str:
        return "+".join(sorted(self.tags)) + (":" + self.detail if self.detail else "")


def _classify(phrase: str) -> tuple:
    p = phrase.strip()
    if not p or _NEUTRAL.fullmatch(p):
        return set(), ""
    tags = {tag for tag, pat in _VERSION_PATTERNS if re.search(pat, p, re.I)}
    if tags & {"remix", "radio_edit", "extended", "sped_up", "slowed"}:
        tags.discard("edit")
    if not tags and re.search(r"\bmix\b", p, re.I):
        tags.add("remix")                     # "Kobosil Kartell Mix", "Dub Mix" ...
    if not tags and re.search(r"version|versi[oó]n", p, re.I):
        tags.add("version")
    if not tags:
        return set(), ""
    return tags, norm(p)


def parse_title(title: str) -> TitleInfo:
    t = _FEAT.sub(" ", title or "")
    phrases = []
    for m in _BRACKETS.finditer(t):
        phrases.append(m.group(1))
    t = _BRACKETS.sub(" ", t)
    # " - Something" suffixes (Spotify style: "Song - Live at X", "Song - Radio Edit")
    parts = re.split(r"\s+[-–—]\s+", t)
    base = parts[0]
    phrases.extend(parts[1:])
    tags: set = set()
    details = []
    for p in phrases:
        tg, d = _classify(p)
        if tg:
            tags |= tg
            details.append(d)
        elif not _NEUTRAL.search(p or "") and p.strip():
            # an unrecognised suffix is kept as part of the title (it may be the real title)
            base = base + " " + p
    return TitleInfo(norm(base), frozenset(tags), " / ".join(sorted(set(details))))


def title_similarity(a: str, b: str) -> float:
    """Similarity of the *base* titles (0 when either is empty)."""
    na, nb = parse_title(a).base, parse_title(b).base
    if not na or not nb:
        return 0.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


def artist_matches(spotify_artists: list, other_artist: str) -> bool:
    o = norm(other_artist)
    if not o:
        return False
    for a in spotify_artists or []:
        n = norm(a)
        if not n:
            continue
        if n == o or (len(n) >= 3 and n in o) or (len(o) >= 3 and o in n) or \
                difflib.SequenceMatcher(None, n, o).ratio() >= 0.85:
            return True
    return False


def cache_key(isrc: Optional[str], artist: str, title: str, spotify_id: Optional[str] = None) -> str:
    """Recording identity key. ISRC > Spotify ID > artist|title|version."""
    if isrc:
        return "isrc:" + isrc.strip().upper()
    if spotify_id:
        return "spotify:" + spotify_id
    ti = parse_title(title)
    first = norm((artist or "").split(",")[0])
    return f"name:{first}|{ti.base}|{ti.version_key}"


@dataclass
class Candidate:
    """A provider's candidate recording."""
    title: str
    artist: str
    duration_s: Optional[float] = None
    isrc: Optional[str] = None
    ref: Optional[str] = None           # provider id / url
    bpm: Optional[float] = None
    raw: dict = field(default_factory=dict)


@dataclass
class MatchEvidence:
    ok: bool
    score: float
    reasons: list
    exact: bool = False


DURATION_TOL_S = 3.0
_GENERIC = re.compile(r"\b(remix|rmx|mix|re ?edit|edit|rework|bootleg|version|live|radio|extended|club|original|"
                      r"vip|dub|sped up|slowed|reverb|acoustic|instrumental|demo|at|from|the|session)\b")


def _who(detail: str) -> str:
    """The distinguishing part of a version label (remixer / venue), generic words removed."""
    return " ".join(_GENERIC.sub(" ", detail or "").split())


def score_candidate(track, cand: Candidate) -> MatchEvidence:
    """Compare a Spotify Track with a provider Candidate. Identity only - BPM is never considered."""
    reasons = []
    if track.isrc and cand.isrc:
        if track.isrc.upper() == cand.isrc.upper():
            return MatchEvidence(True, 1.0, ["isrc"], exact=True)
        reasons.append("isrc_differs")
    ta, ca = parse_title(track.title), parse_title(cand.title)
    if not ta.base or not ca.base:
        return MatchEvidence(False, 0.0, reasons + ["empty_title"])
    sim = difflib.SequenceMatcher(None, ta.base, ca.base).ratio()
    if sim < 0.85:
        return MatchEvidence(False, sim, reasons + [f"title {sim:.2f}"])
    reasons.append(f"title {sim:.2f}")
    if not artist_matches(track.artists, cand.artist):
        return MatchEvidence(False, 0.0, reasons + ["artist_differs"])
    reasons.append("artist")
    if ta.tags != ca.tags:
        return MatchEvidence(False, 0.0, reasons + [f"version {ta.version_key or 'original'} != {ca.version_key or 'original'}"])
    if ta.tags:
        da, db = _who(ta.detail), _who(ca.detail)
        if (da or db) and (not da or not db or difflib.SequenceMatcher(None, da, db).ratio() < 0.8):
            return MatchEvidence(False, 0.0, reasons + [f"version detail differs ({ta.detail} / {ca.detail})"])
    reasons.append("version " + (ta.version_key or "original"))
    score = 0.6 + 0.25 * sim
    tdur = (track.duration_ms or 0) / 1000.0 or None
    if tdur and cand.duration_s:
        diff = abs(tdur - cand.duration_s)
        if diff > DURATION_TOL_S:
            return MatchEvidence(False, 0.0, reasons + [f"duration differs by {diff:.0f}s"])
        reasons.append(f"duration ±{diff:.1f}s")
        score += 0.15 * (1 - diff / DURATION_TOL_S)
    else:
        reasons.append("duration unknown")
    if "isrc_differs" in reasons:
        score -= 0.2
    return MatchEvidence(True, round(score, 3), reasons)


def rank_candidates(track, cands: list, ambiguity_margin: float = 0.03) -> tuple:
    """Return (best_candidate, evidence, status). status: matched | no_match | ambiguous.

    An exact ISRC match always wins. Among fuzzy matches the best score wins unless a second,
    different recording scores within ``ambiguity_margin`` and disagrees on tempo (non-octave).
    """
    scored = [(score_candidate(track, c), c) for c in cands]
    ok = [(e, c) for e, c in scored if e.ok]
    if not ok:
        return None, None, "no_match"
    exact = [(e, c) for e, c in ok if e.exact]
    if exact:
        return exact[0][1], exact[0][0], "matched"
    ok.sort(key=lambda ec: -ec[0].score)
    best_e, best_c = ok[0]
    for e, c in ok[1:]:
        if best_e.score - e.score > ambiguity_margin:
            break
        if best_c.bpm and c.bpm and not _tempo_compatible(best_c.bpm, c.bpm):
            return None, best_e, "ambiguous"
    return best_c, best_e, "matched"


def _tempo_compatible(a: float, b: float, tol: float = 0.04) -> bool:
    return abs(a - b) / max(a, b) <= tol
