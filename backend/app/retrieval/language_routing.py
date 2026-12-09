"""Conservative Japanese retrieval routing policy; no database or model calls.

The caller must obtain source languages exclusively from authorized,
eligible documents, never from gold labels or another owner's corpus.
Unknown language metadata is not sufficient to replace the original query.
"""
import re
from typing import Iterable, Literal

Route = Literal["original", "translate", "dual"]
_KANA = re.compile(r"[\u3041-\u309f\u30a0-\u30ff\uff66-\uff9d]")
_HAN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\U00020000-\U0002fa1f]")
_OTHER_SCRIPT = re.compile(r"[\u0980-\u09ff\uac00-\ud7af\u0400-\u052f]")
_LATIN_WORD = re.compile(r"[A-Za-z]{2,}")
_LANGUAGE_ALIASES = {
    "english": "en", "eng": "en", "japanese": "ja", "jpn": "ja",
    "bengali": "bn", "bangla": "bn", "ben": "bn",
    "chinese": "zh", "zho": "zh", "chi": "zh",
}

def normalize_language(value: str | None) -> str | None:
    if not value:
        return None
    value = value.strip().lower().replace("_", "-")
    return _LANGUAGE_ALIASES.get(value, value.split("-")[0]) or None

def is_japanese_query(text: str, *, locale: str | None = None) -> bool:
    # Kana is direct script evidence. Han characters alone are ambiguous.
    if not text.strip() or _OTHER_SCRIPT.search(text):
        return False
    if _KANA.search(text):
        return True
    return bool(
        normalize_language(locale) == "ja"
        and _HAN.search(text)
        and not _LATIN_WORD.search(text)
    )

def choose_retrieval_route(
    query_text: str,
    source_languages: Iterable[str | None],
    *,
    locale: str | None = None,
    enabled: bool = False,
) -> Route:
    """Decide before translation; preserve original for unknown/mixed scopes."""
    if not enabled or not is_japanese_query(query_text, locale=locale):
        return "original"
    languages = {normalize_language(value) for value in source_languages}
    if languages == {"en"}:
        return "translate"
    if "en" in languages:
        return "dual"
    return "original"
