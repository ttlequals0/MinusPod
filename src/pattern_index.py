"""Hashed n-gram index of pattern templates.

A window is scored against a pattern by cosine over raw term counts, with the window
counted only on the base ad vocabulary and that pattern's own n-grams. Nothing is
fitted on the catalog, so adding patterns cannot move another pattern's score.
"""
import hashlib
import json
import logging
import os
import tempfile
from pathlib import Path

import numpy as np
import scipy
import scipy.sparse as sp
import sklearn
from sklearn.feature_extraction.text import HashingVectorizer
from sklearn.preprocessing import normalize

from utils.pattern_similarity import is_english

logger = logging.getLogger('podcast.textmatch')

INDEX_FILE = '.pattern-index.npz'
N_FEATURES = 2 ** 24

# Common ad words always counted in a window, so a window full of ad talk that is not
# this pattern's ad still dilutes the score.
BASE_AD_VOCABULARY = [
    # Ad transition phrases
    "sponsor", "sponsored", "sponsorship", "brought", "thanks",
    "word", "break", "quick", "moment", "support", "supporters",
    # Call to action
    "promo", "code", "discount", "percent", "off", "free",
    "visit", "go", "check", "try", "sign", "offer", "deal",
    # Common ad phrases
    "mentioned", "today", "show", "episode", "podcast",
    # URLs and domains
    "dot", "com", "org", "net", "slash", "link", "click",
    # Money and value
    "money", "save", "savings", "price", "cost", "value",
    # Product types
    "service", "product", "app", "subscription", "trial",
]

GROUPS = ('en', 'other')
_VECTORIZERS = {
    group: HashingVectorizer(ngram_range=(1, 3), stop_words='english' if group == 'en' else None,
                             lowercase=True, alternate_sign=False, norm=None, n_features=N_FEATURES)
    for group in GROUPS
}
# A stored file is used only when every value matches the running code.
FORMAT_META = {'format': 1, 'n_features': N_FEATURES, 'sklearn': sklearn.__version__,
               'numpy': np.__version__, 'scipy': scipy.__version__}


def language_group(language: str | None) -> str:
    """English stop words apply to English and to patterns with no language."""
    return 'en' if is_english(language) else 'other'


def _transform(group: str, texts: list[str]):
    return _VECTORIZERS[group].transform(texts).astype(np.float64)


_BASE_ROWS = sp.vstack([(_transform(g, [' '.join(BASE_AD_VOCABULARY)]) > 0).astype(np.float64)
                        for g in GROUPS]).tocsr()


def text_similarity(text: str, others: list[str], language: str | None = None) -> np.ndarray:
    """Cosine of raw n-gram counts between text and each of others."""
    group = language_group(language)
    vector = normalize(_transform(group, [text]).tocsr())
    columns = np.sort(vector.indices)
    others = _restrict(normalize(_transform(group, others).tocsr()), columns)
    return (others @ _restrict(vector, columns).T).toarray().ravel()


def _restrict(matrix, columns):
    """csr matrix keeping only the sorted hashed columns, renumbered 0..len(columns)-1."""
    pos = np.searchsorted(columns, matrix.indices)
    pos[pos == len(columns)] = 0
    keep = columns[pos] == matrix.indices if len(columns) else np.zeros(len(pos), dtype=bool)
    rows = np.repeat(np.arange(matrix.shape[0]), np.diff(matrix.indptr))
    return sp.csr_matrix((matrix.data[keep], (rows[keep], pos[keep])),
                         shape=(matrix.shape[0], len(columns)))


def _row_key(text: str, group: str) -> bytes:
    return hashlib.sha256(f'{group}\0{text}'.encode()).hexdigest().encode('ascii')


def _digest(keys, counts) -> str:
    h = hashlib.sha256()
    for part in (keys, counts.data, counts.indices, counts.indptr):
        h.update(np.ascontiguousarray(part).tobytes())
    return h.hexdigest()


def _read(path):
    """(keys, counts) from a stored index, or None when it is missing, stale or damaged."""
    try:
        with np.load(path, allow_pickle=False) as stored:
            meta = json.loads(str(stored['meta']))
            keys = stored['keys']
            if keys.dtype != np.dtype('S64'):
                raise ValueError(f'unexpected key type {keys.dtype}')
            counts = sp.csr_matrix((stored['data'], stored['indices'], stored['indptr']),
                                   shape=(len(keys), N_FEATURES))
        if {k: meta.get(k) for k in FORMAT_META} != FORMAT_META:
            logger.info('Stored pattern index was built by other library versions; rebuilding')
            return None
        counts.check_format(full_check=True)
        if meta.get('digest') != _digest(keys, counts):
            raise ValueError('checksum mismatch')
        return keys.tolist(), counts
    except FileNotFoundError:
        return None
    except Exception as e:
        logger.warning(f'Ignoring unreadable pattern index {path}: {e}')
        return None


