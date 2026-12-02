import re
import unicodedata
from dataclasses import dataclass
from enum import Enum


class ProductIdentityIntent(
    str,
    Enum,
):
    SELF_IDENTITY = "self_identity"
    FOUNDER = "founder"
    CREATOR = "creator"
    PLATFORM_IDENTITY = "platform_identity"
    EXECUTIVE_ROLE = "executive_role"


@dataclass(
    frozen=True,
    slots=True,
)
class ProductIdentityMatch:
    intent: ProductIdentityIntent
    language: str


_SECOND_PERSON_LATIN = frozenset(
    {
        "you",
        "your",
        "yourself",
        "tumi",
        "tomar",
        "tumar",
        "tomake",
        "tumake",
    }
)

_FOUNDER_LATIN = frozenset(
    {
        "founder",
        "founded",
        "founding",
        "owner", "owners", "developer", "developers", "developed",
        "creator", "created", "builder", "builders",
        "protisthata",
        "prothisthata",
    }
)

_CREATOR_LATIN = frozenset(
    {
        "creator",
        "created",
        "made",
        "built",
        "banaise",
        "banayse",
        "baniyeche",
        "banieche",
    }
)

_EXECUTIVE_LATIN = frozenset(
    {
        "ceo",
        "owner",
        "malik",
    }
)

_PLATFORM_LATIN = frozenset(
    {
        "chatgpt",
        "openai",
        "gpt",
        "groq",
        "deepseek",
        "claude",
        "gemini",
    }
)

_BANGLISH_MARKERS = frozenset(
    {
        "tumi",
        "tomar",
        "tumar",
        "tomake",
        "tumake",
        "ke",
        "ki",
        "banaise",
        "banayse",
        "baniyeche",
        "banieche",
        "protisthata",
        "prothisthata",
    }
)

_BENGALI_SECOND_PERSON = (
    "তুমি",
    "তোমার",
    "তোমাকে",
)

_BENGALI_FOUNDER = (
    "প্রতিষ্ঠাতা", "নির্মাতা", "স্রষ্টা", "মালিক", "ডেভেলপার",
    "কে বানিয়েছে", "কে বানিয়েছে", "কে তৈরি করেছে",
)

_BENGALI_CREATOR = (
    "নির্মাতা",
    "তৈরি",
    "বানিয়েছে",
    "বানিয়েছে",
    "বানিয়েছে",
    "বানানো",
)

_BENGALI_EXECUTIVE = ()


def _normalize(
    value: str,
) -> str:
    normalized = unicodedata.normalize(
        "NFKC",
        value,
    ).casefold()

    return " ".join(
        normalized.split()
    )


def _latin_tokens(
    normalized: str,
) -> set[str]:
    return set(
        re.findall(
            r"[a-z0-9]+",
            normalized,
        )
    )


def _contains_any(
    text: str,
    terms: tuple[str, ...],
) -> bool:
    return any(
        term in text
        for term in terms
    )


def _has_bengali(
    value: str,
) -> bool:
    return any(
        "\u0980" <= char <= "\u09ff"
        for char in value
    )


def _language(
    original: str,
    tokens: set[str],
) -> str:
    if _has_bengali(original):
        return "bn"

    if any("\u3040" <= char <= "\u30ff" for char in original):
        return "ja"

    if any("\uac00" <= char <= "\ud7af" for char in original):
        return "ko"

    if any("\u4e00" <= char <= "\u9fff" for char in original):
        return "zh"

    if tokens & _BANGLISH_MARKERS:
        return "bn"

    return "en"


def detect_product_identity_intent(
    message: str,
) -> ProductIdentityMatch | None:
    normalized = _normalize(message)

    if not normalized:
        return None

    tokens = _latin_tokens(
        normalized
    )

    language = _language(
        message,
        tokens,
    )

    has_aqlyra = (
        "aqlyra" in tokens
        or "aqlyra" in normalized
    )

    has_second_person = (
        bool(
            tokens
            & _SECOND_PERSON_LATIN
        )
        or _contains_any(
            normalized,
            _BENGALI_SECOND_PERSON,
        )
    )

    identity_anchor = (
        has_aqlyra
        or has_second_person
    )

    if not identity_anchor:
        return None

    has_executive_signal = (
        bool(
            tokens
            & _EXECUTIVE_LATIN
        )
        or _contains_any(
            normalized,
            _BENGALI_EXECUTIVE,
        )
    )

    if has_executive_signal:
        return ProductIdentityMatch(
            intent=(
                ProductIdentityIntent
                .EXECUTIVE_ROLE
            ),
            language=language,
        )

    multilingual_founder_terms = (
        "創設者", "創業者", "設立者", "開発者", "作った人",
        "誰が作った", "誰が開発", "生みの親", "所有者",
        "创始人", "創始人", "创建者", "開發者", "开发者",
        "창립자", "설립자", "창업자", "만든 사람", "개발자", "소유자",
        "संस्थापक", "निर्माता", "डेवलपर", "मालिक", "किसने बनाया",
        "المؤسس", "مؤسس", "المنشئ", "المطور", "مالك",
        "fondateur", "fondatrice", "fundador", "fundadora",
        "gründer", "основатель", "создатель", "разработчик",
        "développeur", "desarrollador", "desenvolvedor", "propriétaire",
    )
    has_founder_signal = (
        bool(tokens & _FOUNDER_LATIN)
        or _contains_any(normalized, _BENGALI_FOUNDER)
        or _contains_any(normalized, multilingual_founder_terms)
    )

    if has_founder_signal:
        return ProductIdentityMatch(
            intent=(
                ProductIdentityIntent
                .FOUNDER
            ),
            language=language,
        )

    has_creator_signal = (
        bool(
            tokens
            & _CREATOR_LATIN
        )
        or _contains_any(
            normalized,
            _BENGALI_CREATOR,
        )
        or (
            has_aqlyra
            and "behind" in tokens
        )
    )

    if has_creator_signal:
        return ProductIdentityMatch(
            intent=(
                ProductIdentityIntent
                .CREATOR
            ),
            language=language,
        )

    if (
        has_second_person
        and bool(
            tokens
            & _PLATFORM_LATIN
        )
    ):
        return ProductIdentityMatch(
            intent=(
                ProductIdentityIntent
                .PLATFORM_IDENTITY
            ),
            language=language,
        )

    compact = re.sub(
        r"[^a-z0-9\u0980-\u09ff]+",
        " ",
        normalized,
    )

    compact = " ".join(
        compact.split()
    )

    # Restrict self-description to concise, direct requests. Do not treat
    # "tell me about your founder" or other subject questions as self-intro.
    self_identity_phrases = {
        "who are you",
        "what are you",
        "what is your name",
        "whats your name",
        "your name",
        "who is aqlyra",
        "what is aqlyra",
        "tell me about you",
        "tell me about yourself",
        "tell us about yourself",
        "introduce yourself",
        "can you introduce yourself",
        "what do you do",
        "what can you do",
        "how can you help me",
        "tumi ke",
        "tomar nam ki",
        "tumar nam ki",
        "tomar somporke bolo",
        "tumar somporke bolo",
        "তুমি কে",
        "তোমার নাম কি",
        "তোমার নাম কী",
        "তোমার সম্পর্কে বলো",
        "নিজের সম্পর্কে বলো",
        "তুমি কী করতে পারো",
    }

    if compact.endswith(" please"):
        compact = compact[:-7].strip()

    if compact in self_identity_phrases:
        return ProductIdentityMatch(
            intent=(
                ProductIdentityIntent
                .SELF_IDENTITY
            ),
            language=language,
        )

    return None
