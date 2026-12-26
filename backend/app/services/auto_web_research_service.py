"""Bounded, opt-in/automatic web routing for NORMAL conversations only.

Never send conversation history, private RAG files, memory or attachment text
to the public web provider. This module only classifies the current question.
"""
import re
from typing import Literal

from app.config.settings import settings

WebMode = Literal["auto", "off", "on", "deep"]

_EXPLICIT_SEARCH = re.compile(
    r"\b(search (?:the )?web|web search|search online|look (?:it )?up online|"
    r"google (?:it|this)|browse (?:the )?web|find (?:it )?online|deep research)\b"
    r"|ওয়েবে খুঁজ|ওয়েবে খুঁজ|ইন্টারনেটে খুঁজ|ওয়েব সার্চ|ওয়েব সার্চ|"
    r"ウェブ検索|ネットで調べ|インターネットで調べ",
    re.IGNORECASE,
)
_NO_WEB = re.compile(
    r"\b(?:don't|do not|without|no)\s+(?:(?:use|using|do|search|browse)\s+)?"
    r"(?:the\s+)?(?:web|internet|browsing|search)\b"
    r"|\b(?:do not|don't)\s+(?:search|browse)\b"
    r"|ওয়েব (?:ব্যবহার|সার্চ) করো না|ওয়েব (?:ব্যবহার|সার্চ) করো না"
    r"|検索しないで|ウェブを使わないで",
    re.IGNORECASE,
)
_PERSONAL_CONTEXT = re.compile(
    r"\b(?:my|mine|our|ours)\b"
    r"|আমার|আমাদের|私の|私が|私たちの",
    re.IGNORECASE,
)
_CURRENT = re.compile(
    r"\b(?:latest|current|recent|recently|today|tonight|tomorrow|yesterday|"
    r"right now|this week|this month|this year|breaking|newest|"
    r"live scores?|as of (?:today|now)|updated)\b"
    r"|最新|現在|今日|今週|今年|速報|"
    r"সর্বশেষ|আজকের|আজকে|এখনকার|বর্তমান|নতুন খবর|এই সপ্তাহ|"
    r"এই মাস",
    re.IGNORECASE,
)
_QUESTION = re.compile(
    r"\?|\b(?:what|which|who|when|where|how|is|are|can|find|show|"
    r"compare|check|verify|tell me|give me|list)\b"
    r"|কি|কী|কবে|কোথায়|কোথায়|কেমন|খুঁজ|দেখাও|বলো|"
    r"とは|ですか|調べ|教えて|比較",
    re.IGNORECASE,
)
_PUBLIC_LOOKUP_REQUEST = re.compile(
    r"\b(?:i|we)\s+(?:want|need)\s+(?:(?:to\s+know)\s+)?"
    r"(?:(?:the|some)\s+)?(?:latest|current|recent|newest)\b"
    r"|(?:show|give)\s+me\s+(?:(?:the|some)\s+)?"
    r"(?:latest|current|recent|newest)\b",
    re.IGNORECASE,
)
_PRIVATE_ONLY = re.compile(
    r"\b(?:my uploaded|my private document|my file|our internal file|"
    r"my password|my api key|my otp|my conversation|our chat history)\b"
    r"|আমার আপলোড|আমার ব্যক্তিগত ফাইল|私のアップロード",
    re.IGNORECASE,
)
_DEEP = re.compile(r"\b(?:deep research|in.depth research|comprehensive research)\b|গভীর গবেষণা|詳細調査", re.IGNORECASE)
_COMPARE = re.compile(r"\b(?:compare|comparison|versus|vs\.?|trade.offs?)\b|তুলনা|比較", re.IGNORECASE)
_FACT_CHECK = re.compile(r"\b(?:fact.check|verify (?:the )?claim|is it true)\b|সত্যতা যাচাই|ファクトチェック", re.IGNORECASE)


# Writing/translation are tasks, not requests for facts merely because the
# input includes words like "today", "current", or "news". Explicit research
# instructions may override this in Auto; Off remains authoritative.
_OFFLINE_TASK = re.compile(
    r"^\s*(?:please\s+)?(?:translate|rewrite|rephrase|proofread|"
    r"correct\s+(?:the\s+)?grammar|summari[sz]e\s+(?:this|the following)|"
    r"write\s+(?:me\s+)?(?:an?\s+|the\s+)?(?:email|letter|poem|story|essay|"
    r"message|caption|code|function|program)|"
    r"draft\s+(?:an?\s+|the\s+)?(?:email|letter|message|reply)|"
    r"solve\s+(?:this\s+)?(?:equation|math problem))\b"
    r"|^\s*(?:翻訳して|以下を要約|文章を修正|メールを書いて|"
    r"অনুবাদ করো|অনুবাদ করে দাও|ইমেইল লিখে দাও|গল্প লিখে দাও)",
    re.IGNORECASE,
)
# A calendar year alone does not mean "latest". Explicit year-bound
# applications, price lists and schedules do need fresh source discovery.
_YEAR_BOUND_PUBLIC_LOOKUP = re.compile(
    r"\b20\d{2}\b.{0,75}\b(?:admissions?|application deadlines?|"
    r"scholarships?|tuition|visa requirements?|tax rates?|schedules?|elections?|events?|news|headlines)\b"
    r"|\b(?:admissions?|application deadlines?|scholarships?|tuition|"
    r"visa requirements?|tax rates?|schedules?|elections?|events?|news|headlines)\b.{0,75}\b20\d{2}\b",
    re.IGNORECASE,
)


