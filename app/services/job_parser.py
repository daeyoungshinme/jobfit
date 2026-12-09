import re
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlparse

from app.constants import MAX_RAW_TEXT_CHARS
from app.enums import EXPERIENCE_LEVEL, POSITION, REGION
from app.services.dates import today_local
from app.services.experience import EXPERIENCE_MIN_RE, EXPERIENCE_RANGE_RE
from app.services.skill_extractor import extract_skill_names, term_pattern

# 섹션 분리·스킬 추출 규칙을 바꿀 때마다 올린다 — 시작 시 migrations 가 이 값과
# 스킬 사전 해시를 보고 저장된 공고/이력서의 분석 결과를 한 번 다시 계산한다.
PARSER_RULES_VERSION = 4

# 영문 헤더의 아포스트로피는 ' 와 ’ 둘 다 쓰인다.
_APOS = r"[’']?"
_MAIN_TASKS_HEADERS = [
    r"주요\s*업무", r"담당\s*업무", r"업무\s*내용", r"직무\s*내용", r"하는\s*일",
    r"이런\s*일을\s*(?:해요|합니다|하게\s*돼요|하게\s*됩니다)",
    r"responsibilities", r"key\s*responsibilities", r"role\s*(?:&|and)\s*responsibilities",
    rf"what\s*you{_APOS}ll\s*do", r"what\s*you\s*will\s*(?:be\s*)?do(?:ing)?", r"what\s*we\s*do",
]
_TECH_STACK_HEADERS = [r"기술\s*스택", r"사용\s*기술", r"개발\s*환경", r"tech\s*stack", r"our\s*stack"]
_REQUIRED_HEADERS = [
    # 병합 헤더 "자격요건 및 우대사항"은 자격요건으로 — 단독 "자격요건"보다 먼저 시도한다.
    r"자격\s*요건\s*(?:및|/|·|&)\s*우대\s*사항",
    r"자격\s*요건", r"필수\s*요건", r"필수\s*사항", r"지원\s*자격", r"필수\s*역량", r"자격\s*조건",
    r"필요\s*역량", r"요구\s*역량", r"요구\s*사항", r"지원\s*요건",
    r"이런\s*분(?:을|과)\s*(?:찾고\s*있어요|찾아요|찾습니다|함께하고\s*싶어요)",
    r"(?:minimum\s*|basic\s*)?qualifications?", r"requirements?",
    rf"what\s*you{_APOS}ll\s*(?:need|bring)", r"what\s*you\s*will\s*(?:need|bring)",
    rf"what\s*we{_APOS}re\s*looking\s*for", r"who\s*you\s*are",
]
_PREFERRED_HEADERS = [
    r"우대\s*사항",
    r"우대\s*조건",
    r"우대\s*역량",
    r"우대\s*요건",
    r"우대",
    r"이런\s*분이면\s*더\s*좋(?:아요|습니다)",
    r"이런\s*경험이\s*있(?:다면|으면)\s*더\s*좋(?:아요|습니다)",
    r"preferred\s*(?:qualifications?|skills?|experience)?",
    r"nice\s*to\s*have",
    r"what\s*we\s*prefer",
    r"bonus\s*points?",
]
# 복지/전형 헤더는 이제 내용을 버리지 않고 별도 섹션으로 저장한다 (job-fit 분석엔
# 안 쓰지만 상세 페이지 표시·비교용). 여전히 앞선 우대/자격 섹션의 경계로도 작동한다.
_BENEFITS_HEADERS = [
    r"복리\s*후생", r"혜택\s*(?:및|/)?\s*복지", r"복지\s*(?:및|/)?\s*혜택",
    r"복지", r"혜택", r"근무\s*환경", r"benefits?", r"perks?",
]
_PROCESS_HEADERS = [
    r"채용\s*전형", r"전형\s*절차", r"채용\s*절차", r"모집\s*절차", r"채용\s*프로세스",
    r"전형\s*방법", r"지원\s*절차",
]
# 여전히 내용을 버리는 순수 stop 헤더 (근무조건/제출서류/지원방법 등).
_STOP_HEADERS = [
    r"근무\s*조건", r"제출\s*서류", r"지원\s*방법", r"접수\s*방법",
]

