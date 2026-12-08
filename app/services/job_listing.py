"""공고 목록·대시보드의 정렬과 '종결된 공고' 판정.

라우터 두 곳(`jobs.list_jobs`, `analysis.dashboard`)이 같은 규칙을 쓰도록 모은
순수 함수들 — DB 접근 없음.
"""

from datetime import date

from app.enums import JOB_STATUS
from app.services.dates import parse_iso_date

# (코드, 라벨) — 첫 항목이 기본값.
SORT_CHOICES: list[tuple[str, str]] = [
    ("recent", "최근 등록순"),
    ("deadline", "마감 임박순"),
    ("company", "회사명순"),
]
DEFAULT_SORT = SORT_CHOICES[0][0]
_SORT_CODES = {code for code, _ in SORT_CHOICES}


def normalize_sort(value: str | None) -> str:
    return value if value in _SORT_CODES else DEFAULT_SORT


def _deadline_key(job, today: date) -> tuple:
    """마감 임박순: 남은 마감일(가까운 순) → 상시·미기재 → 이미 지난 마감(최근 순)."""
    due = parse_iso_date(job.deadline)
    if due is None:
        return (1, 0)
    days = (due - today).days
    return (0, days) if days >= 0 else (2, -days)


def sort_jobs(jobs: list, sort: str, *, today: date) -> list:
    """`jobs` 는 최근 등록순으로 들어온다고 가정 — 동점은 그 순서를 유지(stable sort)."""
    if sort == "deadline":
        return sorted(jobs, key=lambda j: _deadline_key(j, today))
    if sort == "company":
        # 회사명이 빈 공고는 맨 뒤로.
        return sorted(jobs, key=lambda j: (not (j.company or "").strip(), (j.company or "").strip().casefold()))
    return list(jobs)


def is_closed_job(job, *, today: date) -> bool:
    """매칭 대시보드에서 기본으로 숨길 공고.

    - 결과가 난 상태(`closed` 메타 — 불합격)
    - 아직 지원 전(`early` 메타)인데 마감일이 지난 공고 — 지원할 수 없다.
      지원한 뒤 마감일이 지난 공고는 진행 중일 수 있으니 숨기지 않는다.
    """
    member = JOB_STATUS.get(job.status or "")
    if member and member.meta.get("closed"):
        return True
    early = member is None or member.meta.get("early")
    due = parse_iso_date(job.deadline)
    return bool(early and due and due < today)
