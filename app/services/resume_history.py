"""이력서 버전 기록 — 내용이 바뀌기 직전 상태를 `ResumeVersion` 으로 남기고,
비교(diff)·복원·복제를 돕는다.

쓰는 쪽은 항상 같은 모양이다::

    before = capture(resume)
    apply_resume_content(resume, ...)        # 또는 restore_version()
    record_if_changed(db, resume, before, note="편집")
    db.commit()

내용(원문·구조화 필드·경력 연차·희망 직무)이 실제로 바뀐 경우에만 버전을 만든다 —
이름만 바꾸거나 그대로 저장하면 기록하지 않는다. 이력서당 최근
`RESUME_VERSION_KEEP` 개만 유지한다.
"""

import difflib
from dataclasses import dataclass

from sqlalchemy import delete, func, select

from app.constants import RESUME_VERSION_KEEP
from app.enums import POSITION
from app.models import Resume, ResumeVersion
from app.services.skill_extractor import extract_skill_names

_CONTENT_FIELDS = ("raw_text", "structured", "total_years", "target_position")


def capture(resume: Resume) -> dict:
    """버전으로 남길 내용 필드의 사본."""
    state = {name: getattr(resume, name) for name in _CONTENT_FIELDS}
    state["structured"] = dict(state["structured"] or {})
    state["label"] = resume.label
    return state


def _content(state: dict) -> tuple:
    return (
        state["raw_text"] or "",
        state["structured"] or {},
        state["total_years"],  # None(미상)과 0(신입)은 다르다 — 그대로 비교
        state["target_position"] or "",
    )


def record_if_changed(db, resume: Resume, before: dict, *, note: str) -> ResumeVersion | None:
    """`before`(capture 결과) 이후 내용이 바뀌었으면 `before` 를 버전으로 남긴다. 호출부가 commit."""
    if _content(before) == _content(capture(resume)):
        return None
    version = ResumeVersion(
        resume_id=resume.id,
        label=before["label"],
        raw_text=before["raw_text"] or "",
        structured=before["structured"],
        total_years=before["total_years"],
        target_position=before["target_position"] or "",
        note=note[:300],
    )
    db.add(version)
    db.flush()
    _prune(db, resume.id)
    return version


def _prune(db, resume_id: int) -> None:
    keep_ids = select(ResumeVersion.id).where(ResumeVersion.resume_id == resume_id).order_by(
        ResumeVersion.created_at.desc(), ResumeVersion.id.desc()
    ).limit(RESUME_VERSION_KEEP)
    db.execute(
        delete(ResumeVersion).where(
            ResumeVersion.resume_id == resume_id, ResumeVersion.id.not_in(keep_ids)
        )
    )


def versions_for(db, resume_id: int) -> list[ResumeVersion]:
    """최신 순."""
    return list(db.scalars(
        select(ResumeVersion).where(ResumeVersion.resume_id == resume_id)
        .order_by(ResumeVersion.created_at.desc(), ResumeVersion.id.desc())
    ))


def version_count(db, resume_id: int) -> int:
    return db.scalar(select(func.count()).where(ResumeVersion.resume_id == resume_id)) or 0


def get_version(db, resume_id: int, version_id: int) -> ResumeVersion | None:
    """`resume_id` 의 버전일 때만 — 다른 이력서의 버전 id 로는 접근할 수 없다."""
    version = db.get(ResumeVersion, version_id)
    return version if version is not None and version.resume_id == resume_id else None


def restore_version(resume: Resume, version: ResumeVersion) -> None:
    """버전 내용을 이력서에 되돌린다(이름은 유지). 스킬은 다시 추출. 호출부가 기록·commit."""
    resume.raw_text = version.raw_text
    if resume.source_type == "form":
        resume.structured = dict(version.structured or {})
    resume.total_years = version.total_years
    resume.target_position = version.target_position
    resume.extracted_skills = extract_skill_names(resume.raw_text)


def delete_versions_for(db, resume_id: int) -> None:
    """이력서 삭제 시 뒷정리."""
    db.execute(delete(ResumeVersion).where(ResumeVersion.resume_id == resume_id))


def copy_resume(resume: Resume, *, label: str) -> Resume:
    """같은 내용의 새 이력서 (버전 기록은 따라가지 않는다). 호출부가 add·commit."""
    return Resume(
        label=label,
        source_type=resume.source_type,
        raw_text=resume.raw_text,
        structured=dict(resume.structured or {}),
        extracted_skills=list(resume.extracted_skills or []),
        total_years=resume.total_years,
        total_years_confirmed=resume.total_years_confirmed,
        target_position=resume.target_position,
    )


@dataclass(frozen=True)
class DiffLine:
    kind: str  # "same" | "add" | "del" | "gap"
    text: str


def diff_lines(old: str, new: str, *, context: int = 2) -> list[DiffLine]:
    """줄 단위 비교 — 바뀐 줄 주변 `context` 줄만 남기고 나머지는 "gap" 한 줄로 접는다."""
    old_lines, new_lines = (old or "").splitlines(), (new or "").splitlines()
    out: list[DiffLine] = []
    groups = list(difflib.SequenceMatcher(None, old_lines, new_lines, autojunk=False).get_grouped_opcodes(context))
    for index, group in enumerate(groups):
        if index or group[0][1] > 0:
            out.append(DiffLine("gap", "…"))
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                out.extend(DiffLine("same", line) for line in old_lines[i1:i2])
                continue
            out.extend(DiffLine("del", line) for line in old_lines[i1:i2])
            out.extend(DiffLine("add", line) for line in new_lines[j1:j2])
        last_i2 = group[-1][2]
        is_last = index == len(groups) - 1
        if is_last and last_i2 < len(old_lines):
            out.append(DiffLine("gap", "…"))
    return out


def years_label(years: int | None) -> str:
    if years is None:
        return "미상"
    return "신입" if years == 0 else f"{years}년"


def _position_label(code: str) -> str:
    return POSITION.label_of(code) if code else "-"


def meta_changes(version: ResumeVersion, resume: Resume) -> list[tuple[str, str, str]]:
    """원문 밖의 필드 변화 — (항목, 버전 값, 현재 값)."""
    changes = []
    if version.total_years != resume.total_years:
        changes.append(("총 경력", years_label(version.total_years), years_label(resume.total_years)))
    if (version.target_position or "") != (resume.target_position or ""):
        changes.append(("희망 직무", _position_label(version.target_position), _position_label(resume.target_position)))
    return changes