_HEADER_PATTERN = re.compile(
    "(?P<main_tasks>" + "|".join(_MAIN_TASKS_HEADERS) + ")"
    "|(?P<tech_stack>" + "|".join(_TECH_STACK_HEADERS) + ")"
    "|(?P<required>" + "|".join(_REQUIRED_HEADERS) + ")"
    "|(?P<preferred>" + "|".join(_PREFERRED_HEADERS) + ")"
    "|(?P<benefits>" + "|".join(_BENEFITS_HEADERS) + ")"
    "|(?P<process>" + "|".join(_PROCESS_HEADERS) + ")"
    "|(?P<stop>" + "|".join(_STOP_HEADERS) + ")",
    re.IGNORECASE,
)

_SECTION_LABELS = ("main_tasks", "tech_stack", "required", "preferred", "benefits", "process")

# Characters that only ever decorate a header line ("[자격요건]", "■ 우대사항",
# "혜택 및 복지 :") — stripped from both ends before checking whether the line
# is *entirely* a header. Real prose lines that merely mention "복지" inside a
# longer sentence (or inside another word like "복지카드") won't fullmatch
# after stripping, so they're left alone instead of being misread as headers.
# Includes "\r" as defense-in-depth against stray CRLF line endings that
# normalize_newlines() should already have stripped before this point.
_HEADER_DECORATION_CHARS = " \t\r[](){}【】-–—*■□▶▷◆◇○●◈▲▼✓✔•‣▪:：·|~="

# Strips a leading list-numbering prefix ("2. 우대사항", "3) 우대사항") before
# header matching, since digits/periods aren't decoration characters that
# _HEADER_DECORATION_CHARS.strip() would remove from the line.
_HEADER_NUMBERING_PATTERN = re.compile(r"^\s*(?:\d+[.)]|[①-⑳])\s*")

# Separator between a header keyword and inline content on the same line
# ("우대사항 : Docker, AWS 경험", "우대사항 - Docker, AWS 경험"). Requiring one of
# these right after the header keyword (rather than accepting any trailing
# text) is what keeps a sentence like "우대사항이 있으신 분은..." from being
# misread as a header — there's no separator immediately after "우대사항" there.
_INLINE_HEADER_SEPARATOR_PATTERN = re.compile(r"\s*[:：\-–—・·∙]\s*")

# A bullet-led line ("- 개발 환경: Python, Django") inside some section is a
# labelled *item* of that section, not the start of a new one — it contributes
# its inline content to the matched label, but the lines after it stay with the
# section that was already open.
_BULLET_LEAD_PATTERN = re.compile(r"^\s*[-*•·▪‣◦]\s+")

# A line that is entirely wrapped in brackets ("[지원서 작성 Tip - 반드시
# 작성해주세요!]", "【유의사항】") but didn't match any known section/stop
# keyword above *and* mentions a note/tip-style keyword is, in practice, a
# boilerplate annotation rather than real section content — postings use
# this bracket convention to visually set apart notes, tips, and
# disclaimers. Treated as an implicit stop marker so it closes whatever
# tracked section is currently open instead of having its content (and
# everything after it, until the next recognized header) silently absorbed
# into that section, the way it otherwise would with no boundary. Checked
# against the raw line, before decoration-char stripping would remove the
# brackets themselves.
#
# Bracket lines *without* a note/tip keyword are deliberately left alone
# (not treated as a boundary) because postings just as commonly use the
# same bracket convention for category sub-headings *within* a section
# ("[플랫폼 개발]" inside 주요업무, followed by more bullets of that same
# section) — treating every bracket line as a stop would close the section
# immediately and drop everything after it.
# text_formatter.render_bulleted_html() already renders such a line as an
# <h4> sub-heading, so leaving it as ordinary section content is what the
# rest of the app expects.
_BRACKET_LINE_PATTERN = re.compile(r"^[\[【].*[\]】]$")
_BRACKET_NOTE_KEYWORDS_PATTERN = re.compile(r"tip|유의|안내|참고|주의|필독|note", re.IGNORECASE)

# 직무 추측 키워드는 app/enums.py 의 POSITION 멤버 meta["terms"] 에서 온다.
# POSITION 은 더 구체적인 라벨(풀스택)이 일반 라벨(백엔드/프론트엔드)보다 먼저
# 오도록 정렬돼 있어 그대로 순회하면 된다.
_POSITION_TERMS: list[tuple[str, tuple[str, ...]]] = [
    (m.code, m.meta.get("terms", ())) for m in POSITION if m.meta.get("terms")
]

