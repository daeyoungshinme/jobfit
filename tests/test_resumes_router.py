from app.models import JobPosting, Resume


def test_resume_detail_404_when_missing(client):
    response = client.get("/resumes/99999")
    assert response.status_code == 404


def test_resume_detail_404_renders_styled_page_for_browsers(client):
    response = client.get("/resumes/99999", headers={"accept": "text/html"})
    assert response.status_code == 404
    assert "페이지를 찾을 수 없습니다" in response.text


def test_upload_resume_without_file_returns_422(client):
    response = client.post("/resumes/upload", data={"label": "테스트 이력서"})
    assert response.status_code == 422


def test_upload_resume_with_file_succeeds(client):
    response = client.post(
        "/resumes/upload",
        data={"label": "테스트 이력서"},
        files={"file": ("resume.txt", "[경력]\nPython 백엔드 개발 3년".encode(), "text/plain")},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/resumes/")


def test_upload_resume_with_no_extractable_text_returns_422(client, db_session):
    response = client.post(
        "/resumes/upload",
        data={"label": "빈 파일"},
        files={"file": ("scan.txt", b"   \n  \t ", "text/plain")},
    )
    assert response.status_code == 422
    assert db_session.query(Resume).count() == 0


def test_upload_resume_oversized_file_returns_422(client, db_session):
    big = b"x" * (10 * 1024 * 1024 + 1)
    response = client.post(
        "/resumes/upload",
        data={"label": "큰 파일"},
        files={"file": ("resume.txt", big, "text/plain")},
    )
    assert response.status_code == 422
    assert "너무 큽니다" in response.text
    assert db_session.query(Resume).count() == 0


def test_upload_resume_unsupported_extension_returns_422(client, db_session):
    response = client.post(
        "/resumes/upload",
        data={"label": "애플 Pages 파일"},
        files={"file": ("resume.pages", b"binary", "application/octet-stream")},
    )
    assert response.status_code == 422
    assert "지원하지 않는 파일 형식" in response.text
    assert db_session.query(Resume).count() == 0


def test_upload_resume_stamps_career_meta(client, db_session):
    client.post(
        "/resumes/upload",
        data={"label": "백엔드 이력서"},
        files={"file": ("resume.txt", "[경력]\n7년차 백엔드 개발자, Python".encode(), "text/plain")},
        follow_redirects=False,
    )
    resume = db_session.query(Resume).one()
    assert resume.total_years == 7
    assert resume.target_position == "backend"


def test_resume_detail_renders_review_checklist(client, resume_factory):
    resume = resume_factory(raw_text="짧은 이력서", extracted_skills=[])
    response = client.get(f"/resumes/{resume.id}")
    assert response.status_code == 200
    assert resume.label in response.text
    # review_resume() 결과가 실제로 렌더된다 — 5자짜리 원문이면 "분량이 짧습니다" 경고.
    assert "이력서 분량이 짧습니다" in response.text


def test_submit_resume_form_missing_label_returns_422(client):
    response = client.post("/resumes/form", data={"label": "", "career": "3년차 백엔드 개발자"})
    assert response.status_code == 422


def test_submit_resume_form_all_blank_content_returns_422(client, db_session):
    response = client.post("/resumes/form", data={"label": "빈 이력서"})
    assert response.status_code == 422
    assert db_session.query(Resume).count() == 0


def test_submit_resume_form_success_redirects_to_detail(client, db_session):
    response = client.post(
        "/resumes/form",
        data={
            "label": "테스트 이력서",
            "career": "3년차 백엔드 개발자, Python 사용",
            "projects": "사내 API 서버 구축",
            "education": "OO대학교 졸업",
            "skills_text": "Python, Docker",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/resumes/")

    resume = db_session.query(Resume).one()
    assert resume.label == "테스트 이력서"
    assert "Python" in resume.extracted_skills


def test_submit_resume_form_persists_career_meta(client, db_session):
    response = client.post(
        "/resumes/form",
        data={
            "label": "경력 이력서",
            "career": "5년차 백엔드",
            "skills_text": "Python",
            "total_years": "5",
            "target_position": "backend",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    resume = db_session.query(Resume).one()
    assert resume.total_years == 5
    assert resume.target_position == "backend"


def test_update_resume_edits_career_meta(client, db_session, resume_factory):
    resume = resume_factory(label="원래", total_years=2)
    response = client.post(
        f"/resumes/{resume.id}/edit",
        data={
            "label": "원래",
            "career": "Python 백엔드",
            "skills_text": "Python",
            "total_years": "8",
            "target_position": "data_eng",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    db_session.refresh(resume)
    assert resume.total_years == 8
    assert resume.target_position == "data_eng"


def test_list_resumes_returns_200(client, resume_factory):
    resume_factory(raw_text="Python 백엔드 개발")

    response = client.get("/resumes")
    assert response.status_code == 200
    assert "테스트 이력서" in response.text


def test_delete_resume_success_redirects_with_flash(client, db_session, resume_factory):
    resume = resume_factory(label="삭제될 이력서", raw_text="내용")

    response = client.post(f"/resumes/{resume.id}/delete", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/resumes?msg=resume_deleted"
    assert db_session.get(Resume, resume.id) is None


def test_delete_resume_missing_redirects_with_not_found_flash(client):
    response = client.post("/resumes/99999/delete", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/resumes?msg=resume_not_found"


def test_edit_resume_form_404_when_missing(client):
    response = client.get("/resumes/99999/edit")
    assert response.status_code == 404


def test_update_resume_404_when_missing(client):
    response = client.post("/resumes/99999/edit", data={"label": "이름"})
    assert response.status_code == 404


def test_update_resume_missing_label_returns_422(client, resume_factory):
    resume = resume_factory(label="원래 이름")

    response = client.post(f"/resumes/{resume.id}/edit", data={"label": ""})
    assert response.status_code == 422


def test_update_resume_form_source_success_persists_changes(client, db_session, resume_factory):
    resume = resume_factory(label="원래 이름")

    response = client.post(
        f"/resumes/{resume.id}/edit",
        data={
            "label": "수정된 이름",
            "career": "Python, Docker 3년차 백엔드 개발",
            "projects": "사내 API 서버 구축",
            "education": "OO대학교 졸업",
            "skills_text": "Python, Docker",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/resumes/{resume.id}?msg=resume_updated"

    db_session.refresh(resume)
    assert resume.label == "수정된 이름"
    assert resume.structured["career"] == "Python, Docker 3년차 백엔드 개발"
    assert "Docker" in resume.extracted_skills


def test_update_resume_file_source_edits_raw_text(client, db_session, file_resume_factory):
    resume = file_resume_factory(raw_text="Python 백엔드 개발")

    response = client.post(
        f"/resumes/{resume.id}/edit",
        data={"label": "파일 이력서", "raw_text": "Python, Docker 백엔드 개발"},
        follow_redirects=False,
    )
    assert response.status_code == 303

    db_session.refresh(resume)
    assert resume.raw_text == "Python, Docker 백엔드 개발"
    assert "Docker" in resume.extracted_skills
    assert resume.structured == {"original_filename": "resume.pdf"}


def test_update_resume_form_source_all_blank_content_returns_422(client, db_session, resume_factory):
    resume = resume_factory(label="원래 이름")  # form source

    response = client.post(
        f"/resumes/{resume.id}/edit",
        data={"label": "원래 이름", "career": "", "projects": "", "education": "", "skills_text": ""},
    )
    assert response.status_code == 422

    db_session.refresh(resume)
    assert resume.structured["career"] == "Python 백엔드 3년"


def test_update_resume_file_source_missing_raw_text_returns_422(client, file_resume_factory):
    resume = file_resume_factory()

    response = client.post(
        f"/resumes/{resume.id}/edit",
        data={"label": "파일 이력서", "raw_text": ""},
    )
    assert response.status_code == 422


def test_delete_resume_unlinks_applied_jobs(client, db_session, job_factory, resume_factory):
    resume = resume_factory()
    linked = job_factory(applied_resume_id=resume.id)
    other = job_factory(applied_resume_id=resume.id + 100)

    detail = client.get(f"/resumes/{resume.id}").text
    assert "지원한 공고 1개의 지원 기록에서 연결이 해제됩니다" in detail

    response = client.post(f"/resumes/{resume.id}/delete", follow_redirects=False)

    assert response.status_code == 303
    db_session.refresh(linked)
    db_session.refresh(other)
    assert linked.applied_resume_id == 0
    assert other.applied_resume_id == resume.id + 100


def test_delete_resume_keeps_linked_job_updated_at(client, db_session, job_factory, resume_factory):
    # 연결 해제는 사용자가 공고를 고친 게 아니므로 공고의 수정 시각을 바꾸지 않는다.
    from datetime import datetime

    resume = resume_factory()
    linked = job_factory(applied_resume_id=resume.id)
    stamped = datetime(2026, 1, 2, 3, 4, 5)
    db_session.execute(
        JobPosting.__table__.update().where(JobPosting.id == linked.id).values(updated_at=stamped)
    )
    db_session.commit()

    client.post(f"/resumes/{resume.id}/delete", follow_redirects=False)

    db_session.refresh(linked)
    assert linked.applied_resume_id == 0
    assert linked.updated_at == stamped


def test_resume_text_over_limit_is_rejected(client, resume_factory):
    from app.constants import MAX_RAW_TEXT_CHARS, MAX_RESUME_TEXT_MESSAGE

    resume = resume_factory()
    response = client.post(
        f"/resumes/{resume.id}/edit",
        data={"label": resume.label, "career": "가" * (MAX_RAW_TEXT_CHARS + 1)},
    )
    assert response.status_code == 422
    assert MAX_RESUME_TEXT_MESSAGE in response.text


def test_upload_newcomer_resume_stores_zero_years_not_unknown(client, db_session):
    client.post(
        "/resumes/upload",
        data={"label": "신입 이력서"},
        files={"file": ("resume.txt", "신입 백엔드 개발자 지원합니다. Python, Django".encode(), "text/plain")},
        follow_redirects=False,
    )
    assert db_session.query(Resume).one().total_years == 0


def test_upload_resume_without_years_hint_is_unknown(client, db_session):
    client.post(
        "/resumes/upload",
        data={"label": "이력서"},
        files={"file": ("resume.txt", "[기술 스택]\nPython, Django".encode(), "text/plain")},
        follow_redirects=False,
    )
    assert db_session.query(Resume).one().total_years is None


def test_upload_resume_text_over_limit_is_rejected(client, db_session):
    # 수정 화면과 같은 상한 — 넘는 채로 저장되면 이후 수정을 저장할 수 없다.
    long_text = "Python 백엔드 개발 경험 " * 4000  # 6만 자 이상
    response = client.post(
        "/resumes/upload",
        data={"label": "긴 이력서"},
        files={"file": ("resume.txt", long_text.encode(), "text/plain")},
    )
    assert response.status_code == 422
    assert "파일에서 읽은 글자가 너무 많습니다" in response.text
    assert db_session.query(Resume).count() == 0
