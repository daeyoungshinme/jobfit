
from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import RedirectResponse
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.constants import (
    JOB_NOT_FOUND_DETAIL,
    MAX_NOTE_CHARS,
    MAX_RAW_TEXT_CHARS,
    MAX_RAW_TEXT_MESSAGE,
    MAX_SEARCH_CHARS,
    MAX_UPLOAD_BYTES,
    MAX_UPLOAD_MESSAGE,
)
from app.db import get_db
from app.enums import (
    APPLY_CHANNEL,
    EMPLOYMENT_TYPE,
    EXPERIENCE_LEVEL,
    JOB_STATUS,
    JOB_STATUS_DEFAULT,
    POSITION,
    REMOTE_POLICY,
)
from app.models import JobPosting, Resume
from app.routers._common import get_or_404, list_all, load_job, normalize_job_status
from app.services import application_log
from app.services.dates import is_iso_date, today_local
from app.services.duplicate_detector import find_duplicates
from app.services.job_editor import (
    apply_job_content,
    new_job,
    suggest_apply_channel,
    validate_job_content,
)
from app.services.job_listing import SORT_CHOICES, normalize_sort, sort_jobs
from app.services.job_parser import guess_posting_fields, guess_source_site, normalize_newlines, parse_job_posting
from app.services.ocr import extract_text_from_image
from app.templates import templates

router = APIRouter(prefix="/jobs", tags=["jobs"])

_JOB_FORM_FIELDS = (
    "title", "company", "address", "url", "source_site",
    "position", "experience_level", "status", "raw_text", "is_inbound",
    "employment_type", "remote_policy", "salary_text", "deadline",
)


class JobForm:
    """The job create/edit form's fields as a single FastAPI dependency.

    Binds and enum-normalizes the raw request fields; domain validation and the
    write path live in app/services/job_editor.py.
    """

    def __init__(
        self,
        title: str = Form(""),
        company: str = Form(""),
        address: str = Form(""),
        url: str = Form(""),
        source_site: str = Form(""),
        position: str = Form(""),
        experience_level: str = Form(""),
        status: str = Form(""),
        raw_text: str = Form(""),
        is_inbound: str = Form(""),
        employment_type: str = Form(""),
        remote_policy: str = Form(""),
        salary_text: str = Form(""),
        deadline: str = Form(""),
    ):
        self.title = title
        self.company = company
        self.address = address
        self.url = url
        self.source_site = source_site
        # 코드값·(구)라벨 어느 쪽으로 들어와도 코드로 정규화한다. experience_level 은
        # "2~8년" 같은 자유 입력 범위도 허용하므로 미상이면 원문을 그대로 둔다.
        self.position = POSITION.normalize(position) or position.strip()
        self.experience_level = EXPERIENCE_LEVEL.normalize(experience_level) or experience_level.strip()
        self.status = JOB_STATUS.normalize(status) or status.strip()
        self.raw_text = raw_text
        # 체크박스는 체크 시 "on", 미체크 시 미전송. 문자열로 받아 명시적으로 bool 로.
        self.is_inbound = bool(is_inbound)
        self.employment_type = EMPLOYMENT_TYPE.normalize(employment_type) or ""
        self.remote_policy = REMOTE_POLICY.normalize(remote_policy) or ""
        self.salary_text = salary_text.strip()
        self.deadline = deadline.strip()

    def as_dict(self) -> dict:
        return {name: getattr(self, name) for name in _JOB_FORM_FIELDS}

    def validation_errors(self) -> dict:
        return validate_job_content(**self.as_dict())


def _render_job_form(
    request: Request, template: str, form: JobForm, errors: dict, job=None, *, duplicates=None, status_code=422,
):
    return templates.TemplateResponse(
        request,
        template,
        {"job": job, "errors": errors, "values": form.as_dict(), "duplicates": duplicates or []},
        status_code=status_code,
    )


