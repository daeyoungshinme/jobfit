"""핵심 UX: 공고 검색·정렬, 대시보드 종결 공고 필터, 공고 상세 다음 행동, 면접 일정 삭제."""

from datetime import date, timedelta

from sqlalchemy import select

from app.models import ApplicationEvent
from app.services import application_log
from app.services.dates import today_local
from app.services.job_listing import is_closed_job, normalize_sort, sort_jobs

TODAY = date(2026, 12, 8)


class _Job:
    def __init__(self, title, *, company="", deadline="", status="interest"):
        self.title, self.company, self.deadline, self.status = title, company, deadline, status


# --- job_listing (순수 함수) ---------------------------------------------------

def test_normalize_sort_falls_back_to_recent():
    assert normalize_sort("deadline") == "deadline"
    assert normalize_sort("bogus") == "recent"
    assert normalize_sort(None) == "recent"


def test_deadline_sort_puts_upcoming_first_then_open_then_past():
    jobs = [
        _Job("상시", deadline="상시"),
        _Job("지남", deadline="2026-12-01"),
        _Job("멀다", deadline="2026-12-31"),
        _Job("미기재"),
        _Job("임박", deadline="2026-12-09"),
    ]
    titles = [j.title for j in sort_jobs(jobs, "deadline", today=TODAY)]
    assert titles == ["임박", "멀다", "상시", "미기재", "지남"]


def test_company_sort_is_case_insensitive_and_puts_blank_last():
    jobs = [_Job("a"), _Job("b", company="토스"), _Job("c", company="apple"), _Job("d", company="Banana")]
    assert [j.title for j in sort_jobs(jobs, "company", today=TODAY)] == ["c", "d", "b", "a"]


def test_recent_sort_keeps_input_order():
    jobs = [_Job("1"), _Job("2")]
    assert [j.title for j in sort_jobs(jobs, "recent", today=TODAY)] == ["1", "2"]


def test_is_closed_job():
    assert is_closed_job(_Job("x", status="rejected"), today=TODAY)
    assert is_closed_job(_Job("x", status="interest", deadline="2026-12-01"), today=TODAY)
    assert is_closed_job(_Job("x", status="", deadline="2026-12-01"), today=TODAY)
    # 지원 후 마감이 지난 공고는 진행 중일 수 있다.
    assert not is_closed_job(_Job("x", status="applied", deadline="2026-12-01"), today=TODAY)
    assert not is_closed_job(_Job("x", status="interest", deadline="2026-12-08"), today=TODAY)
    assert not is_closed_job(_Job("x", status="interest", deadline="상시"), today=TODAY)


# --- 공고 목록 검색·정렬 --------------------------------------------------------

def test_list_search_matches_title_or_company(client, job_factory):
    job_factory(title="데이터 엔지니어", company="가나다")
    job_factory(title="프론트엔드 개발자", company="데이터랩")
    job_factory(title="결제 서버 담당자", company="라마바")

    response = client.get("/jobs", params={"q": "데이터"})
    assert "데이터 엔지니어" in response.text
    assert "프론트엔드 개발자" in response.text
    assert "결제 서버 담당자" not in response.text
    assert "총 2건" in response.text
    assert "1개 필터 적용됨" in response.text


def test_list_search_treats_like_wildcards_literally(client, job_factory):
    job_factory(title="성과급 100% 지급")
    job_factory(title="결제 서버 담당자")
    response = client.get("/jobs", params={"q": "%"})
    assert "성과급 100% 지급" in response.text
    assert "결제 서버 담당자" not in response.text


def test_list_search_no_result_hint(client, job_factory):
    job_factory(title="결제 서버 담당자")
    response = client.get("/jobs", params={"q": "없는회사"})
    assert "조건에 맞는 공고가 없습니다" in response.text
    assert "없는회사" in response.text


def test_list_sort_by_deadline(client, job_factory):
    today = today_local()
    job_factory(title="공고-먼마감", deadline=(today + timedelta(days=20)).isoformat())
    job_factory(title="공고-상시", deadline="상시")
    job_factory(title="공고-임박", deadline=(today + timedelta(days=1)).isoformat())

    text = client.get("/jobs", params={"sort": "deadline"}).text
    assert text.index("공고-임박") < text.index("공고-먼마감") < text.index("공고-상시")
    assert '<option value="deadline" selected' in text


def test_list_search_and_sort_survive_pagination(client, job_factory):
    for i in range(31):
        job_factory(title=f"데이터 공고 {i}")
    text = client.get("/jobs", params={"q": "데이터", "sort": "company"}).text
    assert "q=%EB%8D%B0%EC%9D%B4%ED%84%B0&amp;sort=company&amp;page=2" in text


