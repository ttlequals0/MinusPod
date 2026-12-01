"""
Rules MinusPod and AdSieve apply identically: dedupe canonicalization, character rules and
the sponsor name rule. Standard library only, vendored into both; shared vectors pin the behaviour.
"""

import hashlib
import re
import unicodedata
from collections.abc import Mapping

SHARED_RULES_VERSION = "1.1.0"

MAX_SPONSOR_NAME_CHARS = 60
MAX_SPONSOR_NAME_WORDS = 6
MAX_ALIASES = 10
MAX_NAME_MARK_RUN = 4
NAME_PUNCTUATION = frozenset("&.'-+!/,()")

_TEXT_WHITESPACE = frozenset("\t\n\r")
_JOINERS = frozenset("\u200c\u200d")
# Scripts whose ordinary words use ZWNJ or ZWJ; elsewhere a joiner only hides characters.
_JOINER_SCRIPTS = frozenset(
    {
        "ARABIC",
        "DEVANAGARI",
        "BENGALI",
        "GURMUKHI",
        "GUJARATI",
        "ORIYA",
        "TAMIL",
        "TELUGU",
        "KANNADA",
        "MALAYALAM",
        "SINHALA",
        "MYANMAR",
        "KHMER",
    }
)
# Default_Ignorable_Code_Point ranges, Unicode 16.0 DerivedCoreProperties, plus U+16FE4.
_DEFAULT_IGNORABLE = (
    (0x00AD, 0x00AD),
    (0x034F, 0x034F),
    (0x061C, 0x061C),
    (0x115F, 0x1160),
    (0x17B4, 0x17B5),
    (0x180B, 0x180F),
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x206F),
    (0x3164, 0x3164),
    (0xFE00, 0xFE0F),
    (0xFEFF, 0xFEFF),
    (0xFFA0, 0xFFA0),
    (0xFFF0, 0xFFF8),
    (0x16FE4, 0x16FE4),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
    (0xE0000, 0xE0FFF),
)
_BAD_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"})
# Printable ASCII minus angle brackets never needs a per-character check.
_PLAIN_RE = re.compile(r"[\x20-\x3b\x3d\x3f-\x7e]*")
_PLAIN_WS_RE = re.compile(r"[\t\n\r\x20-\x3b\x3d\x3f-\x7e]*")
_TAG_RE = re.compile(r"<[^<>]*>")
# Characters isprintable() accepts but the rules refuse: default-ignorables, blank braille, brackets.
_SUSPECT_RE = re.compile(
    "[<>\\u2800"
    + "".join(f"{re.escape(chr(lo))}-{re.escape(chr(hi))}" for lo, hi in _DEFAULT_IGNORABLE)
    + "]"
)
_JOINER_RE = re.compile("[\u200c\u200d]")

_CANONICAL_STOPWORDS = frozenset(
    {
        "the", "a", "an", "is", "are", "was", "were", "to", "of", "for", "by",
        "and", "or", "but", "in", "on", "at", "with", "from", "this", "that",
        "you", "your", "we", "our", "my", "me", "it", "its", "as",
    }
)  # fmt: skip
_CANONICAL_DAYS = frozenset(
    {
        "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
        "mon", "tue", "wed", "thu", "fri", "sat", "sun",
    }
)  # fmt: skip
_CANONICAL_MONTHS = frozenset(
    {
        "january", "february", "march", "april", "may", "june", "july",
        "august", "september", "october", "november", "december",
        "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept",
        "oct", "nov", "dec",
    }
)  # fmt: skip
_CANONICAL_RELATIVE_TIME = frozenset(
    {"today", "tomorrow", "yesterday", "tonight", "weekend", "weekday"}
)
_CANONICAL_DROP = (
    _CANONICAL_STOPWORDS | _CANONICAL_DAYS | _CANONICAL_MONTHS | _CANONICAL_RELATIVE_TIME
)
_YEAR_RE = re.compile(r"\b(19|20)\d{2}\b")
_DATE_RE = re.compile(r"\b\d{1,2}[/\-]\d{1,2}(?:[/\-]\d{2,4})?\b")
_WHITESPACE_RUN_RE = re.compile(r"\s+")


def _nfkc(text: str) -> str:
    # is_normalized quick-checks, so already-NFKC text skips the copy.
    return text if unicodedata.is_normalized("NFKC", text) else unicodedata.normalize("NFKC", text)


# Dedupe canonicalization


def _is_english(language: str | None) -> bool:
    if not language:
        return True
    primary = str(language).strip().lower().replace("_", "-").split("-")[0]
    return primary == "en"


def _keep_char(ch: str) -> bool:
    return ch.isalnum() or ch.isspace() or unicodedata.category(ch)[0] == "M"


