"""채용공고 중복 감지 — 정규화 규칙, 판정, 등록 확인 흐름, 상세 안내."""

import pytest

from app.models import JobPosting
from app.services.duplicate_detector import canonical_url, find_duplicates, normalize_company

POSTING = (
    "[주요업무]\n- 결제 시스템 백엔드 API 설계 및 개발\n- 정산 배치 운영\n"
    "[자격요건]\n- Kotlin, Spring 기반 서버 개발 경험 3년 이상\n- MySQL 운영 경험\n"
    "[우대사항]\n- Kafka 기반 이벤트 처리 경험\n- 대용량 트래픽 경험"
)


class _Job:
    def __init__(self, id, title="공고", company="", url="", raw_text=""):
        self.id, self.title, self.company, self.url, self.raw_text = id, title, company, url, raw_text


# --- 정규화 -------------------------------------------------------------------

@pytest.mark.parametrize(
    "a, b",
    [
        # 사람인: 검색에서 들어온 relay URL 과 모바일 URL 은 rec_idx 가 같으면 같은 공고
        (
            "https://www.saramin.co.kr/zf_user/jobs/relay/view?isMypage=no&rec_idx=54801420"
            "&recommend_ids=abc&search_uuid=1#seq=0",
            "https://m.saramin.co.kr/job-search/view?rec_idx=54801420",
        ),
        ("https://www.wanted.co.kr/wd/351339?utm_source=x", "wanted.co.kr/wd/351339/"),
        ("https://www.jobkorea.co.kr/Recruit/GI_Read/456?Oem_Code=C1", "https://m.jobkorea.co.kr/recruit/gi_read/456"),
        (
            "https://www.linkedin.com/jobs/view/backend-engineer-at-x-3999/",
            "https://www.linkedin.com/jobs/search/?currentJobId=3999&keywords=a",
        ),
        ("https://careers.example.com/jobs/42?utm_source=x&ref=mail", "https://careers.example.com/jobs/42"),
    ],
)
def test_canonical_url_same_posting(a, b):
    assert canonical_url(a) == canonical_url(b) != ""


@pytest.mark.parametrize(
    "a, b",
    [
        ("https://www.wanted.co.kr/wd/1", "https://www.wanted.co.kr/wd/2"),
        ("https://jumpit.saramin.co.kr/position/5", "https://www.saramin.co.kr/x?rec_idx=5"),
        ("https://careers.example.com/jobs?job_id=1", "https://careers.example.com/jobs?job_id=2"),
    ],
)
def test_canonical_url_different_postings(a, b):
    assert canonical_url(a) != canonical_url(b)


def test_canonical_url_blank():
    assert canonical_url("") == ""
    assert canonical_url("   ") == ""


def test_normalize_company_ignores_corporate_suffixes():
    names = ["(주)티오더", "주식회사 티오더", "㈜티오더", "티오더 Co., Ltd.", "티오더"]
    assert {normalize_company(n) for n in names} == {"티오더"}
    assert normalize_company("티오더") != normalize_company("티오")


# --- 판정 ---------------------------------------------------------------------

def test_same_url_is_duplicate():
    existing = _Job(1, url="https://www.wanted.co.kr/wd/100")
    found = find_duplicates(
        title="다른 제목", company="", url="https://wanted.co.kr/wd/100?utm_source=a", raw_text="x", jobs=[existing],
    )
    assert [(m.job.id, m.reason) for m in found] == [(1, "same_url")]


def test_near_identical_text_is_duplicate_without_url():
    existing = _Job(1, title="백엔드 개발자", raw_text=POSTING)
    pasted = "  " + POSTING.replace("\n", "\n\n") + "\n지원하기"  # 붙여넣기 공백 차이 + 꼬리
    found = find_duplicates(title="서버 개발자", company="", url="", raw_text=pasted, jobs=[existing])
    assert [m.reason for m in found] == ["same_text"]


def test_same_company_similar_title_is_flagged():
    existing = _Job(1, title="[티오더] 데이터 엔지니어 (경력)", company="(주)티오더", raw_text="본문 A")
    found = find_duplicates(
        title="데이터 엔지니어 채용", company="티오더", url="", raw_text="전혀 다른 본문 B", jobs=[existing],
    )
    assert [m.reason for m in found] == ["similar"]