_BRACKET_TITLE_PATTERN = re.compile(r"^\[(?P<company>[^\]]{1,50})\]\s*(?P<rest>.+)$")
# Excludes common trailing punctuation from the name capture so e.g.
# "(주)ABC," or "(주)ABC)" doesn't sweep the punctuation into the guessed name.
# Bounded (not "+") so a long run of non-delimiter chars with no "주식회사"
# can't drive O(n^2) backtracking on a pathological line.
_COMPANY_NAME_CHARS = r"[^\s,.)\]}:：]{1,40}"
_COMPANY_PATTERN = re.compile(
    rf"\(주\)\s?{_COMPANY_NAME_CHARS}|㈜\s?{_COMPANY_NAME_CHARS}"
    rf"|주식회사\s?{_COMPANY_NAME_CHARS}|{_COMPANY_NAME_CHARS}\s?주식회사"
)
_COMPANY_TRAILING_PARTICLE = re.compile(r"(?:에서는|에서|에서의|으로|의|은|는)$")
_COMPANY_LABEL_PATTERN = re.compile(r"(?:회사명|기업명|회사\s*이름)\s*[:：]\s*(?P<value>[^\n]{1,50})")
# "[정규직] 백엔드 개발자" 처럼 대괄호가 회사명이 아니라 공고 태그인 경우.
_BRACKET_TAG_PATTERN = re.compile(
    r"^(?:정규직|계약직|인턴|신입|경력|신입\s*[/·]\s*경력|경력\s*[/·]\s*신입|급구|채용|모집|마감\s*임박|재택|원격|D-\d+)$"
)
# Job boards like Wanted often lead with a bullet-separated metadata line
# ("회사명∙지역∙경력조건") instead of a "[회사명] 직무명" bracket line. The
# negated classes exclude "\n" (defense-in-depth against a multi-line blob
# reaching here) and separators are [ \t]* rather than \s* so the match can
# never span a line.
_METADATA_LINE_PATTERN = re.compile(
    r"^(?P<company>[^∙·•\n]{1,50}?)[ \t]*[∙·•][ \t]*[^∙·•\n]{1,30}?[ \t]*[∙·•][ \t]*경력"
)

# 경력 범위/하한 정규식은 app/services/experience.py 가 단일 소스 (matcher 와 공유).
# 1~2자리 상한으로 "2020-2023년"(설립연도) 같은 4자리 연도 범위를 배제한다.
_EXPERIENCE_RANGE_PATTERN = EXPERIENCE_RANGE_RE
_EXPERIENCE_MIN_PATTERN = EXPERIENCE_MIN_RE

_ADDRESS_LABEL_PATTERN = re.compile(r"(?:회사\s*)?(?:주소|근무지|위치)\s*[:：]\s*(?P<value>.+)")
_SIDO_NAMES = "|".join(re.escape(code) for code in REGION.codes())
# Every quantifier is bounded and inter-token whitespace is [ \t]* (not \s*)
# so this can't backtrack catastrophically on a long pathological line or
# span a newline.
_ADDRESS_PATTERN = re.compile(
    rf"(?:{_SIDO_NAMES})(?:특별시|광역시|특별자치시|특별자치도|도)?[ \t]*"
    r"[가-힣]{1,12}(?:시|군|구)[ \t]*(?:[가-힣]{1,12}(?:시|군|구)[ \t]*)?"
    r"[가-힣0-9.\-]{1,40}(?:로|길)[ \t]*[0-9\-]{1,12}(?:[ \t]*,?[ \t]*[0-9]{1,4}층)?(?:[ \t]*\([가-힣0-9]{1,20}\))?"
)


def normalize_newlines(text: str) -> str:
    """Collapse CRLF/CR line endings to LF.

    Native <textarea> form submissions round-trip through CRLF regardless of
    what the DOM's .value reports, so raw_text can pick up "\\r\\n" on every
    edit save even though it was "\\n"-only right after creation. Section
    header detection in _find_header_lines/_split_sections works on whole
    lines and silently fails to match when a stray "\\r" survives, so this
    must run before that text is parsed or stored.
    """
    return text.replace("\r\n", "\n").replace("\r", "\n")


@dataclass
class ParsedJobPosting:
    required_skills: list[str]
    preferred_skills: list[str]
    main_tasks_text: str
    required_text: str
    preferred_text: str
    sections_detected: bool
    benefits_text: str = ""
    process_text: str = ""


@dataclass
class GuessedFields:
    """Best-effort guesses for form fields, derived from pasted posting text.

    Empty string means "couldn't guess" — the user fills that field in manually,
    same as today.
    """

    title: str
    company: str
    position: str
    experience_level: str
    address: str
    employment_type: str = ""
    remote_policy: str = ""
    deadline: str = ""
    salary_text: str = ""


