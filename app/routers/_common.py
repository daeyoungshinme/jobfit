"""Shared router helpers: résumé-content form dependency, get-or-404, and the
resource-loading / status-validation helpers used across the job routes.

`ResumeContentForm` bundles the résumé content fields once instead of repeating
the same `Form(...)` params + `apply_resume_content` kwargs + error-render
`values` dict across `resumes.py` (create/edit) and `analysis.py` (tailor save).
Mirrors `jobs.py::JobForm`.

Resource-not-found policy (kept consistent by using these helpers):
  - a **path** parameter (`/jobs/{id}`, `/resumes/{id}`) that doesn't resolve
    is a bad URL → `get_or_404` raises 404 (styled page for browsers).
  - a **query-string** id (`?resume_id=`, `?job_id=`) that's missing/blank/
    unknown is a stale or hand-edited link, not a bad route → `load_job` /
    `load_resume` return a 303 redirect to the relevant list with a flash,
    so the user lands somewhere useful instead of a dead end.
    Exception: `analysis.py::dashboard` / `profile` fetch `?resume_id` with a
    bare `db.get` and just render an empty selector for an unknown id, since
    those pages *are* the picker — there's nowhere more useful to send you.
"""

from fastapi import Form, HTTPException
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, load_only

from app.enums import JOB_STATUS
from app.models import JobPosting, Resume
from app.services.matcher import scarcity_weights, skill_ranking
from app.services.resume_editor import validate_resume_content
from app.services.validation import require_fields


def market_skill_weights(db: Session) -> dict[str, float]:
    """전체 저장 공고 기준 스킬 희소성 가중치 — 매칭 점수를 보여주는 모든 화면
    (대시보드·코칭·맞춤 편집·면접)이 같은 값을 써야 같은 이력서-공고 쌍의 점수가
    화면마다 달라지지 않는다. 대시보드의 직무 필터와도 무관하다(필터는 표시
    대상만 좁힌다). 스킬 컬럼만 읽는다."""
    jobs = db.scalars(
        select(JobPosting).options(load_only(JobPosting.required_skills, JobPosting.preferred_skills))
    )
    return scarcity_weights(skill_ranking(list(jobs)))


def list_all(db: Session, model):
    """`list(db.scalars(select(model).order_by(model.created_at.desc())))` —
    the newest-first "all rows" query every list/picker page repeats."""
    return list(db.scalars(select(model).order_by(model.created_at.desc())))

_CONTENT_FIELDS = (
    "raw_text", "career", "projects", "education", "skills_text",
    "total_years", "target_position",
)

LABEL_REQUIRED_MESSAGE = {"label": "이력서 이름을 입력해주세요."}


class ResumeContentForm:
    def __init__(
        self,
        label: str = Form(""),
        raw_text: str = Form(""),
        career: str = Form(""),
        projects: str = Form(""),
        education: str = Form(""),
        skills_text: str = Form(""),
        # None = 폼에 필드 자체가 없음(저장된 값 유지), "" = 비움(경력 미상).
        total_years: str | None = Form(None),
        target_position: str = Form(""),
        # 경력 칸이 있는 폼이 함께 보내는 표식. FastAPI 는 빈 문자열 폼 값을 '보내지 않음' 으로
        # 처리하므로(total_years=None), 표식이 있으면 사용자가 칸을 비운 것(미상)으로 본다.
        total_years_shown: str = Form(""),
    ):
        if total_years is None and total_years_shown:
            total_years = ""
        self.label = label
        self.raw_text = raw_text
        self.career = career
        self.projects = projects
        self.education = education
        self.skills_text = skills_text
        self.total_years = total_years
        self.target_position = target_position

    def content_kwargs(self) -> dict:
        """kwargs for `validate_resume_content` / `apply_resume_content` / `new_resume`."""
        return {name: getattr(self, name) for name in _CONTENT_FIELDS}

    def error_values(self) -> dict:
        """Context for re-rendering a form with validation errors."""
        return {"label": self.label, **self.content_kwargs()}

    def validation_errors(self, source_type: str) -> dict:
        """Required-label + content errors, keyed by field. Mirrors
        `jobs.py::JobForm.validation_errors`. `source_type` is "form" on create,
        the existing résumé's source on edit."""
        errors = require_fields({"label": self.label}, LABEL_REQUIRED_MESSAGE)
        errors.update(validate_resume_content(source_type, **self.content_kwargs()))
        return errors


def get_or_404(db: Session, model, pk, detail: str):
    """Fetch `model` by primary key or raise 404 with `detail`.

    The 404 is rendered as the styled page for browser navigations by the
    handler in `main.py`; API clients still get JSON.
    """
    obj = db.get(model, pk) if pk else None
    if obj is None:
        raise HTTPException(status_code=404, detail=detail)
    return obj


def _list_redirect(url: str) -> RedirectResponse:
    return RedirectResponse(url=url, status_code=303)


def load_job(db: Session, job_id: int, *, optional: bool = False):
    """Return `(job, None)` or `(None, redirect)`.

    A missing/blank/unknown `job_id` from a query string redirects to `/jobs`
    with a flash. With `optional=True`, a blank `job_id` is allowed and yields
    `(None, None)` — used by routes that also work résumé-only (interview).
    """
    if not job_id:
        return (None, None) if optional else (None, _list_redirect("/jobs?msg=job_not_found"))
    job = db.get(JobPosting, job_id)
    if job is None:
        return None, _list_redirect("/jobs?msg=job_not_found")
    return job, None


def load_resume(db: Session, resume_id: int, *, optional: bool = False):
    """Return `(resume, None)` or `(None, redirect)` — see `load_job`."""
    if not resume_id:
        return (None, None) if optional else (None, _list_redirect("/resumes?msg=resume_not_found"))
    resume = db.get(Resume, resume_id)
    if resume is None:
        return None, _list_redirect("/resumes?msg=resume_not_found")
    return resume, None


def load_resume_and_job(db: Session, resume_id: int, job_id: int, *, job_optional: bool = False):
    """Shared guard for the coach / tailor / interview routes.

    Returns `(resume, job, None)` or `(None, None, redirect)`. `job_optional`
    lets `interview` run with no job (résumé-only mode) while `coach`/`tailor`
    require one — previously these disagreed on how a blank `job_id` was
    handled and `interview` couldn't reuse the helper.
    """
    resume, redirect = load_resume(db, resume_id)
    if redirect:
        return None, None, redirect
    job, redirect = load_job(db, job_id, optional=job_optional)
    if redirect:
        return None, None, redirect
    return resume, job, None


def normalize_job_status(value: str) -> str | None:
    """Form/query status value → canonical code.

    `""` (unchanged / not supplied) passes through as `""`; a non-empty value
    that isn't a known code or legacy label returns `None` so the caller can
    reject it consistently (422 for forms, 303+flash for quick actions).
    """
    if not value:
        return ""
    return JOB_STATUS.normalize(value)