def is_offline_task(question: str) -> bool:
    return bool(_OFFLINE_TASK.search(question)) and not bool(_EXPLICIT_SEARCH.search(question))


# Shared outbound-query guard. Public names and general factual questions are
# permitted. This is deliberately conservative and is not a full PII classifier.
# Do not send contact details, secrets or private-context requests to search.
_PRIVATE_DISCLOSURE = re.compile(
    r"\b(?:home|residential|private|personal)\s+(?:address|phone(?:\s+number)?|"
    r"email(?:\s+address)?|contact(?:\s+details)?|location)\b"
    r"|\b(?:my|our|his|her|their|your)\s+(?:password|passcode|otp|"
    r"api[ _-]?key|access token|refresh token|bank account|credit card|"
    r"private (?:file|document)|chat history)\b"
    r"|\b(?:my|our)\s+(?:friend|classmate|neighbor|neighbour|coworker|patient)\b"
    r"|\b(?:find|show|give|locate|search for|get)\b.{0,100}"
    r"\b(?:phone number|email address|home address|residential address)\b"
    r"|\bwhere\s+(?:does|do|is|are)\s+[a-z][a-z .'-]{1,70}\s+"
    r"(?:live|lives|stay|stays|reside|resides)\b"
    r"|\b(?:find|show|give|locate|search for|get)\b.{0,100}"
    r"\b(?:residence|residential location|home location)\b"
    r"|\b(?:password|passcode|otp|api[ _-]?key|access token|refresh token|secret)"
    r"\s*[:=]\s*\S+"
    r"|[\w.+-]+@[\w.-]+\.[a-z]{2,}"
    r"|自宅住所|個人の電話番号|個人のメールアドレス|私のパスワード|どこに住んで|自宅はどこ|住居の場所"
    r"|বাসার ঠিকানা|ব্যক্তিগত ফোন|ব্যক্তিগত ঠিকানা|আমার পাসওয়ার্ড|আমার পাসওয়ার্ড|কোথায় থাকে|কোথায় থাকে|বাসার অবস্থান",
    re.IGNORECASE | re.DOTALL,
)


def blocks_public_disclosure(question: str) -> bool:
    """Common sensitive targets and explicit no-web; independent of mode."""
    return bool(_NO_WEB.search(question) or _PRIVATE_ONLY.search(question)
                or _PRIVATE_DISCLOSURE.search(question))


def choose_web_mode(question: str, mode: WebMode = "auto") -> str | None:
    """Return supported research mode or None. Defaults to no external disclosure."""
    if mode == "off" or blocks_public_disclosure(question):
        return None
    if mode not in ("auto", "on", "deep"):
        raise ValueError("Unsupported web mode")
    if mode == "auto":
        if not settings.WEB_RESEARCH_ENABLED or is_offline_task(question):
            return None
        if (_PRIVATE_ONLY.search(question) or _PERSONAL_CONTEXT.search(question)) and not _EXPLICIT_SEARCH.search(question):
            return None
        if not _EXPLICIT_SEARCH.search(question) and not (
            (_CURRENT.search(question) or _YEAR_BOUND_PUBLIC_LOOKUP.search(question)) and (
                _QUESTION.search(question) or _PUBLIC_LOOKUP_REQUEST.search(question)
            )
        ):
            return None
    if mode == "deep" or _DEEP.search(question):
        return "deep"
    if _FACT_CHECK.search(question):
        return "fact_check"
    if _COMPARE.search(question):
        return "compare"
    return "search"


def detect_time_range(question: str) -> str | None:
    """Tavily freshness filter is a hint; never infer actual publication dates."""
    if re.search(
        r"\b(?:today|tonight|yesterday|right now)\b|"
        r"今日|本日|আজকের|আজকে|আজ",
        question, re.IGNORECASE,
    ):
        return "day"
    if re.search(
        r"\b(?:this week|past week|last week)\b|"
        r"今週|এই সপ্তাহ",
        question, re.IGNORECASE,
    ):
        return "week"
    if re.search(
        r"\b(?:this month|past month|last month)\b|"
        r"今月|এই মাস",
        question, re.IGNORECASE,
    ):
        return "month"
    if re.search(
        r"\b(?:this year|past year|last year)\b|"
        r"今年|এই বছর",
        question, re.IGNORECASE,
    ):
        return "year"
    if re.search(
        r"\b(?:latest|current|recent|recently|newest|breaking|updated)\b|"
        r"最新|現在|速報|সর্বশেষ|এখনকার|বর্তমান",
        question, re.IGNORECASE,
    ):
        return "month"
    # A calendar year alone is not a "past month" search hint.
    return None


def cited_web_answer(answer: str, sources: list) -> str:
    """Show only cited public sources; never present unrelated search hits as evidence."""
    cited_indices = {
        int(value) for value in re.findall(r"\[W([1-9][0-9]*)\]", answer, re.I)
    }
    entries = []
    for index, source in enumerate(sources, start=1):
        if index not in cited_indices:
            continue
        title = re.sub(r"[\[\]()\r\n<>]", " ", source.title).strip()[:160]
        url = source.url.replace(")", "%29")
        entries.append(f"- {source.citation} [{title or 'Source'}]({url})")
    if not entries:
        return answer.rstrip()
    return answer.rstrip() + "\n\n**Web sources**\n" + "\n".join(entries)