def _find_header_lines(lines: list[str]) -> list[tuple[int, str, str, bool]]:
    """Return (line_index, label, inline_content, item_only) for every header line.

    `item_only` marks a bullet-led inline header ("- 개발 환경: Python") — see
    `_BULLET_LEAD_PATTERN`.

    Matching is restricted to whole lines (after stripping bullet/bracket
    decoration and any list-numbering prefix) rather than scanning the raw
    text for the keyword anywhere. That's what keeps a stray "복지" inside
    "복지카드" or a real sentence like "...성장하는 복지 끝판왕 기업" from being
    misread as a header, and keeps a header word at the end of one line
    (e.g. "...서비스 운영 지원") from bridging across the newline into an
    unrelated header on the next line ("자격요건") the way a plain text-wide
    regex search would.

    A line doesn't have to be *only* the header, though: "우대사항 : Docker,
    AWS 경험" is recognized too, with "Docker, AWS 경험" returned as
    inline_content to fold into that section's body. The colon/dash right
    after the header keyword is what makes this safe — without a separator
    there, trailing text is prose (e.g. "우대사항이 있으신 분은...") and the
    line is left alone.
    """
    headers: list[tuple[int, str, str, bool]] = []
    for i, line in enumerate(lines):
        stripped_line = line.strip()
        body = stripped_line.strip(_HEADER_DECORATION_CHARS)
        if not body:
            continue
        body = _HEADER_NUMBERING_PATTERN.sub("", body, count=1)
        if not body:
            continue
        match = _HEADER_PATTERN.fullmatch(body)
        if match:
            headers.append((i, match.lastgroup, "", False))
            continue
        match = _HEADER_PATTERN.match(body)
        if match:
            sep_match = _INLINE_HEADER_SEPARATOR_PATTERN.match(body, match.end())
            if sep_match:
                inline = body[sep_match.end():].strip()
                item_only = bool(inline) and bool(_BULLET_LEAD_PATTERN.match(line))
                headers.append((i, match.lastgroup, inline, item_only))
            continue
        if _BRACKET_LINE_PATTERN.fullmatch(stripped_line) and _BRACKET_NOTE_KEYWORDS_PATTERN.search(body):
            headers.append((i, "stop", "", False))
    return headers


def _split_sections(text: str) -> tuple[dict[str, str], bool]:
    """Split raw text into labeled sections based on section header lines.

    Text before the first header is usually a title/intro blurb and is dropped —
    unless no required/tech-stack header was recognized at all, in which case it
    becomes the required section (most postings lead with must-haves, and a lone
    "[유의사항]" or "복지" header at the bottom must not make the parser throw the
    whole body away). The second return value is False when no real section
    header (anything but a stop marker) was recognized.
    """
    lines = text.splitlines()
    headers = _find_header_lines(lines)

    parts: dict[str, list[str]] = {label: [] for label in _SECTION_LABELS}
    prefix: list[str] = lines[: headers[0][0]] if headers else lines
    current: str | None = None  # section the following lines belong to
    opened = False  # has any real section header started yet?
    for i, (line_no, label, inline, item_only) in enumerate(headers):
        end = headers[i + 1][0] if i + 1 < len(headers) else len(lines)
        following = lines[line_no + 1:end]
        if label == "stop":
            current = None
            opened = True
            continue
        if not item_only:
            current = label
            opened = True
            parts[label].append("\n".join([inline, *following] if inline else following))
            continue
        # Bullet item ("- 개발 환경: Python"): only its inline content moves.
        parts[label].append(inline)
        if current is not None:
            parts[current].append("\n".join(following))
        elif not opened:
            prefix.extend(following)

    detected = any(label != "stop" for _, label, _, _ in headers)
    has_required = any(label in ("required", "tech_stack") and not item_only for _, label, _, item_only in headers)
    if not has_required:
        parts["required"].insert(0, "\n".join(prefix))

    sections = {label: "\n".join(chunk for chunk in chunks if chunk) for label, chunks in parts.items()}
    return sections, detected


def apply_parsed_sections(job, parsed: ParsedJobPosting) -> None:
    """Write a ParsedJobPosting's section fields onto a JobPosting-like object.

    Shared by `jobs.py` (create/edit) and `db.py::_reparse_all_job_postings` so
    both keep the exact same set of fields in step with the parser output —
    the backfill previously refreshed the section *text* but left
    required_skills/preferred_skills stale.
    """
    job.main_tasks = parsed.main_tasks_text
    job.required_text = parsed.required_text
    job.preferred_text = parsed.preferred_text
    job.required_skills = parsed.required_skills
    job.preferred_skills = parsed.preferred_skills
    job.sections_detected = parsed.sections_detected
    job.benefits_text = parsed.benefits_text
    job.process_text = parsed.process_text