def _canonical_plain(text: str) -> str:
    """The canonical text before the English stopword filter."""
    if not text:
        return ""
    s = _nfkc(_nfkc(text).casefold())
    s = _DATE_RE.sub(" ", s)
    s = _YEAR_RE.sub(" ", s)
    s = "".join(ch if _keep_char(ch) else " " for ch in s)
    return _WHITESPACE_RUN_RE.sub(" ", s).strip()


def drop_stopwords(canonical: str) -> str:
    """The English stopword, day, month and relative-time filter, applied to canonical text."""
    if not canonical:
        return canonical
    return " ".join(t for t in canonical.split(" ") if t and t not in _CANONICAL_DROP)


def canonicalize_for_dedupe(text: str, language: str | None = None) -> str:
    """NFKC, casefold, dates and years and punctuation removed; English lists only for English."""
    plain = _canonical_plain(text)
    return drop_stopwords(plain) if _is_english(language) else plain


def canonical_forms(text: str, language: str | None = None) -> tuple[str, str]:
    """The canonical text for the language and the one under the other stopword mode, in one pass."""
    plain = _canonical_plain(text)
    filtered = drop_stopwords(plain)
    return (filtered, plain) if _is_english(language) else (plain, filtered)


def hash_canonical(canonical: str) -> str:
    """SHA-256 hex of canonical text, as UTF-8."""
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def canonical_hash(text: str, language: str | None = None) -> str:
    """SHA-256 hex of the UTF-8 canonical text. Empty canonical text hashes the empty string."""
    return hash_canonical(canonicalize_for_dedupe(text, language))


# Character rules


def _is_invisible(ch: str) -> bool:
    cp = ord(ch)
    # U+2800 is a blank braille cell: not default-ignorable but invisible.
    if ch == "\u2800" or unicodedata.category(ch) in _BAD_CATEGORIES:
        return True
    return any(lo <= cp <= hi for lo, hi in _DEFAULT_IGNORABLE)


def _joiner_ok(text: str, i: int) -> bool:
    """A ZWNJ or ZWJ is fine between two letters or marks of a script that uses them."""
    if i == 0 or i + 1 >= len(text):
        return False
    before, after = text[i - 1], text[i + 1]
    if unicodedata.category(before)[0] not in "LM" or unicodedata.category(after)[0] not in "LM":
        return False
    return unicodedata.name(before, "").split(" ", 1)[0] in _JOINER_SCRIPTS


def _bad_char_reason(text: str, i: int, allow_whitespace: bool = True) -> str | None:
    """Reason the character at text[i] is refused in any shared text, else None."""
    ch = text[i]
    if ch in _TEXT_WHITESPACE and allow_whitespace:
        return None
    if ch == "\x00":
        return "null byte"
    if ch in "<>":
        return "angle bracket"
    if ch in _JOINERS and _joiner_ok(text, i):
        return None
    if unicodedata.category(ch) == "Cc":
        return f"control character U+{ord(ch):04X}"
    if _is_invisible(ch):
        return f"invisible or direction character U+{ord(ch):04X}"
    return None


def _first_bad_slow(text: str, allow_whitespace: bool) -> str | None:
    for i in range(len(text)):
        reason = _bad_char_reason(text, i, allow_whitespace)
        if reason:
            return reason
    return None


def _passes(text: str, allow_whitespace: bool) -> bool:
    """True when every character passes, judged per distinct character at C speed."""
    joiners = _JOINER_RE.findall(text)
    probe = _JOINER_RE.sub("", text) if joiners else text
    if _SUSPECT_RE.search(probe):
        return False
    chars = set(probe)
    if not "".join(chars).isprintable():
        for ch in chars:
            if ch.isprintable():
                continue
            if allow_whitespace and ch in _TEXT_WHITESPACE:
                continue
            # Not a joiner here, so the verdict depends on the character alone.
            if _bad_char_reason(ch, 0, False) is not None:
                return False
    return not joiners or all(_joiner_ok(text, m.start()) for m in _JOINER_RE.finditer(text))


def _first_bad(text: str, allow_whitespace: bool = True) -> str | None:
    if (_PLAIN_WS_RE if allow_whitespace else _PLAIN_RE).fullmatch(text):
        return None
    if _passes(text, allow_whitespace):
        return None
    return _first_bad_slow(text, allow_whitespace)


def _clean_once(text: str) -> str:
    text = _TAG_RE.sub("", _nfkc(text))
    if _PLAIN_WS_RE.fullmatch(text) or _passes(text, True):
        return text
    # Joiners are judged by their neighbors, so drop everything else first.
    text = "".join(ch for ch in text if ch in _JOINERS or _bad_char_reason(ch, 0) is None)
    return "".join(ch for i, ch in enumerate(text) if _bad_char_reason(text, i) is None)


def clean(text: str) -> str:
    """Strip tags, angle brackets and invisible characters from outgoing text."""
    # Removing characters can reorder marks on renormalizing, so repeat until stable.
    while True:
        cleaned = _clean_once(text)
        if cleaned == text:
            return cleaned
        text = cleaned


