"""Shared reasoning admission policy; never grants tools or makes model calls.

Converse retains the public-web router's decision and privacy boundary.
Knowledge can use its existing budgeted adaptive Harness for scoped tasks.
No model-selected permissions, extra provider classification or background job.
"""
import re

from app.config.settings import settings
from app.services.auto_web_research_service import blocks_public_disclosure, is_offline_task
from app.services.public_office_guard import is_public_officeholder_question

_COMPLEX_REQUEST = re.compile(
    r"\b(?:analy[sz]e|comparison|compare|evaluate|"
    r"trade[ -]?offs?|architecture|root cause|debug|"
    r"troubleshoot|roadmap|strategic plan|"
    r"step[ -]by[ -]step|deep review|deep research)\b"
    r"|তুলনা|বিশ্লেষণ|পরিকল্পনা|আর্কিটেকচার|সমস্যার কারণ|রোডম্যাপ"
    r"|比較|分析|設計|原因調査|改善計画|アーキテクチャ",
    re.IGNORECASE,
)


def is_complex_request(message: str) -> bool:
    """Conservative explicit-intent classifier, no user-data disclosure."""
    if not isinstance(message, str) or len(message) > 12_000:
        return False
    return bool(_COMPLEX_REQUEST.search(message))



# Multiple distinct goals, not simply a long prompt, justify more work.
_GOALS = (
    re.compile(r"\b(?:compare|comparison|trade[ -]?offs?|versus)\b|তুলনা|比較",re.I),
    re.compile(r"\b(?:analy[sz]e|analysis|root cause|debug|investigate)\b|বিশ্লেষণ|কারণ|分析|原因調査",re.I),
    re.compile(r"\b(?:verify|validate|evaluate|assess|evidence|risks?)\b|যাচাই|মূল্যায়ন|ঝুঁকি|検証|評価|リスク",re.I),
    re.compile(r"\b(?:plan|roadmap|design|recommend|implement|test)\b|পরিকল্পনা|সুপারিশ|設計|計画|提案",re.I),
)
_DEPTH = re.compile(r"\b(?:comprehensive|in[ -]depth|deep|thorough|step[ -]by[ -]step|multi[ -]step)\b"
                    r"|গভীর|বিস্তারিত|ধাপে ধাপে|詳細|徹底|段階的",re.I)
_SHORT = re.compile(r"\b(?:briefly|short answer|one sentence|quick answer|just the answer)\b"
                    r"|সংক্ষেপে|এক কথায়|短く|簡潔に",re.I)


def needs_iterative_reasoning(question: str) -> bool:
    if not isinstance(question,str) or not 1<=len(question)<=2000:
        return False
    if _SHORT.search(question) or is_offline_task(question):
        return False
    goals=sum(bool(pattern.search(question)) for pattern in _GOALS)
    return goals>=2 or (goals>=1 and bool(_DEPTH.search(question)))


def canary_auto_reasoning(user_id: str) -> bool:
    return (settings.AGENT_AUTO_REASONING_ENABLED
            and settings.APP_ENV.strip().lower() in {"development","test","staging"}
            and user_id in {item.strip() for item in settings.AGENT_HARNESS_ALLOWED_USER_IDS.split(",")
                            if item.strip()})


def select_public_reasoning_mode(question: str, web_mode: str, selected: str | None,
                                 *, user_id: str) -> str | None:
    # Routing never creates external disclosure. Explicit modes, direct
    # officeholder lookup and specialized fact-check remain authoritative.
    if web_mode=="off" or blocks_public_disclosure(question):
        return None
    if (not canary_auto_reasoning(user_id) or web_mode!="auto"
            or selected not in {"search","compare"} or len(question)>600
            or is_public_officeholder_question(question)):
        return selected
    return "deep" if needs_iterative_reasoning(question) else selected


def use_knowledge_reasoning(question: str, *, user_id: str,
                            document_ids: tuple[str,...]) -> bool:
    return (canary_auto_reasoning(user_id)
            and settings.AGENT_HARNESS_ENABLED
            and settings.AGENT_ADAPTIVE_RESEARCH_ENABLED
            and settings.AGENT_STRICT_GENERATION_BUDGET_ENABLED
            and settings.RAG_GROUNDING_VERIFIER_ENABLED
            and settings.AGENT_RUN_DEADLINE_SECONDS is not None
            and 1<=len(document_ids)<=50
            and len(set(document_ids))==len(document_ids)
            and needs_iterative_reasoning(question))
