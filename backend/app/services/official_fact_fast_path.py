"""Small verified-current-office fact lane; never infer a name from a title alone.

First-party evidence must be from live /extract page text. The current
government directory is independently verified, and the parser never stores
or hardcodes a politician's identity. Rich "about" requests use normal
evidence-grounded synthesis rather than this one-line shortcut.
"""
from __future__ import annotations

import re
from datetime import date
from urllib.parse import unquote, urlsplit

from app.schemas.web_research import WebResearchSource
from app.services.public_office_guard import (
    JAPAN_CURRENT_DIRECTORY, is_japan_pm_profile_question, officeholder_authoritative_url,
)


_US_ADMINISTRATION_HEADING = re.compile(
    r"(?m)^(?:#{1,4}\s*)?President\s+"
    r"([A-Z][A-Za-z.'-]+(?:\s+(?:[A-Z][A-Za-z.'-]+|[A-Z]\.)){1,4})"
    r"\s*$"
)
_BD_NAME = r"([\u0980-\u09ff]{2,}(?:[ \t]+[\u0980-\u09ff]{2,}){1,4})"
_BD_PRIME_MINISTER_LABEL = re.compile(
    r"জনাব\s+" + _BD_NAME
    + r"\s*(?:\n|\|)\s*(?:মাননীয়\s+)?প্রধানমন্ত্রী(?=\s|$|[।|])"
)
_BD_PRIME_MINISTER_HEADING = re.compile(
    r"(?m)^(?:#{1,4}\s*)?প্রধানমন্ত্রী\s*(?:\n|:)\s*"
    r"(?:Image(?::[^\n]*)?\s*\n\s*)?"
    r"জনাব\s+" + _BD_NAME
    + r"(?:\s+বিস্তারিত)?(?=\n|\s*$)"
)



# Official government roster tables may name the incumbent in a table row
# rather than a biography. Names are extracted from source text, never code.
_BD_PRIME_MINISTER_ROSTER_ROW = re.compile(
    r"(?m)^.{0,30}\|\s*(?:Image\s*\|\s*)?"
    r"জনাব\s+" + _BD_NAME + r"\s*\|\s*প্রধানমন্ত্রী(?=\s|\||$)"
)
_BD_PRIME_MINISTER_ROSTER_PREFIX = re.compile(
    r"(?m)^(?:\s*\|\s*)?প্রধানমন্ত্রী\s*জনাব\s+"
    + _BD_NAME + r"(?=\s*\||\s*$)"
)
_BD_APPOINTED_DATE = re.compile(
    r"(?:নিয়োগের তারিখ|নিয়োগের তারিখ)\s*[:：]\s*"
    r"([০-৯0-9]{2}[-/][০-৯0-9]{2}[-/][০-৯0-9]{4})"
)
_BN_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
_MONTH_NAMES = (
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
)


def _official_appointment_date(page_text: str) -> str | None:
    matched = _BD_APPOINTED_DATE.search(page_text)
    if matched is None:
        return None
    day, month, year = (
        int(part)
        for part in re.split(r"[-/]", matched.group(1).translate(_BN_DIGITS))
    )
    if not (1 <= day <= 31 and 1 <= month <= 12 and 2020 <= year <= 2100):
        return None
    return f"{day} {_MONTH_NAMES[month - 1]} {year}"



def _is_verified_bd_current_office_url(url: str) -> bool:
    parsed = urlsplit(url)
    if parsed.scheme != "https" or parsed.username or parsed.password:
        return False
    host = (parsed.hostname or "").lower()
    if host == "pmo.gov.bd":
        if parsed.path in ("", "/"):
            return True
        # The live cabinet roster is a current directory at PMO, not an
        # old speech or political-news article. Decode only for path checks.
        return (
            parsed.path.startswith("/pages/static-pages/")
            and "মন্ত্রিসভা" in unquote(parsed.path)
        )
    if host == "cabinet.gov.bd":
        return parsed.path in ("", "/") or parsed.path.startswith(
            ("/pages/office-heads/", "/pages/static-pages/")
        )
    return False


def _extract_current_bd_name(page_text: str) -> str | None:
    page = page_text.replace("\r\n", "\n").replace("\r", "\n")
    for pattern in (
        _BD_PRIME_MINISTER_LABEL,
        _BD_PRIME_MINISTER_HEADING,
        _BD_PRIME_MINISTER_ROSTER_ROW,
        _BD_PRIME_MINISTER_ROSTER_PREFIX,
    ):
        match = pattern.search(page)
        if match:
            name = " ".join(match.group(1).split())
            # Government directory links often append "details" after name.
            name = re.sub(r"[ \t]+বিস্তারিত$", "", name).strip()
            if "প্রাক্তন" not in name and "সাবেক" not in name:
                return name
    return None



