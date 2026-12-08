"""이력서 버전 기록 — 스냅샷 조건, 보관 개수, 비교, 복원, 복제, 라우트."""

from sqlalchemy import select

from app.constants import RESUME_VERSION_KEEP
from app.models import Resume, ResumeVersion
from app.services import resume_history
from app.services.resume_editor import apply_resume_content


def _versions(db_session, resume_id):
    db_session.expire_all()
    return list(db_session.scalars(
        select(ResumeVersion).where(ResumeVersion.resume_id == resume_id).order_by(ResumeVersion.id)
    ))


def _edit_form(**overrides):
    data = {
        "label": "테스트 이력서", "career": "Python 백엔드 3년", "projects": "",
        "education": "", "skills_text": "Python", "total_years": "3", "target_position": "",
    }
    data.update(overrides)
    return data


# --- 서비스 -------------------------------------------------------------------

def test_record_only_when_content_changes(db_session, resume_factory):
    resume = resume_factory()
    before = resume_history.capture(resume)
    resume.label = "이름만 바꿈"
    assert resume_history.record_if_changed(db_session, resume, before, note="편집") is None

    before = resume_history.capture(resume)
    apply_resume_content(resume, career="Go 백엔드 5년", skills_text="Go")
    version = resume_history.record_if_changed(db_session, resume, before, note="편집")
    db_session.commit()
    assert version is not None
    assert "Python 백엔드 3년" in version.raw_text
    assert version.structured["career"] == "Python 백엔드 3년"
    assert version.label == "이름만 바꿈"


def test_years_or_position_change_is_recorded(db_session, resume_factory):
    resume = resume_factory(total_years=3)
    before = resume_history.capture(resume)
    resume.total_years = 5
    assert resume_history.record_if_changed(db_session, resume, before, note="편집") is not None


def test_keeps_only_recent_versions(db_session, resume_factory):
    resume = resume_factory()
    for i in range(RESUME_VERSION_KEEP + 3):
        before = resume_history.capture(resume)
        apply_resume_content(resume, career=f"경력 {i}")
        resume_history.record_if_changed(db_session, resume, before, note=f"편집 {i}")
    db_session.commit()
    versions = _versions(db_session, resume.id)
    assert len(versions) == RESUME_VERSION_KEEP
    assert versions[-1].note == f"편집 {RESUME_VERSION_KEEP + 2}"
    assert versions[0].note == "편집 3"  # 가장 오래된 3개가 지워짐


def test_restore_version_reextracts_skills(db_session, resume_factory):
    resume = resume_factory()
    before = resume_history.capture(resume)
    apply_resume_content(resume, career="Go 개발", skills_text="Go", total_years="7")
    version = resume_history.record_if_changed(db_session, resume, before, note="편집")
    assert resume.extracted_skills == ["Go"]

    resume_history.restore_version(resume, version)
    assert resume.extracted_skills == ["Python"]
    assert resume.structured["career"] == "Python 백엔드 3년"
    assert resume.total_years == version.total_years


def test_diff_lines_marks_changes_and_folds_unchanged():
    old = "\n".join(f"줄 {i}" for i in range(20))
    new = old.replace("줄 10", "줄 10 (수정)") + "\n새 줄"
    diff = resume_history.diff_lines(old, new, context=1)
    kinds = [(d.kind, d.text) for d in diff]
    assert ("del", "줄 10") in kinds
    assert ("add", "줄 10 (수정)") in kinds
    assert ("add", "새 줄") in kinds
    assert kinds[0] == ("gap", "…")  # 앞쪽 변경 없는 줄은 접힘
    assert ("same", "줄 0") not in kinds
    # 앞쪽 + 두 변경 사이 = 접힘 2번. 마지막 변경이 끝 줄이라 뒤쪽 접힘은 없다.
    assert kinds.count(("gap", "…")) == 2
    assert kinds[-1] == ("add", "새 줄")


def test_diff_folds_unchanged_tail():
    old = "\n".join(f"줄 {i}" for i in range(10))
    diff = resume_history.diff_lines(old, old.replace("줄 0", "첫 줄"), context=1)
    assert diff[0].kind == "del"  # 첫 줄이 바뀌면 앞쪽 접힘 없음
    assert diff[-1].kind == "gap"


def test_diff_identical_is_empty():
    assert resume_history.diff_lines("a\nb", "a\nb") == []


def test_copy_resume_is_independent(resume_factory):
    resume = resume_factory()
    copy = resume_history.copy_resume(resume, label="사본")
    copy.structured["career"] = "바뀜"
    assert resume.structured["career"] == "Python 백엔드 3년"
    assert copy.extracted_skills == resume.extracted_skills


# --- 라우트 -------------------------------------------------------------------

def test_edit_route_records_version(client, db_session, resume_factory):
    resume = resume_factory()
    client.post(f"/resumes/{resume.id}/edit", data=_edit_form(career="Kotlin 서버 개발"))
    versions = _versions(db_session, resume.id)
    assert len(versions) == 1
    assert versions[0].note == "편집"

    # 같은 내용으로 다시 저장하면 버전이 늘지 않는다.
    client.post(f"/resumes/{resume.id}/edit", data=_edit_form(career="Kotlin 서버 개발"))
    assert len(_versions(db_session, resume.id)) == 1