def parse_job_posting(raw_text: str) -> ParsedJobPosting:
    raw_text = (raw_text or "")[:MAX_RAW_TEXT_CHARS]
    sections, sections_detected = _split_sections(raw_text)
    required_text = sections["required"]
    preferred_text = sections["preferred"]
    tech_stack_text = sections["tech_stack"]
    required_skills = extract_skill_names(required_text + "\n" + tech_stack_text)
    preferred_skills = extract_skill_names(preferred_text)
    # A skill mentioned in both sections counts as required (the stronger claim).
    preferred_skills = [s for s in preferred_skills if s not in required_skills]
    # 주요업무에만 나온 스킬("Kotlin·Spring 기반 API 개발")도 쓰는 기술이라 매칭에 넣되,
    # 자격요건으로 명시된 건 아니므로 우대 수준으로 센다.
    preferred_skills += [
        s for s in extract_skill_names(sections["main_tasks"])
        if s not in required_skills and s not in preferred_skills
    ]
    return ParsedJobPosting(
        required_skills=required_skills,
        preferred_skills=preferred_skills,
        main_tasks_text=sections["main_tasks"].strip(),
        required_text=required_text.strip(),
        preferred_text=preferred_text.strip(),
        sections_detected=sections_detected,
        benefits_text=sections["benefits"].strip(),
        process_text=sections["process"].strip(),
    )


_TITLE_SCAN_LINES = 5


def _guess_title_and_company(raw_text: str) -> tuple[str, str]:
    non_empty_lines = [line.strip() for line in raw_text.splitlines() if line.strip()]
    if not non_empty_lines:
        return "", ""
    # Job boards often lead with a metadata line ("회사명∙지역∙경력조건") before
    # the actual "[회사명] 직무명" line, so scan a few lines for a bracket tag
    # instead of assuming it's always the very first line.
    for line in non_empty_lines[:_TITLE_SCAN_LINES]:
        bracket_match = _BRACKET_TITLE_PATTERN.match(line)
        if bracket_match:
            company = bracket_match.group("company").strip()
            title = bracket_match.group("rest").strip()[:200]
            if _BRACKET_TAG_PATTERN.match(company):
                return title, ""  # 회사명은 본문에서 따로 찾는다
            return title, company
    # No bracket line — fall back to a "회사명∙지역∙경력..." metadata line, using
    # the next non-empty line (not the metadata line itself) as the title.
    for i, line in enumerate(non_empty_lines[:_TITLE_SCAN_LINES]):
        meta_match = _METADATA_LINE_PATTERN.match(line)
        if meta_match:
            company = meta_match.group("company").strip()[:50]
            title = non_empty_lines[i + 1][:200] if i + 1 < len(non_empty_lines) else ""
            return title, company
    return non_empty_lines[0][:200], ""


def _guess_company(raw_text: str) -> str:
    label_match = _COMPANY_LABEL_PATTERN.search(raw_text)
    if label_match:
        return label_match.group("value").strip()[:50]
    match = _COMPANY_PATTERN.search(raw_text)
    if not match:
        return ""
    company = match.group(0).strip()
    if company.startswith("주식회사"):
        # 접두형은 이름 뒤 조사까지 잡힌다 ("주식회사 카카오에서 채용합니다").
        company = _COMPANY_TRAILING_PARTICLE.sub("", company)
    return company


def _guess_position(title: str, raw_text: str) -> str:
    """제목·본문에서 직무를 추측해 POSITION 코드를 돌려준다 (없으면 "")."""
    for code, terms in _POSITION_TERMS:
        if any(term_pattern(term).search(title) for term in terms):
            return code
    for code, terms in _POSITION_TERMS:
        if any(term_pattern(term).search(raw_text) for term in terms):
            return code
    return ""


def guess_position_code(title: str, raw_text: str = "") -> str:
    """제목·본문에서 POSITION 코드를 추측한다 (없으면 ""). 공개 래퍼 —
    이력서 target_position 백필 등 파서 밖에서도 재사용한다."""
    return _guess_position(title, raw_text)


def _experience_code_for_range(lo: int, hi: int) -> str:
    """(lo, hi) 가 표준 버킷의 경계와 정확히 일치하면 그 코드를, 아니면 "lo~hi년"
    자유 문자열을 돌려준다 (사용자가 공고에 적힌 정확한 수치를 보도록)."""
    for member in EXPERIENCE_LEVEL:
        if member.meta.get("min_years") == lo and member.meta.get("max_years") == hi:
            return member.code
    return f"{lo}~{hi}년"