def _duplicates_of(db: Session, *, title: str, company: str, url: str, raw_text: str, exclude_id=None):
    return find_duplicates(
        title=title, company=company, url=url, raw_text=raw_text,
        jobs=db.scalars(select(JobPosting)), exclude_id=exclude_id,
    )


@router.get("/new")
def new_job_form(request: Request):
    return templates.TemplateResponse(request, "job_new.html", {})


@router.post("/preview")
def preview_job(raw_text: str = Form(...)):
    if len(raw_text) > MAX_RAW_TEXT_CHARS:
        raise HTTPException(status_code=400, detail=MAX_RAW_TEXT_MESSAGE)
    raw_text = normalize_newlines(raw_text)
    parsed = parse_job_posting(raw_text)
    guessed = guess_posting_fields(raw_text)
    return {
        "required_skills": parsed.required_skills,
        "preferred_skills": parsed.preferred_skills,
        "title": guessed.title,
        "company": guessed.company,
        "position": guessed.position,
        "experience_level": guessed.experience_level,
        "address": guessed.address,
        "employment_type": guessed.employment_type,
        "remote_policy": guessed.remote_policy,
        "deadline": guessed.deadline,
        "salary_text": guessed.salary_text,
    }


@router.post("/guess-source")
def guess_source(url: str = Form("")):
    return {"source_site": guess_source_site(url)}


@router.post("/ocr")
async def ocr_job_image(file: UploadFile):
    content = await file.read()
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail=MAX_UPLOAD_MESSAGE)
    try:
        text = extract_text_from_image(content)
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"text": text}


@router.post("")
def create_job(
    request: Request,
    form: JobForm = Depends(),
    confirm_duplicate: str = Form(""),
    db: Session = Depends(get_db),
):
    errors = form.validation_errors()
    if errors:
        return _render_job_form(request, "job_new.html", form, errors)
    # 이미 등록한 공고로 보이면 저장하지 않고 한 번 확인받는다 ("그래도 저장" 버튼이
    # confirm_duplicate=1 로 다시 제출).
    if not confirm_duplicate:
        duplicates = _duplicates_of(
            db, title=form.title, company=form.company, url=form.url, raw_text=form.raw_text,
        )
        if duplicates:
            return _render_job_form(request, "job_new.html", form, {}, duplicates=duplicates, status_code=409)

    job = new_job(**form.as_dict())
    db.add(job)
    db.commit()
    db.refresh(job)
    return RedirectResponse(url=f"/jobs/{job.id}?msg=job_created", status_code=303)


_JOBS_PER_PAGE = 30


