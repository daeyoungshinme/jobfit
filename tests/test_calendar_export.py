"""면접 일정 ICS 내보내기 — 시각 추출, RFC 5545 형식, 라우트."""

from datetime import UTC, date, datetime, timedelta

import pytest

from app.services import application_log
from app.services.calendar_export import InterviewEntry, build_ics, entries_from, parse_time_hint
from app.services.dates import today_local

NOW = datetime(2026, 12, 8, 3, 0, tzinfo=UTC)


def _entry(**overrides):
    fields = {
        "event_id": 7, "day": date(2026, 12, 20), "detail": "1차 기술 면접", "title": "백엔드 개발자",
        "company": "토스", "url": "https://www.wanted.co.kr/wd/1", "job_link": "http://127.0.0.1:8100/jobs/3",
    }
    fields.update(overrides)
    return InterviewEntry(**fields)


def _unfold(ics: str) -> str:
    return ics.replace("\r\n ", "")


# --- 시각 추출 -----------------------------------------------------------------

@pytest.mark.parametrize(
    "text, expected",
    [
        ("1차 면접 14:00 화상", (14, 0)),
        ("9:30 대면", (9, 30)),
        ("오후 2시 면접", (14, 0)),
        ("오후 2시 30분", (14, 30)),
        ("오전 10시", (10, 0)),
        ("오후 12시", (12, 0)),
        ("오전 12시", (0, 0)),
        ("3시반 코딩테스트", (15, 30)),  # 오전/오후 없는 1~7시는 오후
        ("10시 대면 면접", (10, 0)),
        ("면접 3시간 소요", None),
        ("14시", (14, 0)),
        ("1차 기술 면접 (화상)", None),
        ("", None),
        ("오후 15시", None),
        ("2026-12-20 면접", None),
    ],
)
def test_parse_time_hint(text, expected):
    assert parse_time_hint(text) == expected


# --- ICS 형식 -----------------------------------------------------------------

def test_all_day_event_structure():
    ics = build_ics([_entry()], now=NOW)
    assert ics.startswith("BEGIN:VCALENDAR\r\n")
    assert ics.endswith("END:VCALENDAR\r\n")
    assert "\n" not in ics.replace("\r\n", "")  # 줄바꿈은 전부 CRLF
    text = _unfold(ics)
    assert "UID:jobfit-interview-7@jobfit.local" in text
    assert "DTSTAMP:20261208T030000Z" in text
    assert "DTSTART;VALUE=DATE:20261220" in text
    assert "DTEND;VALUE=DATE:20261221" in text
    assert "SUMMARY:면접: 토스 백엔드 개발자" in text
    assert "URL:https://www.wanted.co.kr/wd/1" in text
    assert "TRIGGER:-PT15H" in text  # 종일 일정은 전날 오전 9시 알림


def test_timed_event_when_detail_has_time():
    text = _unfold(build_ics([_entry(detail="오후 2시 30분 최종 면접")], now=NOW))
    assert "DTSTART:20261220T143000" in text
    assert "DTEND:20261220T153000" in text
    assert "TRIGGER:-P1D" in text


def test_text_is_escaped():
    text = _unfold(build_ics([_entry(detail="면접; 준비물, 노트북\\신분증\n2층")], now=NOW))
    assert r"DESCRIPTION:면접\; 준비물\, 노트북\\신분증\n2층\n원본 공고:" in text


def test_long_lines_are_folded_within_75_octets():
    ics = build_ics([_entry(detail="아주 긴 면접 메모 " * 30, company="주식회사 매우긴이름의회사")], now=NOW)
    for line in ics.split("\r\n"):
        assert len(line.encode("utf-8")) <= 75
    assert "아주 긴 면접 메모 " * 30 in _unfold(ics).replace(r"\n", "\n")


def test_empty_calendar_is_valid():
    ics = build_ics([], now=NOW)
    assert "BEGIN:VEVENT" not in ics
    assert ics.count("BEGIN:VCALENDAR") == 1


class _Event:
    def __init__(self, id, job_id, event_at, detail=""):
        self.id, self.job_id, self.event_at, self.detail = id, job_id, event_at, detail


class _Job:
    def __init__(self, id):
        self.id, self.title, self.company, self.url = id, f"공고{id}", "회사", ""


def test_entries_skip_bad_dates_and_deleted_jobs_and_sort():
    events = [_Event(1, 1, "2026-12-30"), _Event(2, 1, "2026-02-30"), _Event(3, 99, "2026-12-10"),
              _Event(4, 2, "2026-12-09")]
    entries = entries_from(events, {1: _Job(1), 2: _Job(2)}, base_url="http://127.0.0.1:8100/")
    assert [e.event_id for e in entries] == [4, 1]
    assert entries[0].job_link == "http://127.0.0.1:8100/jobs/2"


# --- 라우트 -------------------------------------------------------------------

def _interview(db_session, job_id, day: date, detail="면접"):
    event = application_log.add_interview_event(db_session, job_id, day.isoformat(), detail)
    db_session.commit()
    return event


def test_export_all_upcoming_interviews(client, db_session, job_factory):
    job = job_factory(title="데이터 엔지니어", company="바로팜")
    today = today_local()
    _interview(db_session, job.id, today + timedelta(days=3), "오후 2시")
    _interview(db_session, job.id, today - timedelta(days=3), "지난 면접")

    response = client.get("/export/interviews.ics")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/calendar")
    assert "attachment" in response.headers["content-disposition"]
    text = _unfold(response.text)
    assert text.count("BEGIN:VEVENT") == 1
    assert "SUMMARY:면접: 바로팜 데이터 엔지니어" in text
    assert f"JobFit: http://testserver/jobs/{job.id}" in text

    assert _unfold(client.get("/export/interviews.ics", params={"scope": "all"}).text).count("BEGIN:VEVENT") == 2


def test_export_single_interview(client, db_session, job_factory):
    job = job_factory()
    event = _interview(db_session, job.id, date(2026, 12, 20))
    response = client.get(f"/export/interviews/{event.id}.ics")
    assert response.status_code == 200
    assert 'filename="jobfit-interview-20261220.ics"' in response.headers["content-disposition"]
    assert f"UID:jobfit-interview-{event.id}@jobfit.local" in response.text


def test_export_single_rejects_missing_or_status_event(client, db_session, job_factory):
    job = job_factory()
    status_event = application_log.record_status_change(db_session, job, "applied")
    db_session.commit()
    assert client.get("/export/interviews/9999.ics").status_code == 404
    assert client.get(f"/export/interviews/{status_event.id}.ics").status_code == 404


def test_links_on_job_detail_and_activity(client, db_session, job_factory):
    job = job_factory()
    event = _interview(db_session, job.id, today_local() + timedelta(days=1))
    assert f'href="/export/interviews/{event.id}.ics"' in client.get(f"/jobs/{job.id}").text
    assert 'href="/export/interviews.ics"' in client.get("/analysis/activity").text