# 경력 조건 자체를 열어둔 표현. 맨 "무관"은 "학력 무관"·"전공 무관"에도 붙으므로
# 경력/연차와 함께 쓰였거나 "신입/경력" 병기인 경우만 본다.
_EXPERIENCE_OPEN_PATTERN = re.compile(
    r"(?:경력|연차)\s*(?:은|:|：)?\s*무관|신입\s*[/·,및]\s*경력|경력\s*[/·,및]\s*신입"
)
# 신입 "채용"을 뜻하는 표현만 — "신입 온보딩 프로그램" 같은 언급은 제외한다.
_EXPERIENCE_ENTRY_PATTERN = re.compile(
    r"신입\s*(?:사원|채용|모집|공채|지원\s*가능|가능|환영|도\s*지원|개발자|엔지니어)|경력\s*[:：]?\s*신입"
)


def _guess_experience_level(raw_text: str) -> str:
    # 구체적인 수치가 가장 강한 신호 — 본문 어딘가의 "신입"/"무관" 언급보다 우선한다.
    range_match = _EXPERIENCE_RANGE_PATTERN.search(raw_text)
    if range_match:
        return _experience_code_for_range(int(range_match.group(1)), int(range_match.group(2)))
    min_match = _EXPERIENCE_MIN_PATTERN.search(raw_text)
    if min_match:
        n = int(min_match.group(1))
        return "y10p" if n >= 10 else f"{n}년 이상"
    if _EXPERIENCE_OPEN_PATTERN.search(raw_text):
        return "any"
    if _EXPERIENCE_ENTRY_PATTERN.search(raw_text):
        return "entry"
    return ""


def _guess_address(raw_text: str) -> str:
    for label_match in _ADDRESS_LABEL_PATTERN.finditer(raw_text):
        value = label_match.group("value").strip()
        # "이메일 주소: hr@x.com" / "홈페이지 주소: https://..." 는 회사 주소가 아니다.
        if "@" in value or "://" in value or value.lower().startswith("www."):
            continue
        return value[:300]
    pattern_match = _ADDRESS_PATTERN.search(raw_text)
    return pattern_match.group(0).strip()[:300] if pattern_match else ""


# 고용형태 — 더 구체적인 것부터. 아무것도 안 걸리면 "" (정규직 단정은 하지 않음).
_EMPLOYMENT_TERMS: list[tuple[str, tuple[str, ...]]] = [
    ("contract", ("계약직",)),
    ("intern", ("인턴", "인턴십", "체험형 인턴", "채용전환형")),
    ("dispatch", ("파견직", "파견")),
    ("freelance", ("프리랜서", "프리랜스", "외주")),
    ("fulltime", ("정규직",)),
]

_HYBRID_PATTERN = re.compile(r"하이브리드|주\s*\d\s*(?:일|회)\s*(?:재택|출근)|부분\s*재택|재택\s*병행")
_REMOTE_PATTERN = re.compile(r"(?:완전\s*|풀\s*)?재택(?:\s*근무)?|리모트|remote|원격\s*근무", re.IGNORECASE)

