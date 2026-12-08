"""ISO 날짜(YYYY-MM-DD) 문자열 헬퍼 — 공용.

사용자 입력 날짜(지원일·면접일·마감일)는 다른 폼 필드처럼 문자열로 저장하므로
(`models.py` 참고), 폼 검증부는 형식을, 집계/표시부는 파싱을 각자 하던 것을 한
곳으로 모은다.
"""

import re
from datetime import UTC, date, datetime

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def is_iso_date(value: str) -> bool:
    """'YYYY-MM-DD' 모양이면서 실제 존재하는 날짜면 True. "2025-02-30" 처럼 모양만
    맞는 값을 저장하면 집계(parse_iso_date)에서 조용히 사라지므로 입력 단계에서 막는다."""
    return bool(_ISO_DATE_RE.match(value or "")) and parse_iso_date(value) is not None


def today_local() -> date:
    """사용자 기준 '오늘'. JobFit 은 사용자 PC 에서 도는 로컬 서버라 서버 로컬 시간이
    곧 사용자 시간이다 — 사용자가 입력한 지원일·면접일·마감일(로컬 날짜)과 비교할
    기준일로 UTC 날짜를 쓰면 KST 00~09시에 하루가 어긋난다."""
    return date.today()


def to_local_date(moment: datetime | None) -> date | None:
    """네이티브 UTC 타임스탬프(`models._now()`) → 로컬 날짜."""
    if moment is None:
        return None
    return moment.replace(tzinfo=UTC).astimezone().date()


def to_local_datetime(moment: datetime | None) -> datetime | None:
    """네이티브 UTC 타임스탬프 → 로컬 시각 (같은 날 여러 번 생기는 기록 표시용)."""
    if moment is None:
        return None
    return moment.replace(tzinfo=UTC).astimezone()


def parse_iso_date(value: str | None) -> date | None:
    """'YYYY-MM-DD' → date, 비었거나 문자열이 아니거나 해석 불가면 None."""
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None