@router.get("")
def list_jobs(
    request: Request,
    position: list[str] = Query([]),
    skill: list[str] = Query([]),
    experience_level: list[str] = Query([]),
    region: list[str] = Query([]),
    status: list[str] = Query([]),
    employment_type: list[str] = Query([]),
    remote_policy: list[str] = Query([]),
    q: str = "",
    sort: str = "",
    page: int = Query(1, ge=1),
    db: Session = Depends(get_db),
):
    q = q.strip()[:MAX_SEARCH_CHARS]
    sort = normalize_sort(sort)
    # 단순 동등 필터·검색어는 SQL 로. skill(JSON 배열)·region(주소 부분매칭)은 SQLite JSON
    # 이식성 문제로 파이썬에서 거른다.
    query = select(JobPosting).order_by(JobPosting.created_at.desc())
    if position:
        query = query.where(JobPosting.position.in_(position))
    if experience_level:
        query = query.where(JobPosting.experience_level.in_(experience_level))
    if status:
        query = query.where(JobPosting.status.in_(status))
    if employment_type:
        query = query.where(JobPosting.employment_type.in_(employment_type))
    if remote_policy:
        query = query.where(JobPosting.remote_policy.in_(remote_policy))
    if q:
        # autoescape: 검색어의 %, _ 를 LIKE 와일드카드가 아닌 글자로.
        query = query.where(or_(
            JobPosting.title.icontains(q, autoescape=True),
            JobPosting.company.icontains(q, autoescape=True),
        ))
    jobs = list(db.scalars(query))

    if skill:
        jobs = [
            j for j in jobs
            if any(s in (j.required_skills or []) or s in (j.preferred_skills or []) for s in skill)
        ]
    if region:
        jobs = [j for j in jobs if any(r in (j.address or "") for r in region)]
    jobs = sort_jobs(jobs, sort, today=today_local())

    total = len(jobs)
    page_count = max(1, -(-total // _JOBS_PER_PAGE))  # ceil
    page = min(page, page_count)
    start = (page - 1) * _JOBS_PER_PAGE
    page_jobs = jobs[start:start + _JOBS_PER_PAGE]

    # 필터 목록용 — 스킬 컬럼만 읽는다.
    all_skills = sorted({
        s for required, preferred in db.execute(select(JobPosting.required_skills, JobPosting.preferred_skills))
        for s in (required or []) + (preferred or [])
    })

    return templates.TemplateResponse(
        request,
        "jobs_list.html",
        {
            "jobs": page_jobs,
            "total": total,
            "page": page,
            "page_count": page_count,
            "all_skills": all_skills,
            "filters": {
                "position": position,
                "skill": skill,
                "experience_level": experience_level,
                "region": region,
                "status": status,
                "employment_type": employment_type,
                "remote_policy": remote_policy,
            },
            "q": q,
            "sort": sort,
            "SORT_CHOICES": SORT_CHOICES,
            "active_filter_count": (
                len(position) + len(skill) + len(experience_level) + len(region)
                + len(status) + len(employment_type) + len(remote_policy) + (1 if q else 0)
            ),
        },
    )


@router.get("/{job_id}")
def job_detail(job_id: int, request: Request, db: Session = Depends(get_db)):
    job = get_or_404(db, JobPosting, job_id, JOB_NOT_FOUND_DETAIL)
    resumes = list_all(db, Resume)
    applied_resume = db.get(Resume, job.applied_resume_id) if job.applied_resume_id else None
    return templates.TemplateResponse(
        request,
        "job_detail.html",
        {
            "job": job,
            "sections_detected": job.sections_detected,
            "resumes": resumes,
            "suggested_channel": suggest_apply_channel(job.source_site),
            "applied_resume": applied_resume,
            "timeline_entries": application_log.timeline(application_log.events_for_job(db, job_id)),
            "duplicates": _duplicates_of(
                db, title=job.title, company=job.company, url=job.url, raw_text=job.raw_text, exclude_id=job.id,
            ),
        },
    )


@router.get("/{job_id}/edit")
def edit_job_form(job_id: int, request: Request, db: Session = Depends(get_db)):
    job = get_or_404(db, JobPosting, job_id, JOB_NOT_FOUND_DETAIL)
    return templates.TemplateResponse(request, "job_edit.html", {"job": job})


@router.post("/{job_id}/edit")
def update_job(job_id: int, request: Request, form: JobForm = Depends(), db: Session = Depends(get_db)):
    job = get_or_404(db, JobPosting, job_id, JOB_NOT_FOUND_DETAIL)

    errors = form.validation_errors()
    if errors:
        return _render_job_form(request, "job_edit.html", form, errors, job=job)

    application_log.record_status_change(db, job, form.status or JOB_STATUS_DEFAULT)
    apply_job_content(job, **form.as_dict())
    db.commit()
    return RedirectResponse(url=f"/jobs/{job_id}?msg=job_updated", status_code=303)


@router.post("/{job_id}/status")
def update_job_status(job_id: int, status: str = Form(...), db: Session = Depends(get_db)):
    job, redirect = load_job(db, job_id)
    if redirect:
        return redirect
    code = normalize_job_status(status)
    if not code:
        return RedirectResponse(url=f"/jobs/{job_id}?msg=job_status_invalid", status_code=303)
    application_log.record_status_change(db, job, code)
    job.status = code
    db.commit()
    return RedirectResponse(url=f"/jobs/{job_id}?msg=job_status_updated", status_code=303)


@router.post("/{job_id}/application")
def update_job_application(
    job_id: int,
    status: str = Form(""),
    applied_via: str = Form(""),
    applied_at: str = Form(""),
    applied_resume_id: int = Form(0),
    memo: str = Form(""),
    db: Session = Depends(get_db),
):
    """지원 상태 + 지원 경로 + 지원일 + 사용한 이력서 + 메모를 한 번에 저장한다.

    빠른 상태 변경 전용인 POST /jobs/{id}/status 는 그대로 두고, 상세 페이지의 "지원 기록"
    폼이 이 엔드포인트를 쓴다.
    """
    job, redirect = load_job(db, job_id)
    if redirect:
        return redirect

    applied_at = applied_at.strip()
    status_code = normalize_job_status(status)
    channel_code = APPLY_CHANNEL.normalize(applied_via) if applied_via else ""
    if status and status_code is None:
        return RedirectResponse(url=f"/jobs/{job_id}?msg=job_status_invalid", status_code=303)
    if applied_via and channel_code is None:
        return RedirectResponse(url=f"/jobs/{job_id}?msg=job_application_invalid", status_code=303)
    if applied_at and not is_iso_date(applied_at):
        return RedirectResponse(url=f"/jobs/{job_id}?msg=job_application_invalid", status_code=303)
    if len(memo) > MAX_NOTE_CHARS:
        return RedirectResponse(url=f"/jobs/{job_id}?msg=job_application_invalid", status_code=303)

    if status_code:
        application_log.record_status_change(db, job, status_code)
        job.status = status_code
    job.applied_via = channel_code or ""
    job.applied_resume_id = applied_resume_id or 0
    job.memo = memo
    # 편의: 날짜 없이 "지원완료"(awaiting) 상태로 표시하면 오늘 날짜를 찍어준다.
    current = JOB_STATUS.get(job.status)
    if current and current.meta.get("awaiting") and not applied_at:
        applied_at = today_local().isoformat()
    job.applied_at = applied_at
    db.commit()
    return RedirectResponse(url=f"/jobs/{job_id}?msg=job_application_saved", status_code=303)


@router.post("/{job_id}/interview")
def add_job_interview(
    job_id: int,
    event_at: str = Form(""),
    detail: str = Form(""),
    db: Session = Depends(get_db),
):
    job, redirect = load_job(db, job_id)
    if redirect:
        return redirect
    event_at = event_at.strip()
    if not is_iso_date(event_at) or len(detail) > MAX_NOTE_CHARS:
        return RedirectResponse(url=f"/jobs/{job_id}?msg=job_application_invalid", status_code=303)
    application_log.add_interview_event(db, job_id, event_at, detail.strip())
    db.commit()
    return RedirectResponse(url=f"/jobs/{job_id}?msg=job_interview_added", status_code=303)


@router.post("/{job_id}/events/{event_id}/delete")
def delete_job_interview(job_id: int, event_id: int, db: Session = Depends(get_db)):
    job, redirect = load_job(db, job_id)
    if redirect:
        return redirect
    if not application_log.delete_interview_event(db, job_id, event_id):
        return RedirectResponse(url=f"/jobs/{job_id}?msg=job_interview_not_found#tracking", status_code=303)
    db.commit()
    return RedirectResponse(url=f"/jobs/{job_id}?msg=job_interview_deleted#tracking", status_code=303)


@router.post("/{job_id}/delete")
def delete_job(job_id: int, db: Session = Depends(get_db)):
    job, redirect = load_job(db, job_id)
    if redirect:
        return redirect
    application_log.delete_events_for_job(db, job_id)
    db.delete(job)
    db.commit()
    return RedirectResponse(url="/jobs?msg=job_deleted", status_code=303)
