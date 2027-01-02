"""Where in a stored transcript a search query is first spoken."""
import re

from utils.text import parse_transcript_segments

_WORD = re.compile(r'\w+', re.UNICODE)
_STOPWORDS = frozenset('a an and are as at be by for from in is it of on or the to with'.split())
_SUFFIXES = ('ing', 'ed', 'es', 's')


def _stem(word: str) -> str:
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[:-len(suffix)]
    return word


def query_terms(query: str) -> list[str]:
    """The lowercase word stems of a query, without the words nearly every text holds."""
    words = [w.lower() for w in _WORD.findall(query)]
    return [_stem(w) for w in words if w not in _STOPWORDS] or [_stem(w) for w in words]


def first_match_seconds(transcript: str, query: str) -> float | None:
    """Start of the first transcript segment that holds the whole query, else all its terms, else any term; None without a match.

    Read in one pass over the segments, so the cost is that of parsing one transcript.
    """
    terms = query_terms(query)
    if not terms:
        return None
    phrase = ' '.join(w.lower() for w in _WORD.findall(query))
    best: tuple[int, float] | None = None
    for segment in parse_transcript_segments(transcript):
        text = segment['text'].lower()
        if phrase and phrase in ' '.join(_WORD.findall(text)):
            return segment['start']
        score = sum(term in text for term in terms)
        if score and (best is None or score > best[0]):
            best = (score, segment['start'])
            if score == len(terms):
                return segment['start']
    return best[1] if best else None
