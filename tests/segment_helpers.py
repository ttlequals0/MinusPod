"""Whisper-style transcript segments for pattern learning tests."""


def timed_segment(*parts):
    """One whisper segment from (text, start, end) passages, words spread evenly per passage."""
    words = []
    for passage, start, end in parts:
        tokens = passage.split()
        step = (end - start) / len(tokens)
        words.extend({'word': token, 'start': start + i * step, 'end': start + (i + 1) * step}
                     for i, token in enumerate(tokens))
    return {'start': parts[0][1], 'end': parts[-1][2],
            'text': ' '.join(part[0] for part in parts), 'words': words}
