"""Bounded knowledge-gap recovery decision for ordinary chat turns.

Problem: when Auto web routing does not pick a public question (it is a
keyword shortlist by design) and the model then answers "I don't have
information on that", the turn ends with no second attempt.

This module is only the *decision*. It calls no LLM, network or database and
changes no behaviour until a caller uses it. The caller supplies the facts it
already knows (which privacy guards fired, whether web search ran) and gets
back whether one bounded web-search retry is allowed.

Rules, in priority order:
1. A user's "web off" choice is never overridden.
2. Private, sensitive or private-context turns never escalate to the web.
3. At most one recovery per turn: the caller sets ``already_searched`` after
   it retries, so a second pass always returns NONE.
4. Only a complete short factual knowledge-gap admission counts as a gap.
   A substantive or partial answer must not trigger a replacement search.
5. The caller must classify the current subject as an eligible public lookup.

The retry query must be the current public question only, never prior
messages, memory or documents.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

MAX_GAP_ANSWER_CHARS = 220


class RecoveryAction(str, Enum):
    NONE = "none"
    SEARCH_WEB = "search_web"


@dataclass(frozen=True, slots=True)
class KnowledgeGapDecision:
    action: RecoveryAction
    reason: str


# Keep Claude's multilingual coverage, but require a complete admission.
_EN_GAP = re.compile(
    r"(?:(?:i'm sorry|sorry|unfortunately|as an ai(?: assistant| language model)?)[,.:]?\s+"
    r"(?:but\s+)?)?"
    r"(?:i (?:do not|don't) (?:have (?:any |enough |specific |reliable |much )?"
    r"(?:information|info|knowledge)(?:\s+(?:on|about|regarding)\s+[^,.!?;:\n]{1,100})?"
    r"|know(?:\s+(?:anything\s+)?about\s+[^,.!?;:\n]{1,100})?)"
    r"|(?:i am|i'm) not (?:familiar with|aware of) [^,.!?;:\n]{1,100}"
    r"|i (?:could not|couldn't|cannot|can't) find (?:any |reliable |specific )?"
    r"information(?:\s+(?:on|about|regarding)\s+[^,.!?;:\n]{1,100})?"
    r"|i (?:could not|couldn't|cannot|can't) verify that(?: from what i know)?)"
    r"[.!]?", re.IGNORECASE,
)
_JA_BN_GAP = re.compile(
    r"(?:(?:申し訳ありませんが|すみません)[、。]?)?"
    r"(?:その人物|その人|その件|その情報)(?:について)?(?:の)?"
    r"(?:情報(?:が|は)?(?:ありません|見つかりません|ございません|を持っていません)"
    r"|分かりません|わかりません)[。]?"
    r"|(?:দুঃখিত[,\s]*)?(?:এই ব্যক্তি|ওই ব্যক্তি|এই বিষয়|এই বিষয়|এই বিষয়ে|এই বিষয়ে)"
    r"(?: সম্পর্কে)?(?: আমার কাছে| আমার| আমি)? "
    r"(?:কোনো তথ্য নেই|তথ্য জানা নেই|তথ্য নেই|তথ্য নাই|জানি না)[।.]?",
)
_PARTIAL = re.compile(
    r"\b(?:but|however|although|nevertheless|yet|except|though)\b"
    r"|しかし|ただし|ですが|けれど|一方|কিন্তু|তবে|যদিও",
    re.IGNORECASE,
)


def has_knowledge_gap(draft_answer: str) -> bool:
    """Match a complete short factual admission, not a substring."""
    if not isinstance(draft_answer, str) or len(draft_answer) > MAX_GAP_ANSWER_CHARS:
        return False
    text = " ".join(draft_answer.replace("\u2019", "'").strip().split())
    remainder = re.sub(r"^(?:i'm sorry|sorry|unfortunately|as an ai(?: assistant| language model)?)[,.:]?\s+but\s+",
                       "", text, flags=re.IGNORECASE)
    return bool(text and not _PARTIAL.search(remainder)
                and (_EN_GAP.fullmatch(text) or _JA_BN_GAP.fullmatch(text)))


def decide_knowledge_gap_recovery(
    *,
    draft_answer: str,
    web_available: bool,
    user_disabled_web: bool,
    already_searched: bool,
    private_or_sensitive: bool,
    private_context_used: bool,
    public_factual_lookup: bool,
) -> KnowledgeGapDecision:
    """Decide whether one bounded web-search retry is allowed."""

    def none(reason: str) -> KnowledgeGapDecision:
        return KnowledgeGapDecision(RecoveryAction.NONE, reason)

    if user_disabled_web:
        return none("web_disabled_by_user")
    if private_or_sensitive or private_context_used:
        return none("private_context")
    if already_searched:
        return none("web_already_used")
    if not web_available:
        return none("web_unavailable")
    if not public_factual_lookup:
        return none("not_public_factual_lookup")
    if not draft_answer.strip():
        return none("empty_draft")
    if not has_knowledge_gap(draft_answer):
        return none("no_gap_detected")
    return KnowledgeGapDecision(
        RecoveryAction.SEARCH_WEB,
        "knowledge_gap_public_lookup",
    )