# The stable directory explicitly separates 現職 from archived cabinets.
# No numbered cabinet URL or incumbent name is embedded in this parser.
_JP_CURRENT = re.compile(r"(?m)^\s*(?:#{1,6}\s*)?現職\s*$")
_JP_ENTRY = re.compile(
    r"(?m)^\s*(?:[-*]\s*)?(?:#{1,6}\s*)?第\s*([0-9０-９]{1,4})\s*代\s*$"
    r"\s*(?:#{1,6}\s*)?([\u3400-\u9fff々〆ヶぁ-ゖァ-ヺ]{1,12}"
    r"(?:[ \t\u3000]+[\u3400-\u9fff々〆ヶぁ-ゖァ-ヺ]{1,12}){1,3})\s*$"
)
_JP_TENURE = re.compile(
    r"(?:令和|平成|昭和)\s*[0-9０-９元]+年\s*[0-9０-９]+月\s*[0-9０-９]+日\s*[～〜~]\s*現在"
)

def _extract_current_japan(page_text: str) -> tuple[int, str, str] | None:
    page = page_text.replace("\r\n", "\n").replace("\r", "\n")
    starts = list(_JP_CURRENT.finditer(page))
    if len(starts) != 1:
        return None
    # Refuse a historical entry even if its name is otherwise well formed.
    section = page[starts[0].end():]
    next_section = re.search(r"(?m)^\s*#{1,3}\s*(?:令和|平成|昭和|大正|明治)\s*$", section)
    if next_section:
        section = section[:next_section.start()]
    section = section[:1800]
    entries = list(_JP_ENTRY.finditer(section))
    if len(entries) != 1:
        return None
    entry = entries[0]
    entry_tail = section[entry.end():]
    if not _JP_TENURE.search(entry_tail):
        return None
    name = " ".join(entry.group(2).split())
    tenure = _JP_TENURE.search(entry_tail)
    assert tenure is not None
    return int(entry.group(1)), name, ("現職\n" + entry.group(0).strip() + "\n" + tenure.group(0))



def japan_current_term_start(evidence: str) -> str | None:
    """Return a verified current term start, not the first-ever appointment."""
    match = re.search(
        r"(令和|平成|昭和)\s*([0-9０-９]+|元)年\s*([0-9０-９]+)月\s*"
        r"([0-9０-９]+)日\s*[～〜~]\s*現在", evidence,
    )
    if not match:
        return None
    era, year, month, day = match.groups()
    try:
        start = date({"令和": 2018, "平成": 1988, "昭和": 1925}[era]
                     + (1 if year == "元" else int(year)), int(month), int(day))
    except ValueError:
        return None
    if start > date.today():
        return None
    return start.isoformat()


def japan_english_profile_url(number: int) -> str:
    """A validated current cabinet number, never a model-supplied URL."""
    if not 1 <= number <= 9999:
        raise ValueError("Invalid cabinet number")
    return f"https://japan.kantei.go.jp/{number}/meibo/index.html"


def extract_japan_english_profile(page: str, number: int) -> str | None:
    """Require a matching ordinal and a named current-PM profile heading."""
    ordinal = re.search(
        rf"(?m)^\s*(?:#{{1,6}}\s*)?The {number}(?:st|nd|rd|th) Prime Minister\s*$",
        page,
    )
    if not ordinal:
        return None
    window = page[max(0, ordinal.start()-200):ordinal.end()+200]
    names = re.findall(
        r"(?m)^[ \t]*(?:#{1,6}[ \t]+)?"
        r"([A-Z][A-Z.'-]{1,30}(?:[ \t]+[A-Z][A-Za-z.'-]{1,30}){1,4})[ \t]*$",
        window,
    )
    names = [name for name in names if name.split()[0].isupper()
             and not all(word.isupper() for word in name.split())]
    return names[0] if len(set(names)) == 1 else None


