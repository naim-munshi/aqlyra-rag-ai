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
4. Only a short answer whose opening states missing knowledge counts as a gap.
   A long, substantive answer that merely contains a disclaimer does not.

The retry query must be the current public question only, never prior
messages, memory or documents.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

# A real answer is rarely this short; a "no information" reply usually is.
MAX_GAP_ANSWER_CHARS = 600
# The admission has to be near the start, not buried in a long answer.
GAP_WINDOW_CHARS = 240


class RecoveryAction(str, Enum):
    NONE = "none"
    SEARCH_WEB = "search_web"


@dataclass(frozen=True, slots=True)
class KnowledgeGapDecision:
    action: RecoveryAction
    reason: str


_EN_GAP = re.compile(
    r"\bi\s+(?:do\s*not|don'?t)\s+(?:have|know)\s+"
    r"(?:any\s+|enough\s+|specific\s+|reliable\s+|much\s+)?"
    r"(?:information|info|data|details|knowledge|records?|anything|"
    r"who|what|about|of)\b"
    r"|\bi(?:'m|\s+am)\s+not\s+(?:aware\s+of|familiar\s+with|"
    r"sure\s+(?:who|what|about))\b"
    r"|\bi(?:'m|\s+am)\s+unable\s+to\s+(?:find|verify|confirm|locate)\b"
    r"|\bi\s+(?:cannot|can'?t|could\s*not|couldn'?t)\s+"
    r"(?:find|verify|confirm|locate)\b"
    r"|\bno\s+(?:reliable\s+)?(?:information|data|records?)\s+"
    r"(?:is\s+|are\s+|was\s+|were\s+)?(?:available|found)\b"
    r"|\b(?:knowledge\s+cut-?off|training\s+data)\b",
    re.IGNORECASE,
)
_JA_BN_GAP = re.compile(
    r"情報(?:が|は)?(?:ありません|見つかりません|ございません)"
    r"|わかりません|分かりません|存じません|把握しておりません|把握していません"
    r"|জানি\s*না|জানা\s*নেই"
    r"|তথ্য\s*(?:নেই|নাই|পাওয়া\s*যায়নি|পাইনি)",
)


def has_knowledge_gap(draft_answer: str) -> bool:
    """True when a short answer opens by admitting missing knowledge."""
    text = draft_answer.replace("\u2019", "'").strip()
    if not text or len(text) > MAX_GAP_ANSWER_CHARS:
        return False
    window = text[:GAP_WINDOW_CHARS]
    return bool(_EN_GAP.search(window) or _JA_BN_GAP.search(window))


def decide_knowledge_gap_recovery(
    *,
    draft_answer: str,
    web_available: bool,
    user_disabled_web: bool,
    already_searched: bool,
    private_or_sensitive: bool,
    private_context_used: bool,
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
    if not draft_answer.strip():
        return none("empty_draft")
    if not has_knowledge_gap(draft_answer):
        return none("no_gap_detected")
    return KnowledgeGapDecision(
        RecoveryAction.SEARCH_WEB,
        "knowledge_gap_public_lookup",
    )