# --- 대시보드 종결 공고 --------------------------------------------------------

def test_dashboard_hides_closed_jobs_by_default(client, job_factory, resume_factory):
    resume = resume_factory()
    job_factory(title="진행중 공고", status="applied")
    job_factory(title="불합격 공고", status="rejected")
    job_factory(title="마감된 관심 공고", status="interest", deadline="2020-01-01")

    text = client.get("/analysis/dashboard", params={"resume_id": resume.id}).text
    assert "진행중 공고" in text
    assert "불합격 공고" not in text
    assert "마감된 관심 공고" not in text
    assert "2개는 숨겼습니다" in text

    text = client.get("/analysis/dashboard", params={"resume_id": resume.id, "include_closed": 1}).text
    assert "불합격 공고" in text
    assert "마감된 관심 공고" in text


def test_dashboard_all_closed_explains_and_links_toggle(client, job_factory, resume_factory):
    resume = resume_factory()
    job_factory(title="불합격 공고", status="rejected")
    text = client.get("/analysis/dashboard", params={"resume_id": resume.id}).text
    assert "진행 중인 공고가 없습니다" in text
    assert "include_closed=1" in text


def test_dashboard_position_filter_empty_hint(client, job_factory, resume_factory):
    resume = resume_factory()
    job_factory(position="backend")
    text = client.get("/analysis/dashboard", params={"resume_id": resume.id, "position": "frontend"}).text
    assert "직무로 등록된 공고가 없습니다" in text
    assert "비교할 채용공고가 없습니다" not in text


# --- 공고 상세 다음 행동 ------------------------------------------------------

def test_job_detail_without_resumes_guides_to_register(client, job_factory):
    job = job_factory()
    text = client.get(f"/jobs/{job.id}").text
    assert "이력서를 등록하면" in text
    assert 'href="/resumes/new"' in text


def test_job_detail_offers_interview_and_dashboard(client, job_factory, resume_factory):
    resume_factory()
    job = job_factory()
    text = client.get(f"/jobs/{job.id}").text
    assert 'action="/analysis/interview"' in text
    assert 'href="/analysis/dashboard"' in text


# --- 면접 일정 삭제 -----------------------------------------------------------

def _interview(db_session, job_id, when="2026-12-20"):
    event = application_log.add_interview_event(db_session, job_id, when, "1차 기술 면접")
    db_session.commit()
    return event


def test_delete_interview_event(client, db_session, job_factory):
    job = job_factory()
    event = _interview(db_session, job.id)

    text = client.get(f"/jobs/{job.id}").text
    assert f'action="/jobs/{job.id}/events/{event.id}/delete"' in text

    response = client.post(f"/jobs/{job.id}/events/{event.id}/delete", follow_redirects=False)
    assert response.status_code == 303
    assert "msg=job_interview_deleted" in response.headers["location"]
    db_session.expire_all()
    assert db_session.get(ApplicationEvent, event.id) is None


def test_cannot_delete_other_jobs_event_or_status_history(client, db_session, job_factory):
    job, other = job_factory(), job_factory(title="다른 공고")
    event = _interview(db_session, other.id)
    status_event = application_log.record_status_change(db_session, job, "applied")
    db_session.commit()

    for event_id in (event.id, status_event.id):
        response = client.post(f"/jobs/{job.id}/events/{event_id}/delete", follow_redirects=False)
        assert "msg=job_interview_not_found" in response.headers["location"]
    db_session.expire_all()
    assert len(list(db_session.scalars(select(ApplicationEvent)))) == 2


def test_status_history_has_no_delete_button(client, db_session, job_factory):
    job = job_factory()
    application_log.record_status_change(db_session, job, "applied")
    db_session.commit()
    assert "/events/" not in client.get(f"/jobs/{job.id}").text


def test_delete_event_for_missing_job_redirects_to_list(client):
    response = client.post("/jobs/9999/events/1/delete", follow_redirects=False)
    assert response.status_code == 303
    assert "msg=job_not_found" in response.headers["location"]


# --- 활동 대시보드 링크 -------------------------------------------------------

def test_activity_status_counts_link_to_filtered_list(client, job_factory):
    job_factory(status="applied")
    text = client.get("/analysis/activity").text
    assert 'href="/jobs?status=applied"' in text
    assert 'href="/jobs?status=offer"' not in text  # 0건은 링크 없음