def test_tailor_save_records_version_with_job_title(client, db_session, resume_factory, job_factory):
    resume = resume_factory()
    job = job_factory(title="결제 서버 개발자")
    client.post(
        f"/analysis/tailor?resume_id={resume.id}&job_id={job.id}",
        data=_edit_form(skills_text="Python, Kafka"),
    )
    versions = _versions(db_session, resume.id)
    assert [v.note for v in versions] == ["'결제 서버 개발자' 공고 맞춤 편집"]


def test_versions_page_shows_diff_and_restore(client, db_session, resume_factory):
    resume = resume_factory(total_years=3, target_position="backend")
    client.post(
        f"/resumes/{resume.id}/edit",
        data=_edit_form(career="Kotlin 서버 개발", total_years="5", target_position="data_eng"),
    )
    version = _versions(db_session, resume.id)[0]

    text = client.get(f"/resumes/{resume.id}/versions").text
    assert "편집 전" in text
    assert "diff-del" in text and "Python 백엔드 3년" in text
    assert "diff-add" in text and "Kotlin 서버 개발" in text
    assert "총 경력: 3년 → <strong>5년</strong>" in text
    assert "희망 직무: 백엔드 개발자 → <strong>데이터 엔지니어</strong>" in text
    assert f'action="/resumes/{resume.id}/versions/{version.id}/restore"' in text


def test_versions_page_empty_state(client, resume_factory):
    resume = resume_factory()
    assert "아직 저장된 이전 버전이 없습니다" in client.get(f"/resumes/{resume.id}/versions").text


def test_restore_route_round_trip(client, db_session, resume_factory):
    resume = resume_factory()
    client.post(f"/resumes/{resume.id}/edit", data=_edit_form(career="Kotlin 서버 개발", skills_text="Kotlin"))
    version = _versions(db_session, resume.id)[0]

    response = client.post(f"/resumes/{resume.id}/versions/{version.id}/restore", follow_redirects=False)
    assert response.status_code == 303
    assert "msg=resume_restored" in response.headers["location"]

    db_session.expire_all()
    restored = db_session.get(Resume, resume.id)
    assert restored.structured["career"] == "Python 백엔드 3년"
    assert restored.extracted_skills == ["Python"]
    # 복원 직전 내용(Kotlin)도 버전으로 남아 다시 되돌릴 수 있다.
    versions = _versions(db_session, resume.id)
    assert len(versions) == 2
    assert versions[-1].note.startswith("버전 복원")
    assert versions[-1].structured["career"] == "Kotlin 서버 개발"


def test_cannot_restore_other_resumes_version(client, db_session, resume_factory):
    mine, other = resume_factory(), resume_factory(label="다른 이력서")
    client.post(f"/resumes/{other.id}/edit", data=_edit_form(label="다른 이력서", career="바뀐 경력"))
    version = _versions(db_session, other.id)[0]

    response = client.post(f"/resumes/{mine.id}/versions/{version.id}/restore", follow_redirects=False)
    assert "msg=resume_version_not_found" in response.headers["location"]
    db_session.expire_all()
    assert db_session.get(Resume, mine.id).structured["career"] == "Python 백엔드 3년"


def test_copy_route_creates_new_resume(client, db_session, resume_factory):
    resume = resume_factory(label="기본 이력서")
    response = client.post(f"/resumes/{resume.id}/copy", follow_redirects=False)
    assert response.status_code == 303
    db_session.expire_all()
    copies = list(db_session.scalars(select(Resume).where(Resume.label == "기본 이력서 (사본)")))
    assert len(copies) == 1
    assert response.headers["location"] == f"/resumes/{copies[0].id}/edit?msg=resume_copied"
    assert copies[0].raw_text == resume.raw_text


def test_delete_resume_removes_versions(client, db_session, resume_factory):
    resume = resume_factory()
    client.post(f"/resumes/{resume.id}/edit", data=_edit_form(career="바뀐 경력"))
    assert _versions(db_session, resume.id)
    client.post(f"/resumes/{resume.id}/delete")
    assert _versions(db_session, resume.id) == []


def test_resume_detail_links_versions_and_copy(client, db_session, resume_factory):
    resume = resume_factory()
    client.post(f"/resumes/{resume.id}/edit", data=_edit_form(career="바뀐 경력"))
    text = client.get(f"/resumes/{resume.id}").text
    assert f'href="/resumes/{resume.id}/versions"' in text
    assert "버전 기록 (1)" in text
    assert f'action="/resumes/{resume.id}/copy"' in text


def test_backup_json_includes_versions(client, db_session, resume_factory):
    resume = resume_factory()
    client.post(f"/resumes/{resume.id}/edit", data=_edit_form(career="바뀐 경력"))
    payload = client.get("/export/backup.json").json()
    assert payload["resume_versions"][0]["resume_id"] == resume.id
