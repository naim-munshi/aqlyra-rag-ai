"""Guest-only public facts: no live lookup, private memory or provider calls.

Reuse current-office intent detection without the authenticated web capability
status. The product's explicit public founder facts are reference-only.
"""
from __future__ import annotations

import re

from app.product_identity import PRODUCT_FOUNDER, PRODUCT_NAME
from app.services.public_office_guard import (
    is_ambiguous_public_officeholder_question,
    is_bangladesh_pm_profile_question,
    is_public_officeholder_question,
)


def _lang(message: str) -> str:
    if any("\u0980" <= ch <= "\u09ff" for ch in message):
        return "bn"
    if any("\u3040" <= ch <= "\u30ff" or "\u3400" <= ch <= "\u9fff" for ch in message):
        return "ja"
    return "en"


_CLARIFY = {
    "en": "Which country do you mean?",
    "bn": "কোন দেশের প্রধানমন্ত্রী বা রাষ্ট্রপতির কথা বলছেন?",
    "ja": "どの国の首相・大統領についてですか？",
}
_UNVERIFIED = {
    "en": "I can't verify the current officeholder from live sources in this chat. Please check an official government source.",
    "bn": "এই চ্যাটে লাইভ সূত্র দিয়ে বর্তমান পদাধিকারীকে যাচাই করতে পারছি না। সরকারি সূত্র দেখুন।",
    "ja": "このチャットでは現在の在職者をライブ情報で確認できません。政府の公式情報をご確認ください。",
}


def guest_public_fact_reply(message: str, *, history: list[dict[str, str]]) -> str | None:
    lang = _lang(message)
    if is_public_officeholder_question(message) or is_bangladesh_pm_profile_question(message):
        return _CLARIFY[lang] if is_ambiguous_public_officeholder_question(message) else _UNVERIFIED[lang]

    # Only bind a short jurisdiction response to the immediately preceding
    # explicit office question and our exact clarification, not arbitrary history.
    if len(history) >= 2:
        previous, reply = history[-2:]
        prior = previous["content"]
        if (previous["role"] == "user" and reply["role"] == "assistant"
            and is_ambiguous_public_officeholder_question(prior)
            and reply["content"] == _CLARIFY[_lang(prior)]
            and re.fullmatch(r"[\w .'-]{2,60}[?？。]?", message, re.UNICODE)
            and len(message.split()) <= 4):
            return _UNVERIFIED[_lang(prior)]

    # Narrow direct founder/creator questions. The broad authenticated
    # identity resolver can claim document tools, so do not call it here.
    normalized = " ".join(message.casefold().split()).rstrip(" ?？。।")
    founder = (
        re.fullmatch(r"(?:who (?:founded|created|built|made) (?:aqlyra|you)|who is the (?:founder|creator) of aqlyra|aqlyra (?:founder|creator)(?: ke)?)", normalized)
        or re.fullmatch(r"aqlyra[- ]?এর (?:প্রতিষ্ঠাতা|নির্মাতা) কে", normalized)
        or re.fullmatch(r"aqlyraの(?:創設者|創業者|開発者)(?:は誰|は)", normalized)
    )
    if founder:
        return {
            "en": f"{PRODUCT_NAME} was founded by {PRODUCT_FOUNDER}.",
            "bn": f"{PRODUCT_NAME}-এর প্রতিষ্ঠাতা ও নির্মাতা {PRODUCT_FOUNDER}।",
            "ja": f"{PRODUCT_NAME}の創設者は {PRODUCT_FOUNDER} です。",
        }[lang]
    # Reuse only reference facts and a bounded follow-up after a known
    # founder question. Do not infer an address or unconfigured CEO role.
    if len(history) >= 2 and history[-2]["role"] == "user" and history[-1]["role"] == "assistant":
        previous_answer = guest_public_fact_reply(history[-2]["content"], history=[])
        if previous_answer is not None and PRODUCT_FOUNDER in previous_answer and history[-1]["content"] == previous_answer:
            if re.fullmatch(r"(?:where does he live|where is his home|what is his address|তিনি কোথায় থাকেন|তিনি কোথায় থাকেন|তার বাসা কোথায়|তার বাসা কোথায়|彼はどこに住んでいますか)", normalized):
                return {
                    "en": "I don't have verified public information about his residential location.",
                    "bn": "তাঁর ব্যক্তিগত বাসস্থান সম্পর্কে যাচাই করা প্রকাশ্য তথ্য নেই।",
                    "ja": "本人の居住地について確認済みの公開情報はありません。",
                }[lang]
            if re.fullmatch(r"(?:what does he do|what is his job|what does he work on|তিনি কী করেন|তিনি কি করেন|তার কাজ কি|彼は何をしていますか)", normalized):
                return {
                    "en": f"{PRODUCT_FOUNDER} builds {PRODUCT_NAME}, an AI and RAG software platform.",
                    "bn": f"{PRODUCT_FOUNDER} {PRODUCT_NAME}-এর AI ও RAG সফটওয়্যার তৈরি করেন।",
                    "ja": f"{PRODUCT_FOUNDER} はAI・RAGプラットフォーム {PRODUCT_NAME} を開発しています。",
                }[lang]
    return None
