"""데이터 내보내기 (`/export/jobs.csv`, `/export/backup.json`)."""

import csv
import io
import json

from app.services import application_log


def _csv_rows(response):
    text = response.content.decode("utf-8")
    assert text.startswith("﻿")  # 엑셀용 BOM
    return list(csv.reader(io.StringIO(text.lstrip("﻿"))))


def test_jobs_csv_has_korean_labels(client, job_factory):
    job_factory(title="데이터 엔지니어", status="applied", applied_via="wanted", is_inbound=True,
                required_skills=["Python", "Kafka"])

    response = client.get("/export/jobs.csv")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    header, row = _csv_rows(response)
    record = dict(zip(header, row, strict=True))
    assert record["제목"] == "데이터 엔지니어"
    assert record["직무"] == "백엔드 개발자"
    assert record["인바운드"] == "예"
    assert record["필수 스킬"] == "Python, Kafka"


def test_jobs_csv_neutralizes_formula_cells(client, job_factory):
    job_factory(title="=HYPERLINK(\"http://evil\")", memo="+cmd", company="- 일반 하이픈")

    header, row = _csv_rows(client.get("/export/jobs.csv"))
    record = dict(zip(header, row, strict=True))

    assert record["제목"].startswith("'=")
    assert record["메모"] == "'+cmd"
    assert record["회사"] == "- 일반 하이픈"


def test_jobs_csv_empty_db_has_header_only(client):
    rows = _csv_rows(client.get("/export/jobs.csv"))
    assert len(rows) == 1


def test_backup_json_dumps_every_table(client, job_factory, resume_factory, db_session):
    job = job_factory()
    resume_factory(label="백업 이력서")
    application_log.add_interview_event(db_session, job.id, "2026-12-20", "1차 면접")
    db_session.commit()

    response = client.get("/export/backup.json")

    assert response.status_code == 200
    payload = json.loads(response.content)
    assert payload["format_version"] == 1
    assert payload["job_postings"][0]["required_skills"] == ["Python", "Kafka"]
    assert payload["job_postings"][0]["created_at"]  # datetime → ISO 문자열
    assert payload["resumes"][0]["label"] == "백업 이력서"
    assert payload["application_events"][0]["detail"] == "1차 면접"
