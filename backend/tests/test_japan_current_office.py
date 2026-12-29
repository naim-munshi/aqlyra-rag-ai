"""Regression for Japan PM shorthand and live-current directory extraction."""
import json

import httpx
import pytest

from app.config.settings import settings
from app.schemas.web_research import WebResearchSource
from app.services.public_office_guard import (
    JAPAN_CURRENT_DIRECTORY, officeholder_primary_domains, officeholder_search_query,
)
from app.services.official_fact_fast_path import verified_officeholder_fast_answer
from app.services.web_research_service import research_web, WebResearchEvidenceError

CURRENT = """# 歴代内閣

## 現職

* ### 第123代

山田 花子

在職日数 12日

令和8年12月1日～現在

## 令和

* ### 第122代

佐藤 太郎

令和7年10月21日～令和8年12月1日
"""


@pytest.mark.parametrize("question", [
    "Japan pm name", "Who is the current prime minister of Japan?",
    "tell me about Japan pm",
    "日本の首相は誰？", "জাপানের প্রধানমন্ত্রী কে?",
])
def test_japan_primary_scope(question):
    assert officeholder_primary_domains(question) == ["kantei.go.jp"]
    assert officeholder_primary_domains(officeholder_search_query(question)) == ["kantei.go.jp"]


@pytest.mark.parametrize("question", [
    "Who was the prime minister of Japan in 2010?", "Who is the president of Japan?",
    "Explain Japanese prime minister powers",
])
def test_no_wrong_scope(question):
    assert officeholder_primary_domains(question) is None


def test_exact_current_section_not_historical_or_search_snippet():
    source = WebResearchSource(citation="[W1]", title="Government", url=JAPAN_CURRENT_DIRECTORY,
                               excerpt="old snippet", published_date=None)
    result = verified_officeholder_fast_answer("Japan pm name", [source],
        extracted_urls={source.url}, official_page_text_by_url={source.url: CURRENT})
    assert result is not None
    assert "山田 花子" in result[0] and "佐藤" not in result[0]
    assert "～現在" in result[1].excerpt
    assert verified_officeholder_fast_answer("Japan pm name", [source],
        extracted_urls=set(), official_page_text_by_url={source.url: CURRENT}) is None
    assert verified_officeholder_fast_answer("Japan pm name", [source],
        extracted_urls={source.url}, official_page_text_by_url={
            source.url: CURRENT.replace("～現在", "～令和8年12月2日")}) is None


def test_screenshot_query_uses_directory_extraction_without_model_or_search(monkeypatch):
    monkeypatch.setattr(settings, "WEB_RESEARCH_ENABLED", True)
    monkeypatch.setattr(settings, "TAVILY_API_KEY", "synthetic-test-key")
    monkeypatch.setattr(settings, "WEB_SEARCH_PROVIDER", "auto")
    monkeypatch.setattr(settings, "LLM_PROVIDER", "deterministic")
    calls = []
    def transport(request):
        calls.append(str(request.url))
        assert str(request.url).endswith("/extract")
        urls = json.loads(request.content)["urls"]
        if urls == [JAPAN_CURRENT_DIRECTORY]:
            return httpx.Response(200, json={"results": [
                {"url": JAPAN_CURRENT_DIRECTORY, "raw_content": CURRENT}]})
        assert urls == ["https://japan.kantei.go.jp/123/meibo/index.html"]
        return httpx.Response(200, json={"results": [
            {"url": urls[0], "raw_content": "# Cabinet\n## Profile of the Prime Minister\nThe 123rd Prime Minister\n## YAMADA Hanako\nProfile"}]})
    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        result = research_web(officeholder_search_query("Japan pm name"), client=client)
    assert len(calls) == 2
    assert result.provider_name == "aqlyra-official-fact"
    assert "Hanako Yamada (山田 花子)" in result.answer
    assert "[W1] [W2]" in result.answer
    assert len(result.sources) == 2
    assert result.sources[0].url == JAPAN_CURRENT_DIRECTORY


def test_missing_current_tenure_cannot_fall_back_to_llm(monkeypatch):
    monkeypatch.setattr(settings, "WEB_RESEARCH_ENABLED", True)
    monkeypatch.setattr(settings, "TAVILY_API_KEY", "synthetic-test-key")
    monkeypatch.setattr(settings, "WEB_SEARCH_PROVIDER", "tavily")
    monkeypatch.setattr(settings, "LLM_PROVIDER", "deterministic")
    def transport(request):
        return httpx.Response(200, json={"results": [
            {"url": JAPAN_CURRENT_DIRECTORY, "raw_content": "Former prime minister"}]})
    with httpx.Client(transport=httpx.MockTransport(transport)) as client:
        with pytest.raises(WebResearchEvidenceError):
            research_web("Japan pm name", client=client)


def test_english_profile_wrong_cabinet_is_not_used():
    from app.services.official_fact_fast_path import extract_japan_english_profile
    page = "# Cabinet\nThe 122nd Prime Minister\n## SATO Taro\nProfile"
    assert extract_japan_english_profile(page, 123) is None


def test_repeated_profile_query_keeps_verified_answer_after_empty_extract(monkeypatch):
    from app.services.public_office_guard import is_japan_pm_profile_question
    from app.services.official_fact_fast_path import japan_current_term_start
    monkeypatch.setattr(settings, "WEB_RESEARCH_ENABLED", True)
    monkeypatch.setattr(settings, "TAVILY_API_KEY", "synthetic-test-key")
    monkeypatch.setattr(settings, "WEB_SEARCH_PROVIDER", "auto")
    monkeypatch.setattr(settings, "LLM_PROVIDER", "deterministic")
    question = "tell me about Japan pm"
    canonical = officeholder_search_query(question)
    assert is_japan_pm_profile_question(canonical)
    assert japan_current_term_start("令和7年2月18日～現在") == "2025-02-18"
    fixture = CURRENT.replace("令和8年12月1日～現在", "令和7年2月18日～現在")
    answers = []
    for fail_first in (False, True, False):
        calls = []
        def transport(request):
            urls = json.loads(request.content)["urls"]
            calls.append(urls)
            if urls == [JAPAN_CURRENT_DIRECTORY]:
                if fail_first and len(calls) == 1:
                    return httpx.Response(200, json={"results": []})
                return httpx.Response(200, json={"results": [
                    {"url": urls[0], "raw_content": fixture}]})
            return httpx.Response(200, json={"results": [
                {"url": urls[0], "raw_content": "# Cabinet\nThe 123rd Prime Minister\n## YAMADA Hanako\nProfile"}]})
        with httpx.Client(transport=httpx.MockTransport(transport)) as client:
            result = research_web(canonical, client=client)
        assert len(calls) == (3 if fail_first else 2)
        assert result.provider_name == "aqlyra-official-fact"
        assert "Hanako Yamada" in result.answer
        assert "2025-02-18" in result.answer
        answers.append(result.answer)
    assert len(set(answers)) == 1
