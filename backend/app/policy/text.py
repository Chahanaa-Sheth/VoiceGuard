"""Text normalization and matching helpers (deterministic, locale-independent)."""

import re
import unicodedata
from functools import lru_cache

_NEGATORS = {"not", "never", "no", "dont", "don't", "won't", "cannot", "can't",
             "without", "nor", "neither", "wont", "cant"}
_CLAUSE_BREAK = re.compile(r"[,.;:!?]")
_SENTENCE = re.compile(r"[^.!?;\n]+[.!?;\n]*")


def normalize(text: str) -> str:
    """NFKC, drop invisible format characters (zero-width etc.), unify quotes,
    casefold, collapse whitespace. Defeats trivial obfuscation like ``st\u200bop``."""
    t = unicodedata.normalize("NFKC", text)
    t = "".join(c for c in t if unicodedata.category(c) != "Cf")
    t = t.replace("\u2019", "'").replace("\u2018", "'").replace("`", "'")
    return " ".join(t.casefold().split())


def sentences(normalized: str) -> list[str]:
    return [s.strip() for s in _SENTENCE.findall(normalized) if s.strip(" .!?;\n")]


@lru_cache(maxsize=2048)
def compile_pattern(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern)


def _negated(text: str, start: int, window: int) -> bool:
    """True if a negator appears among the ``window`` words before ``start`` in the same clause."""
    clause = _CLAUSE_BREAK.split(text[:start])[-1]
    return any(tok in _NEGATORS for tok in clause.split()[-window:])


def unnegated_match(patterns: list[str], text: str, window: int = 2) -> bool:
    """True if any pattern matches somewhere that is not directly negated.

    A narrow window (default 2 words) keeps "if you don't pay we will arrest you"
    from being treated as negated; opt-out wording uses a wider one because
    people say "I don't want you to stop calling".
    """
    for pattern in patterns:
        for m in compile_pattern(pattern).finditer(text):
            if not _negated(text, m.start(), window):
                return True
    return False


def any_match(patterns: list[str], text: str) -> bool:
    return any(compile_pattern(p).search(text) for p in patterns)
