import pytest

from spotify_bpm.matching import (Candidate, cache_key, norm, parse_title, rank_candidates, score_candidate,
                                  title_similarity)
from spotify_bpm.spotify import Track


def T(title, artist="Artist", isrc=None, dur=200000):
    return Track(uri="spotify:track:x", id="x" * 22, title=title, artists=[artist], isrc=isrc, duration_ms=dur)


@pytest.mark.parametrize("title,tags", [
    ("Song - Radio Edit", {"radio_edit"}),
    ("Song (Kobosil Kartell Mix)", {"remix"}),
    ("Song - Ignez Remix", {"remix"}),
    ("Song - Live at Wembley 1986", {"live"}),
    ("Song (Sped Up)", {"sped_up"}),
    ("Song (Slowed + Reverb)", {"slowed"}),
    ("Song - Extended Mix", {"extended"}),
    ("Song - Acoustic Version", {"acoustic"}),
    ("Song - Edit", {"edit"}),
    ("Song - Original Mix", set()),
    ("Song - 2011 Remaster", set()),
    ("Song (feat. Someone)", set()),
    ("Song - Single Version", set()),
])
def test_version_labels_are_kept_as_evidence(title, tags):
    ti = parse_title(title)
    assert ti.base == "song" and set(ti.tags) == tags


def test_different_mixes_get_different_cache_keys():
    keys = {cache_key(None, "A", t) for t in ["Song", "Song - Radio Edit", "Song (X Remix)", "Song (Y Remix)",
                                              "Song - Live", "Song (Sped Up)"]}
    assert len(keys) == 6
    assert cache_key(None, "A", "Song - 2011 Remaster") == cache_key(None, "A", "Song")
    assert cache_key("usabc1234567", "A", "S") == "isrc:USABC1234567"
    assert cache_key(None, "A", "S", spotify_id="abc") == "spotify:abc"


def test_unicode_normalization_keeps_all_scripts():
    assert norm("Beyoncé") == "beyonce"
    assert norm("ＡＢＣ") == "abc"                      # NFKC full-width
    assert norm("Straße") == "strasse"                  # casefold
    assert norm("Привет, мир!") == "привет мир"
    assert norm("東京") == "東京"
    assert norm("हिन्दी") == "हिन्दी"                    # Devanagari vowel signs survive
    assert norm("!!! ---") == ""


def test_empty_titles_never_match():
    assert title_similarity("!!!", "???") == 0.0
    e = score_candidate(T("!!!"), Candidate(title="???", artist="Artist"))
    assert not e.ok and "empty_title" in e.reasons
    assert not score_candidate(T("東京"), Candidate(title="大阪", artist="Artist")).ok
    assert score_candidate(T("東京"), Candidate(title="東京", artist="Artist", duration_s=200)).ok


def test_version_mismatch_rejected():
    assert not score_candidate(T("Song"), Candidate("Song - Live", "Artist", 200)).ok
    assert not score_candidate(T("Song (A Remix)"), Candidate("Song (B Remix)", "Artist", 200)).ok
    assert score_candidate(T("Song (A Remix)"), Candidate("Song [A Remix]", "Artist", 200)).ok
    assert not score_candidate(T("Song - Radio Edit"), Candidate("Song", "Artist", 200)).ok
    assert not score_candidate(T("Song (Sped Up)"), Candidate("Song", "Artist", 200)).ok


def test_duration_tolerance_3s():
    assert score_candidate(T("Song", dur=200000), Candidate("Song", "Artist", 202.5)).ok
    assert not score_candidate(T("Song", dur=200000), Candidate("Song", "Artist", 204)).ok


def test_same_title_different_artist():
    assert not score_candidate(T("Hello", "Adele"), Candidate("Hello", "Lionel Richie", 200)).ok


def test_isrc_exact_wins_regardless_of_bpm():
    t = T("Song", isrc="ISRC1")
    exact = Candidate("Song", "Artist", 200, isrc="ISRC1", bpm=None, ref="exact")
    fuzzy = Candidate("Song", "Artist", 200, isrc="OTHER", bpm=128, ref="fuzzy")
    best, e, status = rank_candidates(t, [fuzzy, exact])
    assert best.ref == "exact" and e.exact and status == "matched"


def test_rank_rejects_ambiguous_close_candidates():
    t = T("Song", dur=None)
    a = Candidate("Song", "Artist", None, bpm=100, ref="a")
    b = Candidate("Song", "Artist", None, bpm=130, ref="b")
    assert rank_candidates(t, [a, b])[2] == "ambiguous"
    c = Candidate("Song", "Artist", None, bpm=101, ref="c")          # compatible tempo -> fine
    assert rank_candidates(t, [a, c])[2] == "matched"
    assert rank_candidates(t, [])[2] == "no_match"
