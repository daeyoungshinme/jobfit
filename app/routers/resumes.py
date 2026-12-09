from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import RedirectResponse
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.constants import (
    MAX_RAW_TEXT_CHARS,
    MAX_UPLOAD_BYTES,
    MAX_UPLOAD_MESSAGE,
    RESUME_NOT_FOUND_DETAIL,
    RESUME_VERSION_KEEP,
    UPLOAD_NO_TEXT_MESSAGE,
    UPLOAD_TEXT_TOO_LONG_MESSAGE,
)
from app.db import get_db
from app.models import JobPosting, Resume
from app.routers._common import (
    LABEL_REQUIRED_MESSAGE,
    ResumeContentForm,
    get_or_404,
    list_all,
    load_resume,
)
from app.services import resume_history
from app.services.dates import to_local_date
from app.services.job_parser import guess_position_code
from app.services.profile_exporter import guess_total_years
from app.services.resume_editor import apply_resume_content, career_years_hint, new_resume
from app.services.resume_parser import extract_upload
from app.services.resume_reviewer import review_resume
from app.services.resume_sections import detect_sections
from app.services.validation import require_fields
from app.templates import templates

router = APIRouter(prefix="/resumes", tags=["resumes"])


def _render_resume_form(request, template, *, errors, values, resume=None, active_tab=None):
    ctx = {"errors": errors, "values": values}
    if resume is not None:
        ctx["resume"] = resume
    if active_tab:
        ctx["active_tab"] = active_tab
    return templates.TemplateResponse(request, template, ctx, status_code=422)


@router.get("/new")
def new_resume_form(request: Request):
    return templates.TemplateResponse(request, "resume_new.html", {})


def _years_field(years: int | None) -> str:
    """추측한 연차 → 폼 값. 0(신입)은 "0", 못 찾음은 ""(미상) — `or ""` 로 쓰면 0 이 미상이 된다."""
    return "" if years is None else str(years)


@router.post("/upload")
async def upload_resume(
    request: Request,
    label: str = Form(""),
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
):
    errors = require_fields({"label": label}, LABEL_REQUIRED_MESSAGE)
    content = await file.read()
    raw_text = ""
    extracted = None
    if len(content) > MAX_UPLOAD_BYTES:
        errors["file"] = MAX_UPLOAD_MESSAGE
    elif not errors:
        try:
            extracted = extract_upload(file.filename, content)
            raw_text = extracted.text
        except ValueError as exc:
            errors["file"] = str(exc)
        else:
            if not raw_text.strip():
                errors["file"] = UPLOAD_NO_TEXT_MESSAGE
            elif len(raw_text) > MAX_RAW_TEXT_CHARS:
                # 수정 화면과 같은 상한 — 넘는 채로 저장하면 이후 수정을 저장할 수 없다.
                errors["file"] = UPLOAD_TEXT_TOO_LONG_MESSAGE

    if errors:
        return _render_resume_form(
            request, "resume_new.html",
            errors=errors, values={"label": label}, active_tab="file-tab",
        )

    resume = new_resume(
        label=label,
        source_type="file",
        raw_text=raw_text,
        total_years=_years_field(guess_total_years(raw_text)),
        target_position=guess_position_code(label, raw_text),
        structured={"original_filename": file.filename},
    )
    resume.total_years_confirmed = False  # 원문에서 추측한 값 — 사용자가 확인한 게 아니다
    db.add(resume)
    db.commit()
    db.refresh(resume)
    msg = "resume_uploaded"
    if extracted.ocr_pages:
        msg = "resume_uploaded_ocr_partial" if extracted.unread_pages else "resume_uploaded_ocr"
    return RedirectResponse(url=f"/resumes/{resume.id}?msg={msg}", status_code=303)


@router.post("/form")
def submit_resume_form(
    request: Request,
    form: ResumeContentForm = Depends(),
    db: Session = Depends(get_db),
):
    errors = form.validation_errors("form")
    if errors:
        return _render_resume_form(
            request, "resume_new.html",
            errors=errors, values=form.error_values(), active_tab="form-tab",
        )

    resume = new_resume(label=form.label, source_type="form", **form.content_kwargs())
    db.add(resume)
    db.commit()
    db.refresh(resume)
    return RedirectResponse(url=f"/resumes/{resume.id}?msg=resume_created", status_code=303)


@router.get("")
def list_resumes(request: Request, db: Session = Depends(get_db)):
    return templates.TemplateResponse(
        request, "resumes_list.html", {"resumes": list_all(db, Resume)}
    )


@router.get("/{resume_id}")
def resume_detail(resume_id: int, request: Request, db: Session = Depends(get_db)):
    resume = get_or_404(db, Resume, resume_id, RESUME_NOT_FOUND_DETAIL)
    suggestions = review_resume(
        resume.raw_text, len(resume.extracted_skills or []), sections=detect_sections(resume)
    )
    return templates.TemplateResponse(
        request,
        "resume_detail.html",
        {
            "resume": resume,
            "suggestions": suggestions,
            "jobs": list_all(db, JobPosting),
            "version_count": resume_history.version_count(db, resume_id),
            "career_years_hint": career_years_hint(resume),
        },
    )


@router.get("/{resume_id}/edit")
def edit_resume_form(resume_id: int, request: Request, db: Session = Depends(get_db)):
    resume = get_or_404(db, Resume, resume_id, RESUME_NOT_FOUND_DETAIL)
    return templates.TemplateResponse(request, "resume_edit.html", {"resume": resume})


