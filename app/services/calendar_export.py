"""면접 일정 → iCalendar(.ics, RFC 5545) 변환.

구글 캘린더·아웃룩·애플 캘린더 어디서나 "가져오기"로 열 수 있는 표준 파일을
만든다. 외부 캘린더 API 를 호출하지 않는다 — 파일을 내려받아 사용자가 직접 연다.

- 면접은 날짜(`event_at`)만 저장하므로 기본은 **종일 일정**. 메모에 시각이 있으면
  ("14:00", "오후 2시 30분") 1시간짜리 시간 일정으로 만든다. 시각은 타임존 없는
  floating time 이라 캘린더 앱이 사용자 현지 시각으로 해석한다(로컬 앱이라 충분).
- UID 가 이벤트 id 로 고정이라, 같은 파일을 다시 가져오면 캘린더 앱이 새로 만들지
  않고 기존 일정을 갱신한다.
- 하루 전 알림(VALARM)을 넣는다 — 시간 일정은 정확히 24시간 전, 종일 일정은
  전날 오전 9시(시작 00:00 기준 -15시간; 자정 알림은 쓸모가 없다).
"""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from app.services.dates import parse_iso_date

PRODID = "-//JobFit//Interview Export//KO"
_UID_DOMAIN = "jobfit.local"
INTERVIEW_DURATION = timedelta(hours=1)

# "14:00", "9:30" / "오후 2시", "오전 10시 30분", "2시반".
_CLOCK = re.compile(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?!\d)")
# "3시간"(소요 시간)은 시각이 아니다.
_KOREAN_TIME = re.compile(r"(오전|오후)?\s*(?<!\d)(\d{1,2})\s*시(?!간)\s*(?:(\d{1,2})\s*분|(반))?")
# 오전/오후 없이 "3시" 라고 쓰면 면접 시간대상 오후로 본다 (새벽 3시 면접은 없다).
_ASSUME_PM_HOURS = range(1, 8)


def parse_time_hint(text: str) -> tuple[int, int] | None:
    """메모에서 (시, 분)을 찾는다. 없거나 애매하면 None."""
    text = text or ""
    if match := _CLOCK.search(text):
        return int(match.group(1)), int(match.group(2))
    if match := _KOREAN_TIME.search(text):
        meridiem, hour = match.group(1), int(match.group(2))
        minute = 30 if match.group(4) else int(match.group(3) or 0)
        if hour > 23 or minute > 59 or (meridiem and not 1 <= hour <= 12):
            return None
        if (meridiem == "오후" and hour < 12) or (meridiem is None and hour in _ASSUME_PM_HOURS):
            hour += 12
        elif meridiem == "오전" and hour == 12:
            hour = 0
        return hour, minute
    return None


@dataclass(frozen=True)
class InterviewEntry:
    event_id: int
    day: date
    detail: str
    title: str
    company: str
    url: str
    job_link: str  # JobFit 공고 상세 (로컬 주소)


def entries_from(events, jobs_by_id: dict, *, base_url: str) -> list[InterviewEntry]:
    """면접 이벤트 + 공고 → 내보낼 항목 (날짜 순). 날짜가 잘못됐거나 공고가 지워진 이벤트는 뺀다."""
    out = []
    for event in events:
        day = parse_iso_date(event.event_at)
        job = jobs_by_id.get(event.job_id)
        if day is None or job is None:
            continue
        out.append(InterviewEntry(
            event_id=event.id, day=day, detail=event.detail or "",
            title=job.title or "", company=job.company or "", url=job.url or "",
            job_link=f"{base_url.rstrip('/')}/jobs/{job.id}",
        ))
    out.sort(key=lambda e: (e.day, e.event_id))
    return out


def _escape(text: str) -> str:
    return (
        text.replace("\\", "\\\\").replace(";", r"\;").replace(",", r"\,")
        .replace("\r\n", "\n").replace("\n", r"\n")
    )


def _fold(line: str) -> str:
    """75 옥텟 넘는 줄 접기 — UTF-8 한글이 바이트 중간에서 잘리지 않게 문자 단위로."""
    out, current, size = [], "", 0
    for char in line:
        width = len(char.encode("utf-8"))
        if size + width > 75:
            out.append(current)
            current, size = " ", 1
        current += char
        size += width
    out.append(current)
    return "\r\n".join(out)


def _summary(entry: InterviewEntry) -> str:
    who = " ".join(part for part in (entry.company, entry.title) if part)
    return f"면접: {who}" if who else "면접"


def build_ics(entries: list[InterviewEntry], *, now: datetime | None = None) -> str:
    stamp = (now or datetime.now(UTC)).astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{PRODID}",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:JobFit 면접 일정",
    ]
    for entry in entries:
        time_hint = parse_time_hint(entry.detail)
        if time_hint:
            start = datetime.combine(entry.day, datetime.min.time()).replace(hour=time_hint[0], minute=time_hint[1])
            end = start + INTERVIEW_DURATION
            when = [f"DTSTART:{start:%Y%m%dT%H%M%S}", f"DTEND:{end:%Y%m%dT%H%M%S}"]
            trigger = "-P1D"
        else:
            when = [
                f"DTSTART;VALUE=DATE:{entry.day:%Y%m%d}",
                f"DTEND;VALUE=DATE:{entry.day + timedelta(days=1):%Y%m%d}",
            ]
            trigger = "-PT15H"
        description = "\n".join(part for part in (
            entry.detail,
            f"원본 공고: {entry.url}" if entry.url else "",
            f"JobFit: {entry.job_link}",
        ) if part)
        lines += [
            "BEGIN:VEVENT",
            f"UID:jobfit-interview-{entry.event_id}@{_UID_DOMAIN}",
            f"DTSTAMP:{stamp}",
            *when,
            f"SUMMARY:{_escape(_summary(entry))}",
            f"DESCRIPTION:{_escape(description)}",
        ]
        if entry.url:
            lines.append(f"URL:{entry.url}")
        lines += [
            "BEGIN:VALARM",
            "ACTION:DISPLAY",
            f"DESCRIPTION:{_escape('내일 ' + _summary(entry))}",
            f"TRIGGER:{trigger}",
            "END:VALARM",
            "END:VEVENT",
        ]
    lines.append("END:VCALENDAR")
    return "\r\n".join(_fold(line) for line in lines) + "\r\n"
