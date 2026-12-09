"""경력 미상(total_years=None) — 신입(0)과 구분, 매칭 축 제외, 폼·화면·버전·마이그레이션."""

from datetime import datetime

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app import db as db_module
from app import migrations
from app.models import JobPosting, Resume
from app.services.matcher import MatchConfig, compute_match, experience_fit
from app.services.resume_history import years_label

# --- 매칭 ---------------------------------------------------------------------

def test_experience_fit_unknown_is_excluded_but_explained():
    fit, detail = experience_fit(None, "y3_5")
    assert fit is None
    assert detail == "이력서 경력 미상 · 요구 3~5년"


def test_experience_fit_zero_is_entry_level():
    assert experience_fit(0, "entry")[0] == 1.0
    assert experience_fit(0, "y5_10")[0] < 1.0


def test_experience_fit_no_job_requirement():
    assert experience_fit(None, "") == (None, "")


def _job():
    job = JobPosting(title="백엔드", company="x", position="backend", raw_text="", experience_level="y5_10",
                     required_skills=["Python"], preferred_skills=[])
    job.id = 1
    return job


def test_unknown_years_does_not_penalize_score_with_axes():
    config = MatchConfig(axes_weight=0.25)
    unknown = Resume(label="r", source_type="form", raw_text="", total_years=None, target_position="")
    entry = Resume(label="r", source_type="form", raw_text="", total_years=0, target_position="")
    no_axes = compute_match(["Python"], _job())
    assert compute_match(["Python"], _job(), config=config, resume=unknown).score == no_axes.score
    assert compute_match(["Python"], _job(), config=config, resume=entry).score < no_axes.score


# --- 폼 -----------------------------------------------------------------------

def _form(**overrides):
    data = {"label": "새 이력서", "career": "Python 개발", "projects": "", "education": "", "skills_text": "Python"}
    data.update(overrides)
    return data


def _created(db_session, label="새 이력서"):
    db_session.expire_all()
    return db_session.query(Resume).filter_by(label=label).one()


def test_new_form_resume_without_years_is_unknown(client, db_session):
    client.post("/resumes/form", data=_form(total_years="", total_years_shown="1"))
    assert _created(db_session).total_years is None


def test_new_form_resume_zero_years_is_entry(client, db_session):
    client.post("/resumes/form", data=_form(total_years="0"))
    assert _created(db_session).total_years == 0


def test_edit_blank_years_clears_to_unknown_and_omitted_keeps(client, db_session, resume_factory):
    resume = resume_factory(total_years=4)
    client.post(f"/resumes/{resume.id}/edit", data=_form(label=resume.label))  # 필드 없음
    db_session.expire_all()
    assert db_session.get(Resume, resume.id).total_years == 4

    # 브라우저는 칸을 비워도 total_years="" 와 함께 표식을 보낸다.
    client.post(
        f"/resumes/{resume.id}/edit",
        data=_form(label=resume.label, total_years="", total_years_shown="1"),
    )
    db_session.expire_all()
    assert db_session.get(Resume, resume.id).total_years is None


def test_blank_years_with_marker_is_unknown_even_if_value_is_dropped(client, db_session, resume_factory):
    # FastAPI 는 빈 폼 값을 '보내지 않음' 으로 처리한다 — 값 없이 표식만 와도 미상이어야 한다.
    resume = resume_factory(total_years=4)
    client.post(f"/resumes/{resume.id}/edit", data=_form(label=resume.label, total_years_shown="1"))
    db_session.expire_all()
    assert db_session.get(Resume, resume.id).total_years is None


def test_forms_with_years_field_send_the_marker(client, job_factory, resume_factory):
    resume = resume_factory()
    job = job_factory()
    marker = '<input type="hidden" name="total_years_shown" value="1">'
    for url in ("/resumes/new", f"/resumes/{resume.id}/edit", f"/analysis/tailor?resume_id={resume.id}&job_id={job.id}"):
        assert marker in client.get(url).text, url


# --- 화면 ---------------------------------------------------------------------

def test_resume_detail_shows_unknown_entry_and_years(client, resume_factory):
    unknown = resume_factory(label="미상", total_years=None)
    entry = resume_factory(label="신입", total_years=0)
    senior = resume_factory(label="경력", total_years=7)
    assert f'href="/resumes/{unknown.id}/edit#cm-total-years"' in client.get(f"/resumes/{unknown.id}").text
    assert "총 경력 신입" in client.get(f"/resumes/{entry.id}").text
    assert "총 경력 7년" in client.get(f"/resumes/{senior.id}").text


def test_dashboard_explains_unknown_years(client, job_factory, resume_factory):
    resume = resume_factory(total_years=None)
    job_factory(experience_level="y3_5")
    text_ = client.get("/analysis/dashboard", params={"resume_id": resume.id}).text
    assert "총 경력이 <strong>미상</strong>이라" in text_
    assert "이력서 경력 미상 · 요구 3~5년" in text_


def test_dashboard_no_unknown_hint_when_years_known(client, job_factory, resume_factory):
    resume = resume_factory(total_years=0)
    job_factory(experience_level="entry")
    assert "미상</strong>이라" not in client.get("/analysis/dashboard", params={"resume_id": resume.id}).text


def test_coach_explains_unknown_years(client, job_factory, resume_factory):
    resume = resume_factory(total_years=None)
    job = job_factory(experience_level="y3_5")
    text_ = client.get("/analysis/coach", params={"resume_id": resume.id, "job_id": job.id}).text
    assert "경력 적합도 계산 안 함" in text_