def test_same_company_different_role_is_not_flagged():
    existing = _Job(1, title="데이터 엔지니어", company="티오더", raw_text="데이터 파이프라인 구축")
    found = find_duplicates(
        title="프론트엔드 개발자", company="티오더", url="", raw_text="React 화면 개발", jobs=[existing],
    )
    assert found == []


def test_different_company_similar_title_is_not_flagged():
    existing = _Job(1, title="데이터 엔지니어", company="바로팜", raw_text="A")
    found = find_duplicates(title="데이터 엔지니어", company="아정당", url="", raw_text="B", jobs=[existing])
    assert found == []


def test_exclude_self_and_order_strongest_first():
    url = "https://www.wanted.co.kr/wd/7"
    jobs = [
        _Job(1, title="백엔드", company="토스", raw_text=POSTING),
        _Job(2, url=url),
        _Job(3, title="self", url=url, raw_text=POSTING),
    ]
    found = find_duplicates(title="백엔드", company="토스", url=url, raw_text=POSTING, jobs=jobs, exclude_id=3)
    assert [(m.job.id, m.reason) for m in found] == [(2, "same_url"), (1, "same_text")]


# --- 등록 흐름 ----------------------------------------------------------------

def _form(**overrides):
    data = {
        "title": "결제 서버 개발자", "company": "(주)토스페이먼츠", "position": "backend",
        "url": "https://www.wanted.co.kr/wd/555", "raw_text": POSTING,
    }
    data.update(overrides)
    return data


def test_create_duplicate_asks_confirmation_and_keeps_input(client, db_session, job_factory):
    existing = job_factory(title="결제 서버 개발자", company="토스페이먼츠", url="https://www.wanted.co.kr/wd/555")

    response = client.post("/jobs", data=_form(url="https://www.wanted.co.kr/wd/555?utm_source=x"))
    assert response.status_code == 409
    assert "이미 등록한 공고와 같아 보여 저장하지 않았습니다" in response.text
    assert f'href="/jobs/{existing.id}"' in response.text
    assert "같은 공고 URL" in response.text
    assert 'name="confirm_duplicate" value="1"' in response.text
    assert 'value="(주)토스페이먼츠"' in response.text  # 입력값 유지
    assert db_session.query(JobPosting).count() == 1


def test_create_duplicate_confirmed_saves(client, db_session, job_factory):
    job_factory(url="https://www.wanted.co.kr/wd/555")
    response = client.post("/jobs", data=_form(confirm_duplicate="1"), follow_redirects=False)
    assert response.status_code == 303
    assert db_session.query(JobPosting).count() == 2


def test_create_non_duplicate_saves_directly(client, db_session, job_factory):
    job_factory(title="데이터 엔지니어", company="바로팜", url="https://www.wanted.co.kr/wd/1")
    response = client.post("/jobs", data=_form(), follow_redirects=False)
    assert response.status_code == 303
    assert db_session.query(JobPosting).count() == 2


def test_validation_errors_take_priority_over_duplicate_check(client, job_factory):
    job_factory(url="https://www.wanted.co.kr/wd/555")
    response = client.post("/jobs", data=_form(title=""))
    assert response.status_code == 422
    assert "그래도 저장" not in response.text


# --- 공고 상세 안내 -----------------------------------------------------------

def test_job_detail_lists_duplicates(client, job_factory):
    a = job_factory(title="결제 서버 개발자", url="https://www.wanted.co.kr/wd/9")
    b = job_factory(title="결제 서버 개발자 (재게시)", url="https://wanted.co.kr/wd/9/")
    text = client.get(f"/jobs/{a.id}").text
    assert "같은 공고로 보이는 항목이 1개 더 있습니다" in text
    assert f'href="/jobs/{b.id}"' in text


def test_job_detail_without_duplicates_has_no_notice(client, job_factory):
    job = job_factory(url="https://www.wanted.co.kr/wd/1")
    job_factory(title="프론트엔드", company="다른회사", url="https://www.wanted.co.kr/wd/2", raw_text="React")
    assert "같은 공고로 보이는" not in client.get(f"/jobs/{job.id}").text
