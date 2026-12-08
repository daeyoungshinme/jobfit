"""공고별 지원 이벤트 로그 헬퍼.

`ApplicationEvent` 는 상태 스냅샷(JobPosting.status)만으로는 볼 수 없는 타임라인
— 상태 전이 이력과 면접 일정 — 을 남긴다. 순수 DB 헬퍼, 외부 호출 없음.
"""

from dataclasses import dataclass

from sqlalchemy import delete, select

from app.enums import JOB_STATUS
from app.models import ApplicationEvent
from app.services.dates import to_local_date


def events_for_job(db, job_id: int) -> list[ApplicationEvent]:
    return list(
        db.scalars(
            select(ApplicationEvent)
            .where(ApplicationEvent.job_id == job_id)
            .order_by(ApplicationEvent.created_at, ApplicationEvent.id)
        )
    )


def all_interview_events(db) -> list[ApplicationEvent]:
    """모든 공고의 면접 이벤트 (activity 리포트가 job_id 로 묶는다)."""
    return list(db.scalars(select(ApplicationEvent).where(ApplicationEvent.kind == "interview")))


def record_status_change(db, job, new_code: str) -> ApplicationEvent | None:
    """job.status 가 실제로 바뀔 때만 "status" 이벤트를 남긴다. 호출부가 commit."""
    old_code = job.status or ""
    if new_code == old_code:
        return None
    event = ApplicationEvent(
        job_id=job.id, kind="status", from_status=old_code, to_status=new_code
    )
    db.add(event)
    return event


def add_interview_event(db, job_id: int, event_at: str, detail: str) -> ApplicationEvent:
    event = ApplicationEvent(
        job_id=job_id, kind="interview", event_at=event_at, detail=detail
    )
    db.add(event)
    return event


def delete_interview_event(db, job_id: int, event_id: int) -> bool:
    """공고의 면접 일정 하나를 지운다. 상태 전이 기록은 이력이라 지우지 않는다.
    다른 공고의 이벤트 id 로는 지울 수 없다. 호출부가 commit."""
    result = db.execute(
        delete(ApplicationEvent).where(
            ApplicationEvent.id == event_id,
            ApplicationEvent.job_id == job_id,
            ApplicationEvent.kind == "interview",
        )
    )
    return result.rowcount > 0


def delete_events_for_job(db, job_id: int) -> None:
    """공고 삭제 시 정리 — 무결성 강제가 아니라 뒷정리용."""
    db.execute(delete(ApplicationEvent).where(ApplicationEvent.job_id == job_id))


@dataclass
class TimelineEntry:
    kind: str
    label: str
    detail: str
    at: str  # 표시용 날짜 문자열 (created_at 날짜 또는 event_at)
    event_id: int = 0
    deletable: bool = False  # 면접 일정만 사용자가 지울 수 있다


def timeline(events: list[ApplicationEvent]) -> list[TimelineEntry]:
    """이벤트 목록을 사람이 읽는 타임라인 항목으로."""
    out: list[TimelineEntry] = []
    for event in events:
        local = to_local_date(event.created_at)
        stamp = local.isoformat() if local else ""
        if event.kind == "status":
            frm = JOB_STATUS.label_of(event.from_status) if event.from_status else "(없음)"
            to = JOB_STATUS.label_of(event.to_status)
            out.append(TimelineEntry("status", f"{frm} → {to}", "", stamp))
        elif event.kind == "interview":
            out.append(TimelineEntry(
                "interview", "면접 일정", event.detail, event.event_at or stamp,
                event_id=event.id, deletable=True,
            ))
        else:
            out.append(TimelineEntry("note", "메모", event.detail, stamp))
    return out