def _japan_answer(question: str, sources: list[WebResearchSource], extracted_urls: set[str],
                  pages: dict[str, str]) -> tuple[str, WebResearchSource] | None:
    for source in sources:
        if source.url != JAPAN_CURRENT_DIRECTORY or source.url not in extracted_urls:
            continue
        extracted = _extract_current_japan(pages.get(source.url, ""))
        if extracted is None:
            return None
        number, name, evidence = extracted
        if re.search(r"[\u3040-\u30ff\u3400-\u9fff]", question):
            answer = f"現在の日本の内閣総理大臣は{name}です。"
        elif re.search(r"[\u0980-\u09ff]", question):
            answer = f"জাপানের বর্তমান প্রধানমন্ত্রী {name}।"
        else:
            answer = f"The current Prime Minister of Japan is {name}."
            if is_japan_pm_profile_question(question):
                term_start = japan_current_term_start(evidence)
                if term_start:
                    answer += f" The current term began on {term_start} (Cabinet No. {number})."
        # Cite the actual current-tenure passage. The one-source fast lane
        # cannot cite a second source; do not present romanization without it.
        # Japanese spelling is an accurate fallback for any question language.
        return f"{answer} {source.citation}", source.model_copy(update={"excerpt": evidence[:1500]})
    return None


def verified_officeholder_fast_answer(
    question: str,
    sources: list[WebResearchSource],
    *,
    extracted_urls: set[str],
    official_page_text: str | None = None,
    official_page_text_by_url: dict[str, str] | None = None,
) -> tuple[str, WebResearchSource] | None:
    """Use only authoritative, freshly extracted text, never search snippets."""
    official_url = officeholder_authoritative_url(question)
    if not official_url:
        return None
    pages = official_page_text_by_url or {}

    if official_url == JAPAN_CURRENT_DIRECTORY:
        return _japan_answer(question, sources, extracted_urls, pages)

    if official_url == "https://www.whitehouse.gov/administration/":
        for source in sources:
            if source.url != official_url or source.url not in extracted_urls:
                continue
            page = pages.get(source.url) or official_page_text or source.excerpt
            match = _US_ADMINISTRATION_HEADING.search(
                page.replace("\r\n", "\n").replace("\r", "\n")
            )
            if match:
                return (
                    f"The current U.S. president is {match.group(1).strip()}. "
                    f"{source.citation}",
                    source,
                )
        return None

    if official_url == "https://pmo.gov.bd/":
        validated: list[tuple[str, WebResearchSource]] = []
        for source in sources:
            if (
                source.url not in extracted_urls
                or not _is_verified_bd_current_office_url(source.url)
            ):
                continue
            page = pages.get(source.url) or (
                official_page_text if source.url == official_url else None
            ) or source.excerpt
            name = _extract_current_bd_name(page)
            if name:
                validated.append((name, source))
        # If independent official pages conflict, avoid an unsourced guess.
        if len({name for name, _ in validated}) == 1 and validated:
            name, source = validated[0]
            return (
                f"The current Prime Minister of Bangladesh is {name}. "
                f"{source.citation}",
                source,
            )
    return None


def verified_current_office_short_profile(
    question: str,
    sources: list[WebResearchSource],
    *,
    extracted_urls: set[str],
    official_page_text_by_url: dict[str, str],
) -> tuple[str, WebResearchSource] | None:
    """Answer a simple public profile with verified role/name/appointment.

    This avoids a second model guessing an unfounded refusal despite strong
    government evidence. Longer biographies still use normal grounded chat.
    """
    verified = verified_officeholder_fast_answer(
        question,
        sources,
        extracted_urls=extracted_urls,
        official_page_text_by_url=official_page_text_by_url,
    )
    if verified is None:
        return None
    answer, primary = verified
    if officeholder_authoritative_url(question) != "https://pmo.gov.bd/":
        return verified
    matched = re.fullmatch(
        r"The current Prime Minister of Bangladesh is (.+)\. \[W[1-9][0-9]*\]",
        answer,
    )
    if not matched:
        return verified
    name = matched.group(1)
    for source in sources:
        if (
            source.url not in extracted_urls
            or not _is_verified_bd_current_office_url(source.url)
        ):
            continue
        extracted = official_page_text_by_url.get(source.url, "")
        if _extract_current_bd_name(extracted) != name:
            continue
        date = _official_appointment_date(extracted)
        if date:
            return (
                f"Bangladesh's current Prime Minister is {name}. "
                f"They took office on {date}. {source.citation}",
                source,
            )
    return (
        f"Bangladesh's current Prime Minister is {name}. {primary.citation}",
        primary,
    )