def test_form_explains_blank_means_unknown(client, resume_factory):
    resume = resume_factory(total_years=None)
    text_ = client.get(f"/resumes/{resume.id}/edit").text
    assert "비워 두면 <strong>미상</strong>" in text_
    assert 'id="cm-total-years" min="0" max="60" step="1" value=""' in text_


# --- 버전 기록 ----------------------------------------------------------------

def test_years_label():
    assert [years_label(v) for v in (None, 0, 3)] == ["미상", "신입", "3년"]


def test_unknown_to_entry_change_is_recorded(client, db_session, resume_factory):
    resume = resume_factory(total_years=None)
    client.post(f"/resumes/{resume.id}/edit", data=_form(label=resume.label, career="Python 백엔드 3년",
                                                          skills_text="Python", total_years="0"))
    text_ = client.get(f"/resumes/{resume.id}/versions").text
    assert "총 경력: 미상 → <strong>신입</strong>" in text_


# --- 마이그레이션 -------------------------------------------------------------

def _use_temp_db(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'jobfit_test.db'}", connect_args={"check_same_thread": False})
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(db_module, "SessionLocal", sessionmaker(bind=engine, autoflush=False, autocommit=False))
    return engine


_NOT_NULL_DDL = [
    """CREATE TABLE resumes (
        id INTEGER NOT NULL, label VARCHAR(200) NOT NULL, source_type VARCHAR(20) NOT NULL,
        raw_text TEXT NOT NULL, structured JSON NOT NULL, extracted_skills JSON NOT NULL,
        total_years INTEGER NOT NULL, target_position VARCHAR(50) NOT NULL,
        created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL, PRIMARY KEY (id))""",
    """CREATE TABLE resume_versions (
        id INTEGER NOT NULL, resume_id INTEGER NOT NULL, label VARCHAR(200) NOT NULL, raw_text TEXT NOT NULL,
        structured JSON NOT NULL, total_years INTEGER NOT NULL, target_position VARCHAR(50) NOT NULL,
        note VARCHAR(300) NOT NULL, created_at DATETIME NOT NULL, PRIMARY KEY (id))""",
    "CREATE INDEX ix_resume_versions_resume_id ON resume_versions (resume_id)",
]


def _insert_resume(conn, id, raw_text, total_years, updated_at="2026-01-01 00:00:00"):
    conn.execute(text(
        "INSERT INTO resumes (id, label, source_type, raw_text, structured, extracted_skills, total_years,"
        " target_position, created_at, updated_at) VALUES (:id, 'r', 'file', :raw, '{}', '[]', :y, '',"
        " '2026-01-01 00:00:00', :u)"
    ), {"id": id, "raw": raw_text, "y": total_years, "u": updated_at})


def test_migration_relaxes_not_null_and_marks_ambiguous_zero(monkeypatch, tmp_path):
    engine = _use_temp_db(monkeypatch, tmp_path)
    with engine.begin() as conn:
        for ddl in _NOT_NULL_DDL:
            conn.execute(text(ddl))
        _insert_resume(conn, 1, "자기소개만 있는 이력서", 0)           # 모호한 0 → 미상
        _insert_resume(conn, 2, "신입 백엔드 개발자 지원", 0)         # 신입 명시 → 0 유지
        _insert_resume(conn, 3, "경력 5년 백엔드", 5)                 # 값 있음 → 유지
        conn.execute(text(
            "INSERT INTO resume_versions VALUES (1, 1, 'r', 'old', '{}', 0, '', '편집', '2026-01-01 00:00:00')"
        ))

    db_module.init_db()

    with engine.connect() as conn:
        for table in ("resumes", "resume_versions"):
            info = {row[1]: row[3] for row in conn.execute(text(f"PRAGMA table_info({table})"))}
            assert info["total_years"] == 0, table  # notnull 해제
        rows = dict(conn.execute(text("SELECT id, total_years FROM resumes")).all())
        assert rows == {1: None, 2: 0, 3: 5}
        assert conn.execute(text("SELECT updated_at FROM resumes WHERE id = 1")).scalar().startswith("2026-01-01")
        assert conn.execute(text("SELECT count(*) FROM resume_versions")).scalar() == 1
        indexes = {row[1] for row in conn.execute(text("PRAGMA index_list(resume_versions)"))}
        assert "ix_resume_versions_resume_id" in indexes
        assert not conn.execute(text("SELECT name FROM sqlite_master WHERE name LIKE '%__old'")).all()

    # 한 번만 돈다 — 사용자가 다시 0 을 넣어도 미상으로 바뀌지 않는다.
    with engine.begin() as conn:
        conn.execute(text("UPDATE resumes SET total_years = 0 WHERE id = 1"))
    db_module.init_db()
    with engine.connect() as conn:
        assert conn.execute(text("SELECT total_years FROM resumes WHERE id = 1")).scalar() == 0


def test_relax_not_null_is_noop_when_already_nullable(monkeypatch, tmp_path):
    engine = _use_temp_db(monkeypatch, tmp_path)
    db_module.init_db()  # 현재 모델 = NULL 허용
    with engine.connect() as conn:
        before = conn.execute(text("SELECT sql FROM sqlite_master WHERE name = 'resumes'")).scalar()
    migrations._relax_not_null("resumes", "total_years")
    with engine.connect() as conn:
        assert conn.execute(text("SELECT sql FROM sqlite_master WHERE name = 'resumes'")).scalar() == before


def test_new_resume_model_default_is_unknown(db_session):
    resume = Resume(label="r", source_type="form", raw_text="", structured={}, extracted_skills=[],
                    created_at=datetime(2026, 1, 1))
    db_session.add(resume)
    db_session.commit()
    assert resume.total_years is None