def validate_text(text: object, label: str = "text") -> str | None:
    """Reason the text is refused, or None when it passes."""
    if not isinstance(text, str):
        return f"{label} is not a string"
    reason = _first_bad(_nfkc(text))
    return f"{label} contains {reason}" if reason else None


def validate_text_fields(
    text_fields: Mapping[str, object], list_fields: Mapping[str, object]
) -> list[str]:
    """Reasons for hostile text in a row: scalar fields (None is skipped) then lists of strings."""
    reasons: list[str] = []
    for label, value in text_fields.items():
        if value is not None:
            reason = validate_text(value, label)
            if reason:
                reasons.append(reason)
    for label, values in list_fields.items():
        if not isinstance(values, list):
            reasons.append(f"{label} is not a list")
            continue
        reasons.extend(r for r in (validate_text(v, label) for v in values) if r)
    return reasons


# Sponsor name rule


def _name_char_ok(ch: str) -> bool:
    if ch == " " or ch in NAME_PUNCTUATION:
        return True
    cat = unicodedata.category(ch)
    return cat[0] in "LM" or cat == "Nd" or ch in _JOINERS


def _longest_mark_run(s: str) -> int:
    run = longest = 0
    for ch in s:
        run = run + 1 if unicodedata.category(ch)[0] == "M" else 0
        longest = max(longest, run)
    return longest


def validate_name_chars(name: object, label: str = "sponsor") -> str | None:
    """Reason a name carries a hostile character, or None; no length or punctuation limits."""
    if not isinstance(name, str):
        return f"{label} is not a string"
    reason = _first_bad(_nfkc(name), allow_whitespace=False)
    return f"{label} contains {reason}" if reason else None


def validate_sponsor_name(name: object, label: str = "sponsor") -> str | None:
    """Reason a sponsor name or alias from another instance is refused, or None."""
    if not isinstance(name, str):
        return f"{label} is not a string"
    s = _nfkc(name)
    if not s.strip():
        return f"{label} is empty"
    if s != s.strip():
        return f"{label} has leading or trailing whitespace"
    if len(s) > MAX_SPONSOR_NAME_CHARS:
        return f"{label} is longer than {MAX_SPONSOR_NAME_CHARS} characters"
    if len(s.split()) > MAX_SPONSOR_NAME_WORDS:
        return f"{label} has more than {MAX_SPONSOR_NAME_WORDS} words"
    reason = validate_name_chars(s, label)
    if reason:
        return reason
    for ch in s:
        if not _name_char_ok(ch):
            return f"{label} contains disallowed character {ch!r}"
    if _longest_mark_run(unicodedata.normalize("NFD", s)) > MAX_NAME_MARK_RUN:
        return f"{label} has more than {MAX_NAME_MARK_RUN} combining marks in a row"
    return None


# Names in text

# Han, kana, Thai, Lao, Khmer, Myanmar: written without spaces between words.
_UNSPACED = (
    "\u1000-\u109f\u1780-\u17ff\u0e00-\u0eff\u3040-\u30ff\u31f0-\u31ff"
    "\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff66-\uff9f\U00020000-\U0002fa1f"
)
_UNSPACED_RE = re.compile("[" + _UNSPACED + "]")
_BEFORE = r"(?<![^\W" + _UNSPACED + "])"
_AFTER = r"(?![^\W" + _UNSPACED + "])"


def _name_re(terms: list[str]) -> re.Pattern[str]:
    parts = []
    for term in sorted(terms, key=lambda t: (-len(t), t)):
        before = not _UNSPACED_RE.match(term[0])
        after = not _UNSPACED_RE.match(term[-1])
        parts.append(
            (_BEFORE if before else "") + "(?i:" + re.escape(term) + ")" + (_AFTER if after else "")
        )
    return re.compile("|".join(parts))


def _ascii_names_in_text(terms: list[str], text: str) -> bool:
    lowered = text.lower()
    for term in terms:
        needle = term.lower()
        at = lowered.find(needle)
        while at != -1:
            end = at + len(needle)
            before_ok = at == 0 or not (text[at - 1].isalnum() or text[at - 1] == "_")
            after_ok = end == len(text) or not (text[end].isalnum() or text[end] == "_")
            if before_ok and after_ok:
                return True
            at = lowered.find(needle, at + 1)
    return False


def names_in_text(names: list[str], text: str) -> bool:
    """True when any name is in the text as a whole word, ignoring case.

    A name edge in an unspaced script needs no word boundary. Pure ASCII input is matched by
    find; anything else by the equivalent regular expression.
    """
    terms = sorted({n.strip() for n in names if n and n.strip()})
    if not terms:
        return False
    if text.isascii() and all(t.isascii() for t in terms):
        return _ascii_names_in_text(terms, text)
    return _name_re(terms).search(text) is not None
