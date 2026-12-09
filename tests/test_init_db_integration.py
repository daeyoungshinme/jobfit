"""`init_db()` 오케스트레이션 전체 경로 테스트.

conftest 의 `db_session` 픽스처는 `Base.metadata.create_all` 로 스키마를 바로
만들어 마이그레이션/백필 경로를 타지 않으므로, 여기서는 임시 파일 SQLite 로
실제 `init_db()` 를 구동한다 (실제 `jobfit.db` 는 건드리지 않는다).
"""

from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from app import db as db_module
from app import migrations


def _use_temp_db(monkeypatch, tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'jobfit_test.db'}",
        connect_args={"check_same_thread": False},
    )
    monkeypatch.setattr(db_module, "engine", engine)
    monkeypatch.setattr(db_module, "SessionLocal", sessionmaker(bind=engine, autoflush=False, autocommit=False))
    return engine


def test_init_db_creates_schema_and_is_repeatable(monkeypatch, tmp_path):
    engine = _use_temp_db(monkeypatch, tmp_path)

    db_module.init_db()
    db_module.init_db()  # 2회 연속 실행도 예외 없이 끝난다

    with engine.connect() as conn:
        job_columns = {row[1] for row in conn.execute(text("PRAGMA table_info(job_postings)"))}
        backfill_flag = conn.execute(
            text("SELECT value FROM schema_meta WHERE key = 'job_postings_reparsed_v2'")
        ).scalar_one()

    for column, _ddl, _default in migrations._JOB_POSTING_NEW_COLUMNS:
        assert column in job_columns
    assert backfill_flag == "done"

    with engine.connect() as conn:
        tables = {
            row[0]
            for row in conn.execute(text("SELECT name FROM sqlite_master WHERE type='table'"))
        }
    assert "application_events" in tables  # 신규 테이블도 create_all 로 생성된다


def test_init_db_backfill_runs_once(monkeypatch, tmp_path):
    engine = _use_temp_db(monkeypatch, tmp_path)
    db_module.init_db()

    # 백필 대상(required_text == "") 행을 하나 심는다.
    from app.models import JobPosting

    session = db_module.SessionLocal()
    try:
        session.add(
            JobPosting(
                title="공고", company="회사", position="백엔드",
                raw_text="[자격요건]\nPython", required_text="",
                required_skills=[], preferred_skills=[],
            )
        )
        session.commit()
    finally:
        session.close()

    db_module.init_db()  # 플래그가 이미 있으므로 재파싱이 다시 돌지 않는다

    with engine.connect() as conn:
        required_text = conn.execute(text("SELECT required_text FROM job_postings")).scalar_one()
    assert required_text == ""  # 재파싱이 재실행됐다면 채워졌을 것


def test_init_db_adopts_v2_flag_from_legacy_backfill_flags(monkeypatch, tmp_path):
    """구버전(3개 패스)으로 이미 마이그레이션된 DB: 통합 v2 플래그가 없어도
    구 플래그 3개가 done 이면 재파싱을 다시 돌리지 않고 플래그만 채택한다 —
    onupdate=_now 때문에 updated_at 이 튀는 걸 피한다."""
    engine = _use_temp_db(monkeypatch, tmp_path)
    db_module.init_db()

    from app.models import JobPosting

    session = db_module.SessionLocal()
    try:
        session.add(
            JobPosting(
                title="공고", company="회사", position="백엔드",
                raw_text="[자격요건]\nPython", required_text="",
                required_skills=[], preferred_skills=[],
            )
        )
        session.commit()
    finally:
        session.close()

    # 구버전 상태 재현: v2 플래그 제거, 구 플래그 3개를 done 으로.
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM schema_meta WHERE key = 'job_postings_reparsed_v2'"))
    for flag in ("job_postings_backfilled", "sections_detected_backfilled", "job_extras_backfilled"):
        migrations._set_meta(flag, "done")

    db_module.init_db()

    with engine.connect() as conn:
        required_text = conn.execute(text("SELECT required_text FROM job_postings")).scalar_one()
        v2_flag = conn.execute(
            text("SELECT value FROM schema_meta WHERE key = 'job_postings_reparsed_v2'")
        ).scalar_one()
    assert required_text == ""  # 재파싱이 돌지 않았다
    assert v2_flag == "done"    # 플래그만 채택됐다


def _seed_stale_rows():
    """구 규칙으로 저장된 것처럼 분석 결과가 비어 있는 공고·이력서 1건씩."""
    from datetime import datetime

    from app.models import JobPosting, Resume

    stamp = datetime(2026, 1, 1, 9, 0, 0)
    session = db_module.SessionLocal()
    try:
        session.add(JobPosting(
            title="공고", company="사용자 입력 회사", position="backend", experience_level="any",
            raw_text="Vue3, Kafka 경험\n[유의사항]\n허위 기재 시 취소",
            required_skills=[], preferred_skills=[], updated_at=stamp,
        ))
        session.add(Resume(
            label="이력서", source_type="file", raw_text="쿠버네티스에서는 운영 경험",
            extracted_skills=[], total_years=7, updated_at=stamp,
        ))
        session.commit()
    finally:
        session.close()
    return stamp


