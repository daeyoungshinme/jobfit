"""이력서 총 경력 확인 안내 — 자동으로 채운(미확인) 연차가 원문에서 다시 읽은 값과 다를 때."""

from datetime import datetime

from app.models import Resume, ResumeVersion
from app.services.resume_editor import career_years_hint

# 예전 추측 규칙이 "26년 LG전자"(2026년)를 26년차로 읽었던 실제 형태.
_RAW = "경력 총 12년 9개월\n1. 26년 LG전자 데이터 플랫폼 운영\nPython, Spark"


def _file_resume(resume_factory, **overrides):
    fields = {
        "label": "파일 이력서", "source_type": "file", "raw_text": _RAW, "structured": {},
        "total_years": 26, "total_years_confirmed": False,
    }
    fields.update(overrides)
    return resume_factory(**fields)


def test_hint_when_unconfirmed_value_differs(resume_factory):
    assert career_years_hint(_file_resume(resume_factory)) == 12


def test_hint_when_stored_value_is_unknown(resume_factory):
    assert career_years_hint(_file_resume(resume_factory, total_years=None)) == 12


def test_no_hint_when_confirmed_matching_or_unreadable(resume_factory):
    assert career_years_hint(_file_resume(resume_factory, total_years_confirmed=True)) is None
    assert career_years_hint(_file_resume(resume_factory, total_years=12)) is None
    assert career_years_hint(_file_resume(resume_factory, raw_text="Python 개발", total_years=5)) is None


def test_detail_shows_hint_and_apply_updates_with_history(client, db_session, resume_factory):
    resume = _file_resume(resume_factory)
    page = client.get(f"/resumes/{resume.id}").text
    assert "총 경력을 확인해 주세요" in page and "12년으로 바꾸기" in page

    response = client.post(f"/resumes/{resume.id}/career-years", data={"action": "apply"}, follow_redirects=False)

    assert response.headers["location"].endswith("msg=resume_years_applied")
    db_session.refresh(resume)
    assert (resume.total_years, resume.total_years_confirmed) == (12, True)
    version = db_session.query(ResumeVersion).filter_by(resume_id=resume.id).one()
    assert version.total_years == 26  # 바뀌기 직전 값이 버전 기록에 남는다
    assert "총 경력을 확인해 주세요" not in client.get(f"/resumes/{resume.id}").text


def test_keep_confirms_without_touching_value_or_updated_at(client, db_session, resume_factory):
    stamp = datetime(2026, 1, 2, 3, 4, 5)
    resume = _file_resume(resume_factory, updated_at=stamp)

    response = client.post(f"/resumes/{resume.id}/career-years", data={"action": "keep"}, follow_redirects=False)

    assert response.headers["location"].endswith("msg=resume_years_kept")
    db_session.refresh(resume)
    assert (resume.total_years, resume.total_years_confirmed, resume.updated_at) == (26, True, stamp)
    assert "총 경력을 확인해 주세요" not in client.get(f"/resumes/{resume.id}").text


def test_apply_is_noop_when_nothing_to_apply(client, db_session, resume_factory):
    resume = _file_resume(resume_factory, total_years_confirmed=True)
    response = client.post(f"/resumes/{resume.id}/career-years", data={"action": "apply"}, follow_redirects=False)
    assert response.status_code == 303 and "msg=" not in response.headers["location"]
    db_session.refresh(resume)
    assert resume.total_years == 26


def test_unknown_resume_redirects_to_list(client):
    response = client.post("/resumes/999/career-years", data={"action": "keep"}, follow_redirects=False)
    assert response.headers["location"] == "/resumes?msg=resume_not_found"


def test_upload_is_unconfirmed_and_form_save_confirms(client, db_session):
    client.post(
        "/resumes/upload",
        data={"label": "업로드"},
        files={"file": ("resume.txt", "경력 3년\nPython 백엔드 개발".encode(), "text/plain")},
    )
    uploaded = db_session.query(Resume).filter_by(label="업로드").one()
    assert (uploaded.total_years, uploaded.total_years_confirmed) == (3, False)

    client.post(f"/resumes/{uploaded.id}/edit", data={
        "label": "업로드", "raw_text": uploaded.raw_text, "total_years": "3", "total_years_shown": "1",
    })
    db_session.refresh(uploaded)
    assert uploaded.total_years_confirmed is True

    client.post("/resumes/form", data={"label": "직접 입력", "career": "Python 개발", "total_years": "2"})
    assert db_session.query(Resume).filter_by(label="직접 입력").one().total_years_confirmed is True


def test_copy_keeps_confirmation(client, db_session, resume_factory):
    resume = _file_resume(resume_factory, total_years_confirmed=True)
    client.post(f"/resumes/{resume.id}/copy")
    copy = db_session.query(Resume).filter(Resume.id != resume.id).one()
    assert copy.total_years_confirmed is True


def test_note_inputs_have_server_limit_as_maxlength(client, job_factory):
    from app.constants import MAX_NOTE_CHARS

    page = client.get(f"/jobs/{job_factory().id}").text
    assert page.count(f'maxlength="{MAX_NOTE_CHARS}"') == 2  # 지원 기록 메모 + 면접 메모
