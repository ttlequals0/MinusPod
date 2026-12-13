"""Shared word and energy-reader builders for the word-snap tests."""


def _flat(pauses, level=-30.0, quiet=-60.0, lo=0.0, hi=400.0):
    """Reader: speech level everywhere except the quiet (start, end) spans."""
    def read(a, b):
        a, b = max(a, lo), min(b, hi)
        out = []
        for i in range(round((b - a) / 0.01)):
            t = a + i * 0.01
            out.append(quiet if any(p <= t < q for p, q in pauses) else level)
        return out
    return read


def _words(*items):
    return [{'word': w, 'start': s, 'end': e} for w, s, e in items]


def _segments(words):
    return [{'start': words[0]['start'], 'end': words[-1]['end'], 'text': ' '.join(
        w['word'] for w in words), 'words': words}]