def _write(path, keys, counts):
    """Replace path atomically, so a reader sees the old file or the new one."""
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f'{path.name}.', suffix='.tmp')
    try:
        keys = np.array(keys, dtype='S64')
        with os.fdopen(fd, 'wb') as f:
            meta = {**FORMAT_META, 'digest': _digest(keys, counts)}
            np.savez(f, meta=np.array(json.dumps(meta)), keys=keys, data=counts.data,
                     indices=counts.indices, indptr=counts.indptr)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception as e:
        logger.warning(f'Could not store pattern index at {path}: {e}')
        try:
            os.unlink(tmp)
        except OSError:
            pass


class PatternIndex:
    """Term counts per pattern template, keyed by pattern id."""

    def __init__(self, ids, groups, keys, counts):
        self.row = {pid: i for i, pid in enumerate(ids)}
        self.group = np.array([GROUPS.index(g) for g in groups], dtype=np.int8)
        self.keys = keys
        self.counts = counts
        # Scoring runs in the columns some pattern or the base vocabulary uses, so sparse
        # products cost the catalog's term count, not the 2^24 hash space.
        self.columns = np.union1d(counts.indices, _BASE_ROWS.indices)
        positions = np.searchsorted(self.columns, counts.indices).astype(np.int32)
        self.base = _restrict(_BASE_ROWS, self.columns)
        shape = (len(ids), len(self.columns))
        self.unit = normalize(sp.csr_matrix((counts.data, positions, counts.indptr), shape=shape))
        row_group = np.repeat(self.group, np.diff(counts.indptr))
        own = ~self.base.toarray().astype(bool)[row_group, positions]
        self.own_terms = sp.csr_matrix((own.astype(np.float64), positions, counts.indptr), shape=shape)

    def __contains__(self, pattern_id):
        return pattern_id in self.row

    @classmethod
    def build(cls, entries, path=None, previous=None):
        """Index (pattern_id, text, language) entries, reusing rows from previous and the stored file."""
        groups = [language_group(language) for _, _, language in entries]
        keys = [_row_key(text, group) for (_, text, _), group in zip(entries, groups, strict=True)]
        sources = [(previous.keys, previous.counts)] if previous is not None else []
        stored = None
        read_file = bool(path) and not set(keys) <= {k for ks, _ in sources for k in ks}
        if read_file:
            stored = _read(path)
            if stored is not None:
                sources.append(stored)
        found, blocks, offset = {}, [], 0
        for source_keys, source_counts in sources:
            for i, key in enumerate(source_keys):
                found.setdefault(key, offset + i)
            blocks.append(source_counts)
            offset += source_counts.shape[0]
        missing = {}
        for i, key in enumerate(keys):
            if key not in found:
                missing.setdefault(key, i)
        for group in GROUPS:
            todo = [key for key, i in missing.items() if groups[i] == group]
            if todo:
                blocks.append(_transform(group, [entries[missing[key]][1] for key in todo]).tocsr())
                found.update((key, offset + j) for j, key in enumerate(todo))
                offset += len(todo)
        counts = (sp.vstack(blocks, format='csr')[[found[key] for key in keys]] if keys
                  else sp.csr_matrix((0, N_FEATURES)))
        index = cls([pid for pid, _, _ in entries], groups, keys, counts)
        if read_file and (stored is None or set(stored[0]) != set(keys)):
            _write(path, keys, counts)
        return index

    def scorer(self, pattern_ids):
        """Function scoring a list of texts against pattern_ids, as a (texts, patterns) array."""
        rows = np.array([self.row[pid] for pid in pattern_ids], dtype=np.int64)
        parts = []
        for g, group in enumerate(GROUPS):
            cols = np.flatnonzero(self.group[rows] == g)
            if len(cols):
                parts.append((group, cols, self.unit[rows[cols]].T.tocsr(),
                              self.own_terms[rows[cols]].T.tocsr(), self.base[g].T.tocsr()))

        def score(texts):
            out = np.zeros((len(texts), len(rows)))
            if not len(texts):
                return out
            for group, cols, unit, own_terms, base in parts:
                windows = _restrict(_transform(group, texts).tocsr(), self.columns)
                squared = windows.multiply(windows).tocsr()
                result = (windows @ unit).toarray()
                norm = (squared @ own_terms).toarray()
                norm += (squared @ base).toarray()
                np.sqrt(norm, out=norm)
                np.divide(result, norm, out=result, where=norm > 0)
                if len(cols) == len(rows):
                    return result
                out[:, cols] = result
            return out
        return score

    def score(self, texts, pattern_ids) -> np.ndarray:
        """(len(texts), len(pattern_ids)) scores of each text against each pattern."""
        return self.scorer(pattern_ids)(texts)