@router.post("/{resume_id}/edit")
def update_resume(
    resume_id: int,
    request: Request,
    form: ResumeContentForm = Depends(),
    db: Session = Depends(get_db),
):
    resume = get_or_404(db, Resume, resume_id, RESUME_NOT_FOUND_DETAIL)

    errors = form.validation_errors(resume.source_type)
    if errors:
        return _render_resume_form(
            request, "resume_edit.html",
            errors=errors, values=form.error_values(), resume=resume,
        )

    before = resume_history.capture(resume)
    resume.label = form.label
    apply_resume_content(resume, **form.content_kwargs())
    resume_history.record_if_changed(db, resume, before, note="편집")
    db.commit()
    return RedirectResponse(url=f"/resumes/{resume_id}?msg=resume_updated", status_code=303)


@router.post("/{resume_id}/career-years")
def confirm_career_years(resume_id: int, action: str = Form(""), db: Session = Depends(get_db)):
    """상세 화면의 총 경력 안내: `apply` = 원문에서 다시 읽은 값으로 바꾸기, `keep` = 지금 값 유지.

    적용할 값은 폼으로 받지 않고 서버에서 다시 계산한다(안내가 보여 준 값과 같다)."""
    resume, redirect = load_resume(db, resume_id)
    if redirect:
        return redirect
    if action == "apply":
        guessed = career_years_hint(resume)
        if guessed is None:  # 그사이 이미 바뀌었거나 확인됨 — 할 일 없음
            return RedirectResponse(url=f"/resumes/{resume_id}", status_code=303)
        before = resume_history.capture(resume)
        resume.total_years = guessed
        resume.total_years_confirmed = True
        resume_history.record_if_changed(db, resume, before, note="원문 기준 총 경력 적용")
        db.commit()
        return RedirectResponse(url=f"/resumes/{resume_id}?msg=resume_years_applied", status_code=303)
    if action == "keep":
        # 내용이 바뀐 게 아니므로 '마지막 수정' 을 건드리지 않는다.
        db.execute(
            update(Resume).where(Resume.id == resume_id)
            .values(total_years_confirmed=True, updated_at=Resume.updated_at)
        )
        db.commit()
        return RedirectResponse(url=f"/resumes/{resume_id}?msg=resume_years_kept", status_code=303)
    return RedirectResponse(url=f"/resumes/{resume_id}", status_code=303)


@router.post("/{resume_id}/delete")
def delete_resume(resume_id: int, db: Session = Depends(get_db)):
    resume, redirect = load_resume(db, resume_id)
    if redirect:
        return redirect
    # applied_resume_id 는 소프트 참조라 직접 끊는다 — 남겨두면 SQLite 가 삭제된 id 를
    # 재사용할 때 공고의 "사용한 이력서"가 엉뚱한 새 이력서를 가리킨다.
    # Core UPDATE 에도 onupdate 가 붙으므로 updated_at 을 고정한다 — 사용자가 공고를 고친 게 아니다.
    db.execute(
        update(JobPosting)
        .where(JobPosting.applied_resume_id == resume.id)
        .values(applied_resume_id=0, updated_at=JobPosting.updated_at)
    )
    resume_history.delete_versions_for(db, resume.id)
    db.delete(resume)
    db.commit()
    return RedirectResponse(url="/resumes?msg=resume_deleted", status_code=303)


@router.get("/{resume_id}/versions")
def resume_versions(resume_id: int, request: Request, v: int = 0, db: Session = Depends(get_db)):
    resume = get_or_404(db, Resume, resume_id, RESUME_NOT_FOUND_DETAIL)
    versions = resume_history.versions_for(db, resume_id)
    selected = next((ver for ver in versions if ver.id == v), versions[0] if versions else None)
    return templates.TemplateResponse(
        request,
        "resume_versions.html",
        {
            "resume": resume,
            "versions": versions,
            "selected": selected,
            "diff": resume_history.diff_lines(selected.raw_text, resume.raw_text) if selected else [],
            "meta_changes": resume_history.meta_changes(selected, resume) if selected else [],
            "RESUME_VERSION_KEEP": RESUME_VERSION_KEEP,
        },
    )


@router.post("/{resume_id}/versions/{version_id}/restore")
def restore_resume_version(resume_id: int, version_id: int, db: Session = Depends(get_db)):
    resume, redirect = load_resume(db, resume_id)
    if redirect:
        return redirect
    version = resume_history.get_version(db, resume_id, version_id)
    if version is None:
        return RedirectResponse(url=f"/resumes/{resume_id}/versions?msg=resume_version_not_found", status_code=303)
    before = resume_history.capture(resume)
    resume_history.restore_version(resume, version)
    stamp = to_local_date(version.created_at)
    resume_history.record_if_changed(db, resume, before, note=f"버전 복원 ({stamp} 버전으로)")
    db.commit()
    return RedirectResponse(url=f"/resumes/{resume_id}?msg=resume_restored", status_code=303)


@router.post("/{resume_id}/copy")
def copy_resume(resume_id: int, db: Session = Depends(get_db)):
    resume, redirect = load_resume(db, resume_id)
    if redirect:
        return redirect
    copy = resume_history.copy_resume(resume, label=f"{resume.label} (사본)"[:200])
    db.add(copy)
    db.commit()
    return RedirectResponse(url=f"/resumes/{copy.id}/edit?msg=resume_copied", status_code=303)
