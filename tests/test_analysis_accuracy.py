"""분석 정확도 회귀 테스트 — 2026-12 전체 검토에서 재현된 오동작을 고정한다.

각 케이스의 주석이 고치기 전 동작이다.
"""

import pytest

from app.services.dates import is_iso_date
from app.services.experience import parse_experience_bounds
from app.services.job_parser import guess_posting_fields, parse_job_posting
from app.services.matcher import skill_ranking
from app.services.profile_exporter import guess_total_years
from app.services.skill_extractor import extract_skill_names
from app.services.text_utils import QUANT_PATTERN

# --- 이력서 총 경력 추측 ---------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2023년 3월 입사", None),  # 23
        ("2019년 졸업, 경력 3년", 3),  # 19
        ("23년 3월 ~ 현재", None),  # 23
        ("3년제 대학 졸업", None),
        ("백엔드 5년차 개발자", 5),
        ("총 경력: 7년", 7),
        ("2년간 결제 시스템 운영", 2),
    ],
)
def test_guess_total_years(text, expected):
    assert guess_total_years(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("신입 백엔드 개발자 지원합니다", 0),
        ("[경력]\n없음 (신입)", 0),
        ("경력: 없음", 0),
        ("2026년 2월 졸업 예정", 0),
        ("신입으로 입사해 성장하고 싶습니다", 0),
        # 남을 가리키는 '신입' 은 단서가 아니다
        ("신입 개발자들의 온보딩을 맡았습니다", None),
        ("팀장으로 신입 교육 담당", None),
        # 연차 표현이 있으면 그쪽이 먼저
        ("A사 5년 근무, 신입 개발자 멘토링 담당", 5),
        ("개발자 이력서", None),
    ],
)
def test_guess_total_years_recognizes_newcomers(text, expected):
    # 0(신입)과 None(미상)은 다르다 — 미상이면 경력 적합도 축이 빠진다.
    assert guess_total_years(text) == expected


# --- 공고 경력 조건 --------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("백엔드 개발자\n경력 5년 이상\n학력 무관", "5년 이상"),  # any
        ("경력 5년 이상, 신입 온보딩 프로그램 운영", "5년 이상"),  # entry
        ("접수 기간: 2025년~2026년", ""),  # y10p
        ("설립 15년 이상 된 기업입니다", ""),  # y10p
        ("경력3~5년", "y3_5"),  # "" (\b 가 한글 뒤에서 실패)
        ("신입/경력 모두 지원 가능", "any"),  # entry
        ("학력 무관", ""),  # any
        ("신입 개발자를 채용합니다.", "entry"),
        ("경력 무관, 누구나 지원 가능합니다.", "any"),
    ],
)
def test_guess_experience_level(text, expected):
    assert guess_posting_fields(text).experience_level == expected


def test_experience_bounds_ignore_year_digits():
    assert parse_experience_bounds("2025년~") is None
    assert parse_experience_bounds("경력3~5년") == (3, 5)


# --- 스킬 추출 -------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Vue3, Java8, Python3", {"Vue", "Java", "Python"}),  # []
        ("C++17 개발", {"C++"}),  # {"C"}
        ("C# 개발", {"C#"}),  # {"C#", "C"}
        ("시리즈 C 투자 유치", set()),  # {"C"}
        ("A/B/C 테스트 설계", set()),  # {"C"}
        ("C, C++ 개발", {"C", "C++"}),
        ("쿠버네티스에서는 파이썬으로도 자바와의 연동", {"Kubernetes", "Python", "Java"}),  # []
        ("Node.js 백엔드", {"Node.js"}),  # + JavaScript
        ("Vue.js 와 React.js", {"Vue", "React"}),  # + JavaScript
        ("Node.js 와 node.js", {"Node.js"}),
        ("Pull Requests 리뷰 문화", set()),  # {"Requests"}
        ("Requests 로 크롤링", {"Requests"}),
        ("안드로이드 커스텀 뷰 구현", set()),  # {"Vue"}
        ("Kubernetes node 관리", {"Kubernetes"}),  # + Node.js
        ("Go/No-Go 판단", set()),  # {"Go"}
        ("IT 거버넌스 체계", set()),  # {"데이터 거버넌스"}
    ],
)
def test_extract_skills(text, expected):
    assert set(extract_skill_names(text)) == expected


# --- 섹션 분리 -------------------------------------------------------------


