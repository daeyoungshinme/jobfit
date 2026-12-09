"""로컬 서버 보안: 신뢰 Host 검사 + 상태 변경 요청의 같은 출처 검사 + 입력 상한."""

import pytest

from app import security
from app.constants import JOB_URL_INVALID_MESSAGE, MAX_NOTE_CHARS
from app.models import JobPosting
from app.services.job_editor import is_safe_url

_JOB_FORM = {"title": "보안 테스트 공고", "position": "backend", "raw_text": "[자격요건]\nPython"}


def test_cross_origin_post_is_rejected(client, db_session):
    response = client.post(
        "/jobs", data=_JOB_FORM, headers={"origin": "https://evil.example"}, follow_redirects=False
    )
    assert response.status_code == 403
    assert response.json()["detail"] == security.CROSS_ORIGIN_DETAIL
    assert db_session.query(JobPosting).count() == 0


def test_cross_origin_referer_without_origin_is_rejected(client, job_factory):
    job = job_factory()
    response = client.post(
        f"/jobs/{job.id}/delete", headers={"referer": "https://evil.example/page"}, follow_redirects=False
    )
    assert response.status_code == 403


def test_null_origin_is_rejected(client):
    response = client.post("/jobs", data=_JOB_FORM, headers={"origin": "null"}, follow_redirects=False)
    assert response.status_code == 403


def test_same_origin_post_passes(client):
    response = client.post(
        "/jobs", data=_JOB_FORM, headers={"origin": "http://testserver"}, follow_redirects=False
    )
    assert response.status_code == 303


def test_same_host_different_port_is_cross_origin(client):
    response = client.post(
        "/jobs", data=_JOB_FORM, headers={"origin": "http://testserver:9999"}, follow_redirects=False
    )
    assert response.status_code == 403


def test_post_without_origin_or_referer_passes(client):
    # curl / TestClient 같은 비브라우저 클라이언트 — 브라우저발 CSRF 경로가 아니다.
    response = client.post("/jobs", data=_JOB_FORM, follow_redirects=False)
    assert response.status_code == 303


def test_cross_origin_get_is_not_blocked(client):
    response = client.get("/jobs", headers={"origin": "https://evil.example"})
    assert response.status_code == 200


def test_untrusted_host_header_is_rejected(client):
    # DNS rebinding: 공격자 도메인이 Host 헤더로 들어온다.
    response = client.get("/jobs", headers={"host": "evil.example"})
    assert response.status_code == 400


def test_allowed_hosts_extend_from_env(monkeypatch):
    monkeypatch.setenv("JOBFIT_ALLOWED_HOSTS", " 192.168.0.10 ,, ")
    assert security.allowed_hosts() == [*security.DEFAULT_ALLOWED_HOSTS, "192.168.0.10"]


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("", True),
        ("https://www.wanted.co.kr/wd/1", True),
        ("HTTP://example.com", True),
        ("javascript:alert(1)", False),
        ("JavaScript:alert(1)", False),
        ("data:text/html,<script>", False),
        ("https://", False),
    ],
)
def test_is_safe_url(url, ok):
    assert is_safe_url(url) is ok


def test_create_job_rejects_javascript_url(client, db_session):
    response = client.post("/jobs", data={**_JOB_FORM, "url": "javascript:alert(1)"})
    assert response.status_code == 422
    assert JOB_URL_INVALID_MESSAGE in response.text
    assert 'aria-describedby="url-error"' in response.text
    assert db_session.query(JobPosting).count() == 0


def test_application_memo_over_limit_is_rejected(client, job_factory, db_session):
    job = job_factory()
    response = client.post(
        f"/jobs/{job.id}/application", data={"memo": "가" * (MAX_NOTE_CHARS + 1)}, follow_redirects=False
    )
    assert response.headers["location"].endswith("msg=job_application_invalid")
    db_session.refresh(job)
    assert job.memo == ""


def test_interview_detail_over_limit_is_rejected(client, job_factory):
    job = job_factory()
    response = client.post(
        f"/jobs/{job.id}/interview",
        data={"event_at": "2026-12-20", "detail": "가" * (MAX_NOTE_CHARS + 1)},
        follow_redirects=False,
    )
    assert response.headers["location"].endswith("msg=job_application_invalid")


# --- 보안 헤더 ------------------------------------------------------------------

def test_security_headers_on_pages_errors_and_static(client):
    from app.security import SECURITY_HEADERS

    responses = [
        client.get("/jobs"),
        client.get("/jobs/999999", headers={"accept": "text/html"}),  # 404 페이지
        client.get("/static/style.css"),
        client.get("/export/jobs.csv"),
        client.post("/jobs/1/delete", headers={"origin": "http://evil.example"}),  # 403
    ]
    for response in responses:
        for name, value in SECURITY_HEADERS.items():
            assert response.headers.get(name) == value, (response.request.url, name)


def test_pages_cannot_be_framed(client):
    headers = client.get("/jobs").headers
    assert headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in headers["content-security-policy"]
