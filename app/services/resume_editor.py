"""Shared résumé-content write path.

Used by every résumé create/edit route — the new-résumé form and upload
(`resumes.py`), the plain edit form (`resumes.py`), and the job-tailored
workspace (`analysis.py::tailor`) — so they all stay in lock-step on how
`raw_text` / `structured` are composed, how skills get re-extracted, and which
fields must be non-blank before a write is allowed (`validate_resume_content`).
"""

from app.constants import MAX_RAW_TEXT_CHARS, MAX_RESUME_TEXT_MESSAGE
from app.models import Resume
from app.services.profile_exporter import guess_total_years
from app.services.skill_extractor import extract_skill_names
from app.services.validation import require_fields

_RAW_TEXT_REQUIRED_MESSAGE = {"raw_text": "이력서 원문을 입력해주세요."}
_FORM_CONTENT_REQUIRED_MESSAGE = "경력/프로젝트/학력/기술 스택 중 하나 이상은 입력해주세요."


def compose_form_raw_text(career: str, projects: str, education: str, skills_text: str) -> str:
    return f"[경력]\n{career}\n\n[프로젝트]\n{projects}\n\n[학력]\n{education}\n\n[기술 스택]\n{skills_text}"


# _coerce_years 의 '저장된 값 유지' 표시 (None 은 '미상' 이라는 실제 값이라 쓸 수 없다).
_KEEP = object()


def _coerce_years(value):
    """폼의 total_years 입력 → 저장할 값.

    - 필드가 아예 없으면(None) `_KEEP` — 그 필드를 안 보내는 쓰기 경로가 지우지 않도록.
    - 빈칸이면 None — 사용자가 비웠다 = 경력 미상.
    - 숫자면 0~60 으로 자른 정수 (0 = 신입). 해석 불가면 `_KEEP`.
    """
    if value is None:
        return _KEEP
    if isinstance(value, str) and not value.strip():
        return None
    try:
        return max(0, min(int(str(value).strip()), 60))
    except (TypeError, ValueError):
        return _KEEP


def validate_resume_content(
    source_type: str,
    *,
    raw_text: str = "",
    career: str = "",
    projects: str = "",
    education: str = "",
    skills_text: str = "",
    total_years: str = "",
    target_position: str = "",
) -> dict[str, str]:
    """Field errors for a written résumé, keyed by field name.

    File-source résumés must keep a non-blank `raw_text`; form-source résumés
    must have at least one non-blank structured field so an all-blank submit
    can't overwrite stored content with the empty `compose_form_raw_text`
    skeleton. Shared by every résumé write path (`resumes.py::submit_resume_form`
    / `update_resume`, `analysis.py::save_tailored_resume`) so they reject the
    same empty input.
    """
    if source_type == "file":
        errors = require_fields({"raw_text": raw_text}, _RAW_TEXT_REQUIRED_MESSAGE)
        if len(raw_text) > MAX_RAW_TEXT_CHARS:
            errors["raw_text"] = MAX_RESUME_TEXT_MESSAGE
        return errors
    if not (career.strip() or projects.strip() or education.strip() or skills_text.strip()):
        return {"career": _FORM_CONTENT_REQUIRED_MESSAGE}
    fields = {"career": career, "projects": projects, "education": education, "skills_text": skills_text}
    return {name: MAX_RESUME_TEXT_MESSAGE for name, value in fields.items() if len(value) > MAX_RAW_TEXT_CHARS}


def _form_structured(career: str, projects: str, education: str, skills_text: str) -> dict:
    return {
        "career": career,
        "projects": projects,
        "education": education,
        "skills_text": skills_text,
    }


def apply_resume_content(
    resume: Resume,
    *,
    raw_text: str = "",
    career: str = "",
    projects: str = "",
    education: str = "",
    skills_text: str = "",
    total_years: str | None = None,
    target_position: str = "",
) -> None:
    """Write edited content onto `resume` and re-extract its skills. Caller commits.

    File-source résumés edit `raw_text` directly; form-source résumés recompose
    it from the structured fields. `total_years` / `target_position` apply to
    both sources (career-axis matching). `total_years`: omitted (None) keeps the
    stored value, blank means 미상(None), a number sets it — see `_coerce_years`.
    """
    if resume.source_type == "file":
        resume.raw_text = raw_text
    else:
        resume.raw_text = compose_form_raw_text(career, projects, education, skills_text)
        resume.structured = _form_structured(career, projects, education, skills_text)
    resume.extracted_skills = extract_skill_names(resume.raw_text)
    years = _coerce_years(total_years)
    if years is not _KEEP:
        resume.total_years = years
        # 폼으로 저장했다 = 사용자가 경력 칸을 보고 확인했다 (업로드는 호출부가 되돌린다).
        resume.total_years_confirmed = True
    if target_position is not None:
        resume.target_position = (target_position or "").strip()


def career_years_hint(resume: Resume) -> int | None:
    """저장된 총 경력이 확인되지 않은 추측값이고 원문에서 다시 읽은 값과 다르면 그 값.

    예전 추측 규칙이 "26년 LG전자"(2026년)를 26년차로 읽은 것처럼, 자동으로 채운 값은
    틀렸을 수 있다. 사용자가 고쳤을 수도 있어 덮어쓰지 않고 상세 화면에서 묻는다.
    원문에서 못 읽으면(None) 안내하지 않는다."""
    if resume.total_years_confirmed:
        return None
    guessed = guess_total_years(resume.raw_text or "")
    if guessed is None or guessed == resume.total_years:
        return None
    return guessed


def new_resume(
    *,
    label: str,
    source_type: str,
    raw_text: str = "",
    career: str = "",
    projects: str = "",
    education: str = "",
    skills_text: str = "",
    total_years: str = "",
    target_position: str = "",
    structured: dict | None = None,
) -> Resume:
    """Build a new Resume, routing content through apply_resume_content().

    Keeps résumé *creation* (`resumes.py` upload / form) on the same raw_text /
    structured / skill-extraction rules as résumé *editing*.
    """
    resume = Resume(label=label, source_type=source_type, structured=structured or {})
    apply_resume_content(
        resume,
        raw_text=raw_text,
        career=career,
        projects=projects,
        education=education,
        skills_text=skills_text,
        total_years=total_years,
        target_position=target_position,
    )
    return resume
