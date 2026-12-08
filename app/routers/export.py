"""Data export — the user's own copy of everything JobFit stores.

- `GET /export/jobs.csv`: one row per posting with application-tracking columns
  and Korean labels, BOM-prefixed UTF-8 so Excel opens it without mojibake.
- `GET /export/backup.json`: every column of every table, for archiving or
  moving to another machine (pairs with the daily startup snapshot in
  `app/backup.py`).
"""

import csv
import io
import json
from datetime import date, datetime

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.db import get_db
from app.enums import APPLY_CHANNEL, EMPLOYMENT_TYPE, EXPERIENCE_LEVEL, JOB_STATUS, POSITION, REMOTE_POLICY
from app.models import ApplicationEvent, JobPosting, Resume, ResumeVersion
from app.routers._common import list_all

router = APIRouter(prefix="/export", tags=["export"])

EXPORT_FORMAT_VERSION = 1

# (헤더, 값 추출기) — 사람이 엑셀로 볼 용도라 enum 은 한국어 라벨로 푼다.
_JOB_CSV_COLUMNS = (
    ("ID", lambda j: j.id),
    ("제목", lambda j: j.title),
    ("회사", lambda j: j.company),
    ("직무", lambda j: POSITION.label_of(j.position)),
    ("경력", lambda j: EXPERIENCE_LEVEL.label_of(j.experience_level)),
    ("상태", lambda j: JOB_STATUS.label_of(j.status)),
    ("지원 채널", lambda j: APPLY_CHANNEL.label_of(j.applied_via)),
    ("지원일", lambda j: j.applied_at),
    ("인바운드", lambda j: "예" if j.is_inbound else ""),
    ("고용형태", lambda j: EMPLOYMENT_TYPE.label_of(j.employment_type)),
    ("근무형태", lambda j: REMOTE_POLICY.label_of(j.remote_policy)),
    ("마감일", lambda j: j.deadline),
    ("연봉", lambda j: j.salary_text),
    ("출처", lambda j: j.source_site),
    ("URL", lambda j: j.url),
    ("주소", lambda j: j.address),
    ("필수 스킬", lambda j: ", ".join(j.required_skills or [])),
    ("우대 스킬", lambda j: ", ".join(j.preferred_skills or [])),
    ("메모", lambda j: j.memo),
    ("등록일", lambda j: j.created_at.date().isoformat() if j.created_at else ""),
)

# 스프레드시트가 수식으로 해석하는 선두 문자 (CSV injection 방지).
_FORMULA_PREFIXES = ("=", "+", "@", "\t", "\r")


def _csv_cell(value) -> str:
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(_FORMULA_PREFIXES) else text


def _attachment(content: bytes | str, filename: str, media_type: str) -> Response:
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/jobs.csv")
def export_jobs_csv(db: Session = Depends(get_db)):
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow([header for header, _ in _JOB_CSV_COLUMNS])
    for job in list_all(db, JobPosting):
        writer.writerow([_csv_cell(get(job)) for _, get in _JOB_CSV_COLUMNS])
    # BOM: 엑셀이 UTF-8 로 인식하게 한다.
    content = "﻿" + buffer.getvalue()
    return _attachment(
        content.encode("utf-8"), f"jobfit-jobs-{date.today():%Y%m%d}.csv", "text/csv; charset=utf-8"
    )


def _row_dict(obj) -> dict:
    row = {}
    for column in obj.__table__.columns:
        value = getattr(obj, column.key)
        row[column.key] = value.isoformat() if isinstance(value, datetime) else value
    return row


@router.get("/backup.json")
def export_backup_json(db: Session = Depends(get_db)):
    payload = {
        "format_version": EXPORT_FORMAT_VERSION,
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "job_postings": [_row_dict(job) for job in list_all(db, JobPosting)],
        "resumes": [_row_dict(resume) for resume in list_all(db, Resume)],
        "application_events": [_row_dict(event) for event in list_all(db, ApplicationEvent)],
        "resume_versions": [_row_dict(version) for version in list_all(db, ResumeVersion)],
    }
    return _attachment(
        json.dumps(payload, ensure_ascii=False, indent=2),
        f"jobfit-backup-{date.today():%Y%m%d}.json",
        "application/json",
    )