# "2025.03.31" / "2025-3-31" / "2025년 3월 31일"
_DATE_FRAGMENT = r"(\d{4})\s*(?:[.\-/]|년)\s*(\d{1,2})\s*(?:[.\-/]|월)\s*(\d{1,2})"
# 마감을 뜻하는 머리말. "기간" 류는 뒤에 "시작 ~ 끝" 범위가 올 수 있다.
_DEADLINE_KEYWORD = r"(?:마감일?|접수\s*마감|모집\s*마감|접수\s*기간|모집\s*기간|채용\s*기간|채용\s*종료)"
# 키워드가 날짜 앞("마감: 2025.03.31", "~ 2025.03.31") 또는 뒤("2025.03.31(월)까지").
# 원티드처럼 "마감일" 다음 줄에 날짜만 오는 형식도 받는다(머리말 줄 끝의 줄바꿈 1개).
_DEADLINE_DATE_PATTERN = re.compile(
    r"(?:" + _DEADLINE_KEYWORD + r"|~|까지)[^\n0-9]{0,8}(?:\n[ \t]*)?" + _DATE_FRAGMENT
)
_DEADLINE_DATE_AFTER_PATTERN = re.compile(
    _DATE_FRAGMENT + r"\s*일?\s*(?:\([^)\n]{0,6}\))?\s*(?:\d{1,2}:\d{2}\s*)?(?:까지|마감)"
)
# "접수기간: 2025.03.01 ~ 2025.03.31" — 시작일 뒤에 이어지는 끝 날짜. 끝 날짜는 연도를
# 생략하기도 한다("2025.03.01 ~ 03.31").
_RANGE_END_PATTERN = re.compile(
    r"\s*(?:\([^)\n]{0,6}\))?\s*(?:\d{1,2}:\d{2}\s*)?[~\-–]\s*(?:(\d{4})\s*(?:[.\-/]|년)\s*)?"
    r"(\d{1,2})\s*(?:[.\-/]|월)\s*(\d{1,2})"
)
# 연도 없는 마감일 — 오인을 막기 위해 마감 키워드가 앞에 있거나("마감 1월 15일",
# "마감일\n01.15(수)") 뒤에 "까지/마감"이 붙은 경우만("1월 15일(금)까지", "01.15(수) 마감").
_MONTH_DAY = r"(\d{1,2})\s*(?:월\s*(\d{1,2})\s*일|[./](\d{1,2})(?!\s*[./]?\s*\d))"
_DEADLINE_MONTH_DAY_PATTERN = re.compile(
    r"(?<![\d.])" + _DEADLINE_KEYWORD + r"[^\n0-9]{0,8}(?:\n[ \t]*)?" + _MONTH_DAY
)
# 뒤 키워드형은 "버전 3.5 마감" 같은 숫자 오인을 막으려고 점 표기엔 요일 괄호를 요구한다.
_DEADLINE_MONTH_DAY_AFTER_PATTERN = re.compile(
    r"(?<![\d./년])(\d{1,2})\s*(?:월\s*(\d{1,2})\s*일\s*(?:\([^)\n]{0,6}\))?|[./](\d{1,2})\s*\([^)\n]{1,6}\))"
    r"\s*(?:\d{1,2}:\d{2}\s*)?(?:까지|마감)"
)
# 기준일보다 이만큼 넘게 지난 월·일은 내년 날짜로 본다(12월에 올린 "1월 15일 마감").
_PAST_DEADLINE_GRACE_DAYS = 60
_ALWAYS_HIRING_PATTERN = re.compile(r"상시\s*채용|수시\s*채용|채용\s*시\s*(?:마감|까지)|충원\s*시\s*마감")
_SALARY_PATTERN = re.compile(
    r"(?:연봉|급여|연 소득|처우)[^\n]{0,40}?\d[\d,]*\s*(?:만원|만\s*원|억|천만원)[^\n]{0,15}"
)


# 고용형태 단어가 지원자의 이력/기회를 말할 때 — "인턴 경험 우대", "해외 파견 기회".
_EMPLOYMENT_CONTEXT_EXCLUSION = re.compile(r"\s*(?:경험|경력|이력|기회|출신|우대|수료)")
# 근무형태 단어를 부정하는 꼬리 — "재택근무 불가", "리모트 없음".
_NEGATION_TAIL = re.compile(r"\s*(?:근무\s*)?(?:불가|없음|미시행|미실시|X|x|안\s*됨|아님)")


def _has_term(raw_text: str, term: str, exclusion: re.Pattern) -> bool:
    return any(
        not exclusion.match(raw_text, match.end()) for match in term_pattern(term).finditer(raw_text)
    )


def _guess_employment_type(raw_text: str) -> str:
    for code, terms in _EMPLOYMENT_TERMS:
        if any(_has_term(raw_text, term, _EMPLOYMENT_CONTEXT_EXCLUSION) for term in terms):
            return code
    return ""


def _search_affirmed(pattern: re.Pattern, raw_text: str) -> bool:
    return any(not _NEGATION_TAIL.match(raw_text, m.end()) for m in pattern.finditer(raw_text))


def _guess_remote_policy(raw_text: str) -> str:
    if _search_affirmed(_HYBRID_PATTERN, raw_text):
        return "hybrid"
    if _search_affirmed(_REMOTE_PATTERN, raw_text):
        return "remote"
    return ""


def _safe_date(year: int, month: int, day: int) -> date | None:
    try:
        return date(year, month, day)
    except ValueError:  # "2025.02.30" 같은 존재하지 않는 날짜
        return None


