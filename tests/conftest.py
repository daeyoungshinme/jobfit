import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.db import Base, get_db
from app.main import app
from app.models import JobPosting, Resume


def make_memory_engine():
    """A throwaway in-memory SQLite engine that survives across connections."""
    return create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )


@pytest.fixture()
def db_session():
    engine = make_memory_engine()
    Base.metadata.create_all(bind=engine)
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def client(db_session):
    def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


@pytest.fixture()
def lenient_client(db_session):
    """Like `client`, but returns 5xx responses instead of re-raising — for
    exercising app/main.py's exception handlers. Keeps the same in-memory
    get_db override so a DB-touching route still can't reach the real db."""
    def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    try:
        yield TestClient(app, raise_server_exceptions=False)
    finally:
        app.dependency_overrides.clear()


@pytest.fixture()
def make_job():
    """비영속 JobPosting 빌더 — compute_match 등 순수 서비스 함수 테스트용 (DB 불필요)."""
    def _make(id, title, required, preferred, position="backend"):
        job = JobPosting(
            title=title,
            company="테스트",
            position=position,
            raw_text="",
            required_skills=required,
            preferred_skills=preferred,
        )
        job.id = id
        return job

    return _make


@pytest.fixture()
def job_factory(db_session):
    """Persist a JobPosting; keyword args override the defaults."""
    def _make(**overrides):
        fields = {
            "title": "백엔드 개발자 채용",
            "company": "테스트회사",
            "position": "backend",
            "raw_text": "[자격요건]\nPython, Kafka 경험",
            "required_text": "Python, Kafka 경험",
            "required_skills": ["Python", "Kafka"],
            "preferred_skills": [],
        }
        fields.update(overrides)
        job = JobPosting(**fields)
        db_session.add(job)
        db_session.commit()
        db_session.refresh(job)
        return job

    return _make


@pytest.fixture()
def resume_factory(db_session):
    """Persist a Resume (form source by default); keyword args override defaults."""
    def _make(**overrides):
        fields = {
            "label": "테스트 이력서",
            "source_type": "form",
            "raw_text": "[경력]\nPython 백엔드 3년\n\n[프로젝트]\n\n[학력]\n\n[기술 스택]\nPython",
            "structured": {"career": "Python 백엔드 3년", "projects": "", "education": "", "skills_text": "Python"},
            "extracted_skills": ["Python"],
        }
        fields.update(overrides)
        resume = Resume(**fields)
        db_session.add(resume)
        db_session.commit()
        db_session.refresh(resume)
        return resume

    return _make


@pytest.fixture()
def file_resume_factory(resume_factory):
    """Persist a file-source Resume (raw_text edited directly, not from fields)."""
    def _make(**overrides):
        fields = {
            "label": "파일 이력서",
            "source_type": "file",
            "raw_text": "원본 텍스트 Python",
            "structured": {"original_filename": "resume.pdf"},
            "extracted_skills": ["Python"],
        }
        fields.update(overrides)
        return resume_factory(**fields)

    return _make


@pytest.fixture(autouse=True)
def _no_real_resume_ocr(monkeypatch):
    """이력서 PDF 의 스캔 페이지 OCR 은 기본으로 'Tesseract 없음' 처럼 동작시킨다 —
    로컬에 Tesseract 가 깔렸는지에 따라 결과가 갈리지 않도록. OCR 을 다루는 테스트는
    `resume_parser.ocr_image` 를 다시 monkeypatch 한다."""
    from app.services import resume_parser

    def unavailable(_image):
        raise RuntimeError("Tesseract-OCR이 설치되어 있지 않습니다.")

    monkeypatch.setattr(resume_parser, "ocr_image", unavailable)