def test_lone_note_header_keeps_body_as_required():
    # 본문 끝 "[유의사항]" 하나만 헤더로 잡혀 나머지가 통째로 버려졌다.
    parsed = parse_job_posting("Python, Django 개발 경험\nAWS 운영 경험\n[유의사항]\n허위 기재 시 취소")
    assert parsed.required_skills == ["Python", "Django", "AWS"]
    assert parsed.sections_detected is False  # 실제 섹션 헤더는 없었다


def test_benefits_only_header_keeps_body_as_required():
    parsed = parse_job_posting("Python, Django, AWS 3년 이상\n복지\n- 식대 지원")
    assert set(parsed.required_skills) == {"Python", "Django", "AWS"}


def test_intro_is_still_dropped_when_required_header_exists():
    parsed = parse_job_posting("회사 소개: Kafka 기반 플랫폼\n자격요건\n- Python\n우대사항\n- AWS")
    assert parsed.required_skills == ["Python"]


def test_wanted_style_tech_stack_header_with_middle_dot():
    # "기술스택 ・ 툴" 이 헤더로 인식되지 않아 아래 스킬이 복지 섹션에 흡수됐다.
    parsed = parse_job_posting("주요업무\n- API 개발\n기술스택 ・ 툴\nPython, Kafka\n혜택 및 복지\n- 식대")
    assert set(parsed.required_skills) == {"Python", "Kafka"}


def test_bullet_inline_header_does_not_steal_following_lines():
    parsed = parse_job_posting(
        "주요업무\n- 개발 환경: Python, Django\n- 결제 API 설계\n- Redis 캐시 운영\n자격요건\n- Java 경험"
    )
    assert "결제 API 설계" in parsed.main_tasks_text
    assert "Redis 캐시 운영" in parsed.main_tasks_text
    assert {"Python", "Django", "Java"} <= set(parsed.required_skills)
    assert "Redis" not in parsed.required_skills


# --- 추측 필드 -------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("마감일: 2025년 3월 31일", "2025-03-31"),  # ""
        ("2025.03.31(월)까지 접수", "2025-03-31"),  # ""
        ("마감: 2025.03.31 (우수 인재 채용 시 마감)", "2025-03-31"),  # "상시"
        ("마감: 2025.02.30", ""),  # "2025-02-30"
        ("상시 채용", "상시"),
    ],
)
def test_guess_deadline(text, expected):
    assert guess_posting_fields(text).deadline == expected


def test_remote_negation_and_employment_context():
    assert guess_posting_fields("재택근무 불가, 판교 출근").remote_policy == ""  # remote
    assert guess_posting_fields("주 2회 재택 근무").remote_policy == "hybrid"
    assert guess_posting_fields("정규직\n인턴 경험 우대").employment_type == "fulltime"  # intern
    assert guess_posting_fields("해외 파견 기회 제공").employment_type == ""  # dispatch
    assert guess_posting_fields("채용전환형 인턴 모집").employment_type == "intern"


def test_company_and_address_guesses():
    assert guess_posting_fields("[정규직] 백엔드 개발자\n(주)카카오").company == "(주)카카오"  # "정규직"
    assert guess_posting_fields("회사명: 주식회사 카카오").company == "주식회사 카카오"  # "회사명: 주식회사"
    assert guess_posting_fields("주식회사 카카오에서 채용합니다").company == "주식회사 카카오"  # ""
    text = "이메일 주소: hr@x.com\n주소: 서울특별시 강남구 테헤란로 123"
    assert guess_posting_fields(text).address == "서울특별시 강남구 테헤란로 123"  # hr@x.com


# --- 기타 ------------------------------------------------------------------


def test_quant_pattern_ignores_dates():
    assert QUANT_PATTERN.findall("2019년 3월 1일 입사, 4년제 대학 졸업") == []  # 3건
    assert len(QUANT_PATTERN.findall("응답속도 30% 개선, 월 12건 처리, 5일 만에 배포")) == 3


def test_iso_date_must_exist():
    assert is_iso_date("2025-02-30") is False
    assert is_iso_date("2024-02-29") is True


def test_skill_ranking_tie_break_is_stable(make_job):
    jobs = [make_job(1, "a", ["Kafka", "AWS", "Python"], [])]
    assert [r.name for r in skill_ranking(jobs)] == ["AWS", "Kafka", "Python"]