def _range_end(raw_text: str, pos: int, start: date) -> date | None:
    """`pos` 에서 "~ 끝 날짜" 가 이어지면 그 끝 날짜(연도 생략 시 시작일의 연도)."""
    match = _RANGE_END_PATTERN.match(raw_text, pos)
    if not match:
        return None
    year = int(match.group(1)) if match.group(1) else start.year
    end = _safe_date(year, int(match.group(2)), int(match.group(3)))
    return end if end and end >= start else None


def _month_day_date(match: re.Match, today: date) -> date | None:
    month = int(match.group(1))
    day = int(match.group(2) or match.group(3))
    found = _safe_date(today.year, month, day)
    if found and (today - found).days > _PAST_DEADLINE_GRACE_DAYS:
        found = _safe_date(today.year + 1, month, day)
    return found


def _guess_deadline(raw_text: str, today: date | None = None) -> str:
    """마감일을 ISO 문자열로, 상시 채용이면 "상시", 못 찾으면 "".

    `today` 는 연도 없는 날짜("1월 15일 마감")의 연도를 정하는 기준일 — 공고를
    등록한 날. 생략하면 오늘(로컬)."""
    # 확정된 마감일이 있으면 그것이 우선 — "마감: 2025.03.31 (우수 인재 채용 시 마감)"
    # 의 단서 문구 때문에 "상시"로 덮어쓰지 않는다.
    for pattern in (_DEADLINE_DATE_PATTERN, _DEADLINE_DATE_AFTER_PATTERN):
        for match in pattern.finditer(raw_text):
            found = _safe_date(*(int(g) for g in match.groups()))
            if found:
                return (_range_end(raw_text, match.end(), found) or found).isoformat()
    today = today or today_local()
    for pattern in (_DEADLINE_MONTH_DAY_PATTERN, _DEADLINE_MONTH_DAY_AFTER_PATTERN):
        for match in pattern.finditer(raw_text):
            found = _month_day_date(match, today)
            if found:
                return (_range_end(raw_text, match.end(), found) or found).isoformat()
    if _ALWAYS_HIRING_PATTERN.search(raw_text):
        return "상시"
    return ""


def _guess_salary(raw_text: str) -> str:
    match = _SALARY_PATTERN.search(raw_text)
    return match.group(0).strip()[:200] if match else ""


_SOURCE_SITE_DOMAINS: list[tuple[str, str]] = [
    ("saramin.co.kr", "사람인"),
    ("jobkorea.co.kr", "잡코리아"),
    ("wanted.co.kr", "원티드"),
    ("programmers.co.kr", "프로그래머스"),
    ("jobplanet.co.kr", "잡플래닛"),
    ("incruit.com", "인크루트"),
    ("rocketpunch.com", "로켓펀치"),
    ("linkedin.com", "LinkedIn"),
    ("catch.co.kr", "캐치"),
]


def guess_source_site(url: str) -> str:
    """Guess the job board name from a posting URL's domain.

    Falls back to the bare domain when it isn't a recognized Korean job
    board, so the field isn't just blank for e.g. a company's own careers
    page — still better than nothing, and the user can edit it either way.
    """
    if not url:
        return ""
    # urlparse() puts the whole string into .path (not .netloc) when there's
    # no scheme, which is the common case for pasted URLs like
    # "wanted.co.kr/wd/123" — prepend "//" so it's parsed as authority+path.
    if "://" not in url:
        url = "//" + url
    host = urlparse(url).netloc.lower().removeprefix("www.")
    if not host:
        return ""
    for domain, label in _SOURCE_SITE_DOMAINS:
        if host == domain or host.endswith("." + domain):
            return label
    return host


def guess_posting_fields(raw_text: str, *, today: date | None = None) -> GuessedFields:
    """Best-effort guesses for title/company/position/experience_level/address from raw_text.

    Rule-based only (no external AI API), matching this project's skill
    extraction approach. Callers should treat every field as a suggestion the
    user can still edit before saving. `today` 는 연도 없는 마감일의 기준일
    (기존 공고를 다시 분석할 때는 등록일).
    """
    raw_text = (raw_text or "")[:MAX_RAW_TEXT_CHARS]
    title, company = _guess_title_and_company(raw_text)
    if not company:
        company = _guess_company(raw_text)
    position = _guess_position(title, raw_text)
    experience_level = _guess_experience_level(raw_text)
    address = _guess_address(raw_text)
    return GuessedFields(
        title=title,
        company=company,
        position=position,
        experience_level=experience_level,
        address=address,
        employment_type=_guess_employment_type(raw_text),
        remote_policy=_guess_remote_policy(raw_text),
        deadline=_guess_deadline(raw_text, today),
        salary_text=_guess_salary(raw_text),
    )