def test_reapply_analysis_rules_runs_when_fingerprint_changes(monkeypatch, tmp_path):
    engine = _use_temp_db(monkeypatch, tmp_path)
    db_module.init_db()
    stamp = _seed_stale_rows()
    migrations._set_meta("analysis_rules_fingerprint", "1:old")

    db_module.init_db()

    with engine.connect() as conn:
        job = conn.execute(text(
            "SELECT required_skills, company, experience_level, updated_at FROM job_postings"
        )).one()
        resume = conn.execute(text("SELECT extracted_skills, total_years, updated_at FROM resumes")).one()
        fingerprint = conn.execute(
            text("SELECT value FROM schema_meta WHERE key = 'analysis_rules_fingerprint'")
        ).scalar_one()
    assert '"Vue"' in job.required_skills and '"Kafka"' in job.required_skills
    assert (job.company, job.experience_level) == ("사용자 입력 회사", "any")  # 사용자 필드 유지
    assert job.updated_at.startswith(stamp.isoformat(sep=" "))  # 규칙 갱신은 '수정'이 아니다
    assert '"Kubernetes"' in resume.extracted_skills
    assert resume.total_years == 7
    assert resume.updated_at.startswith(stamp.isoformat(sep=" "))
    assert fingerprint == migrations.analysis_rules_fingerprint()


def test_reapply_analysis_rules_skips_when_fingerprint_matches(monkeypatch, tmp_path):
    engine = _use_temp_db(monkeypatch, tmp_path)
    db_module.init_db()  # 빈 DB 에서 지문이 현재 값으로 기록된다
    _seed_stale_rows()

    db_module.init_db()

    with engine.connect() as conn:
        required = conn.execute(text("SELECT required_skills FROM job_postings")).scalar_one()
    assert required == "[]"


def test_reapply_analysis_rules_isolates_bad_rows(monkeypatch, tmp_path):
    engine = _use_temp_db(monkeypatch, tmp_path)
    db_module.init_db()
    _seed_stale_rows()
    migrations._set_meta("analysis_rules_fingerprint", "1:old")

    from app.services import job_parser

    def boom(_raw):
        raise ValueError("불량 원문")

    monkeypatch.setattr(job_parser, "parse_job_posting", boom)
    db_module.init_db()  # 공고 재파싱이 실패해도 기동과 이력서 재추출은 계속된다

    with engine.connect() as conn:
        skills = conn.execute(text("SELECT extracted_skills FROM resumes")).scalar_one()
    assert '"Kubernetes"' in skills


def test_reapply_analysis_rules_fills_only_empty_guess_fields(monkeypatch, tmp_path):
    """규칙이 바뀌면 비어 있는 추측 필드만 새 규칙으로 채운다 — 연도 없는 마감일은
    공고 등록일 기준, 사용자가 넣은 값과 updated_at 은 그대로."""
    from datetime import datetime

    from app.models import JobPosting

    engine = _use_temp_db(monkeypatch, tmp_path)
    db_module.init_db()
    stamp = datetime(2026, 1, 1, 9, 0, 0)
    raw = "Data Engineer\n마감 8월 26일\n정규직\n자격요건\n- Python"
    session = db_module.SessionLocal()
    try:
        session.add(JobPosting(
            title="빈 칸 공고", company="회사", raw_text=raw, position="", deadline="",
            created_at=datetime(2026, 8, 1, 3, 0, 0), updated_at=stamp,
        ))
        session.add(JobPosting(
            title="입력한 공고", company="회사", raw_text=raw, position="backend", deadline="2026-09-30",
            employment_type="contract", created_at=datetime(2026, 8, 1, 3, 0, 0), updated_at=stamp,
        ))
        session.commit()
    finally:
        session.close()
    migrations._set_meta("analysis_rules_fingerprint", "1:old")

    db_module.init_db()

    with engine.connect() as conn:
        rows = {
            row.title: row for row in conn.execute(text(
                "SELECT title, position, deadline, employment_type, updated_at FROM job_postings"
            ))
        }
    blank, entered = rows["빈 칸 공고"], rows["입력한 공고"]
    assert (blank.position, blank.deadline, blank.employment_type) == ("data_eng", "2026-08-26", "fulltime")
    assert (entered.position, entered.deadline, entered.employment_type) == ("backend", "2026-09-30", "contract")
    assert blank.updated_at.startswith(stamp.isoformat(sep=" "))
