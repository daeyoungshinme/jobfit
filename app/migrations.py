"""Schema + one-off data migrations for jobfit.db.

This project has no dedicated migration tool. Instead:

- **Column additions** are detected and `ALTER TABLE`d in at startup by
  `_migrate_table_columns`, driven by `_JOB_POSTING_NEW_COLUMNS` /
  `_RESUME_NEW_COLUMNS`. Idempotent, no flag needed.
- **One-off data migrations** (`_migrate_enum_codes`, `_reparse_all_job_postings`,
  …) run exactly once per database, each guarded by its own "done" flag in the
  `schema_meta` table via `_run_data_migrations`.

`run_migrations()` is the single entry point; `db.init_db()` calls it right
after `Base.metadata.create_all`.

Engine/session are read live off `app.db` (`db.engine`, `db.SessionLocal`) so
tests can point them at a throwaway database with `monkeypatch.setattr`.
Model / service imports stay function-local to keep `app.db` importable before
`app.models` exists (see the module-load ordering note in `app/db.py`).
"""

import hashlib

from sqlalchemy import text

from app import db
from app.enums import JOB_STATUS_DEFAULT

logger = db.logger

# (column, DDL type, default literal) for JobPosting columns added after the
# table was first created. The default literal is inserted verbatim into the
# ALTER TABLE statement, so it must match the column's DDL type (e.g. "0" for
# an INTEGER column, "''" for TEXT/VARCHAR).
_JOB_POSTING_NEW_COLUMNS = [
    ("address", "VARCHAR(300)", "''"),
    ("main_tasks", "TEXT", "''"),
    ("required_text", "TEXT", "''"),
    ("preferred_text", "TEXT", "''"),
    ("source_site", "VARCHAR(100)", "''"),
    ("status", "VARCHAR(20)", f"'{JOB_STATUS_DEFAULT}'"),
    ("applied_via", "VARCHAR(30)", "''"),
    ("applied_at", "VARCHAR(10)", "''"),
    ("applied_resume_id", "INTEGER", "0"),
    ("memo", "TEXT", "''"),
    ("is_inbound", "BOOLEAN", "0"),
    ("sections_detected", "BOOLEAN", "0"),
    # SQLite 는 ALTER ADD COLUMN 에 CURRENT_TIMESTAMP 기본값을 못 쓴다 — NULL 로
    # 추가하고 _backfill_updated_at() 이 기존 행을 created_at 으로 채운다.
    ("updated_at", "DATETIME", "NULL"),
    ("employment_type", "VARCHAR(20)", "''"),
    ("remote_policy", "VARCHAR(20)", "''"),
    ("salary_text", "VARCHAR(200)", "''"),
    ("deadline", "VARCHAR(20)", "''"),
    ("benefits_text", "TEXT", "''"),
    ("process_text", "TEXT", "''"),
]

# NOTE: an older jobfit.db may still carry a physical "benefits" column from a
# previous release. SQLite can't drop columns without a table rebuild, so the
# column is left in place and simply ignored — the model no longer maps it.

# Same pattern as _JOB_POSTING_NEW_COLUMNS, for the `resumes` table.
_RESUME_NEW_COLUMNS: list[tuple[str, str, str]] = [
    ("total_years", "INTEGER", "NULL"),  # NULL = 경력 미상
    ("target_position", "VARCHAR(50)", "''"),
    ("total_years_confirmed", "BOOLEAN", "0"),  # 기존 행은 추측값으로 본다
]


def _migrate_table_columns(table_name: str, columns: list[tuple[str, str, str]]) -> None:
    """Add any columns in `columns` missing from `table_name` in an existing jobfit.db.

    `columns` is a list of (column, DDL type, default literal) tuples, e.g.
    _JOB_POSTING_NEW_COLUMNS. The default literal is inserted verbatim into
    the ALTER TABLE statement, so it must match the column's DDL type (e.g.
    "0" for an INTEGER column, "''" for TEXT/VARCHAR).

    Idempotent — only ALTERs columns that are actually missing. Reused for any
    table that grows new columns after its initial release; see
    _JOB_POSTING_NEW_COLUMNS / _RESUME_NEW_COLUMNS for the pattern.
    """
    with db.engine.connect() as conn:
        existing = {row[1] for row in conn.execute(text(f"PRAGMA table_info({table_name})"))}
        added = False
        for column, ddl_type, default in columns:
            if column not in existing:
                conn.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {column} {ddl_type} DEFAULT {default}"))
                added = True
        if added:
            conn.commit()


def _ensure_schema_meta_table() -> None:
    """Create the key/value table that tracks which one-off data migrations
    have already run."""
    with db.engine.begin() as conn:
        conn.execute(
            text("CREATE TABLE IF NOT EXISTS schema_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        )


def _get_meta(key: str) -> str | None:
    with db.engine.connect() as conn:
        row = conn.execute(text("SELECT value FROM schema_meta WHERE key = :k"), {"k": key}).first()
    return row[0] if row else None


def _set_meta(key: str, value: str) -> None:
    with db.engine.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO schema_meta (key, value) VALUES (:k, :v) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
            ),
            {"k": key, "v": value},
        )


def _reparse_all_job_postings() -> None:
    """Re-parse every posting's raw_text and (re)fill everything the parser and
    the field guesser derive from it: the section fields + skills, the
    sections_detected flag, and any still-empty best-effort field
    (address / source_site / employment_type / remote_policy / deadline /
    salary_text).

    Consolidates what used to be three separate startup passes
    (_backfill_job_postings, _backfill_sections_detected, _backfill_job_extras),
    each of which re-parsed the same raw_text. Runs once, guarded by a
    schema_meta flag in _run_data_migrations. Parsing is deterministic so a
    re-run is harmless.

    Each row is committed on its own: a single pathological raw_text must not
    abort startup or drag the rows already parsed back down with it, so
    failures are rolled back, logged, and skipped — not raised.
    """
    from sqlalchemy import select

    from app.models import JobPosting
    from app.services.job_parser import (
        apply_parsed_sections,
        guess_posting_fields,
        guess_source_site,
        parse_job_posting,
    )

    session = db.SessionLocal()
    try:
        ids = list(session.scalars(select(JobPosting.id).where(JobPosting.raw_text != "")))
        for job_id in ids:
            job = session.get(JobPosting, job_id)
            try:
                apply_parsed_sections(job, parse_job_posting(job.raw_text))
                guessed = guess_posting_fields(job.raw_text)
                job.address = job.address or guessed.address
                job.source_site = job.source_site or guess_source_site(job.url)
                job.employment_type = job.employment_type or guessed.employment_type
                job.remote_policy = job.remote_policy or guessed.remote_policy
                job.deadline = job.deadline or guessed.deadline
                job.salary_text = job.salary_text or guessed.salary_text
                session.commit()
            except Exception:
                session.rollback()
                logger.warning("job_posting %s 백필 실패 — 건너뜁니다", job_id, exc_info=True)
    finally:
        session.close()


def _migrate_enum_codes() -> None:
    """Convert Korean-label enum values stored before app/enums.py existed to
    their ascii codes (status/position/experience_level/applied_via). Values
    that don't resolve to a known code or label — free-form experience ranges
    like "2~8년" — are left untouched and logged.
    """
    from sqlalchemy import select, update

    from app.enums import APPLY_CHANNEL, EXPERIENCE_LEVEL, JOB_STATUS, POSITION
    from app.models import JobPosting

    field_enums = {
        "status": JOB_STATUS,
        "position": POSITION,
        "experience_level": EXPERIENCE_LEVEL,
        "applied_via": APPLY_CHANNEL,
    }
    session = db.SessionLocal()
    try:
        for field, enum_set in field_enums.items():
            col = getattr(JobPosting, field)
            for (value,) in session.execute(select(col).distinct()):
                if not value:
                    continue
                code = enum_set.normalize(value)
                if code is None:
                    # experience_level 은 "3년 이상"·"2~8년" 같은 자유 입력 범위가
                    # 정상이므로 INFO, 나머지 필드의 미상 값은 의심스러우니 WARNING.
                    level = logger.info if field == "experience_level" else logger.warning
                    level("job_postings.%s 값 %r 은 알려진 코드/라벨이 아님 — 그대로 둡니다", field, value)
                elif code != value:
                    session.execute(update(JobPosting).where(col == value).values({field: code}))
        session.commit()
    finally:
        session.close()


def _backfill_updated_at() -> None:
    """New job_postings.updated_at rows land as NULL (SQLite ALTER limitation);
    seed them from created_at so existing postings aren't all "never updated"."""
    with db.engine.begin() as conn:
        conn.execute(
            text("UPDATE job_postings SET updated_at = created_at WHERE updated_at IS NULL")
        )


def _backfill_resume_career() -> None:
    """이력서 원문에서 총 경력 연차(total_years)와 목표 직무(target_position)를
    추측해 채운다 — 해당 컬럼 도입 전에 저장된 이력서용. 행 단위로 격리한다."""
    from sqlalchemy import select

    from app.models import Resume
    from app.services.job_parser import guess_position_code
    from app.services.profile_exporter import guess_total_years

    session = db.SessionLocal()
    try:
        ids = list(session.scalars(select(Resume.id).where(Resume.raw_text != "")))
        for resume_id in ids:
            resume = session.get(Resume, resume_id)
            try:
                # 미상(None)만 채운다 — 0 은 '신입' 이라는 값이다.
                if resume.total_years is None:
                    guessed = guess_total_years(resume.raw_text)
                    if guessed is not None:
                        resume.total_years = guessed
                if not resume.target_position:
                    resume.target_position = guess_position_code(resume.label, resume.raw_text)
                session.commit()
            except Exception:
                session.rollback()
                logger.warning(
                    "resume %s 경력정보 백필 실패 — 건너뜁니다", resume_id, exc_info=True
                )
    finally:
        session.close()


def analysis_rules_fingerprint() -> str:
    """파서 규칙 버전 + 스킬 사전 내용 해시. 둘 중 하나라도 바뀌면 저장된 분석 결과
    (공고 섹션·스킬, 이력서 스킬)가 현재 규칙과 어긋난 것이다."""
    from app.services.job_parser import PARSER_RULES_VERSION
    from app.services.skill_extractor import DICTIONARY_PATH

    digest = hashlib.sha256(DICTIONARY_PATH.read_bytes()).hexdigest()[:16]
    return f"{PARSER_RULES_VERSION}:{digest}"


# 규칙 재적용 때 비어 있으면 새 추측으로 채우는 공고 필드 (값이 있으면 사용자 판단으로 존중).
_GUESS_FILL_FIELDS = ("position", "address", "employment_type", "remote_policy", "deadline", "salary_text")


def _reapply_analysis_rules() -> None:
    """저장된 원문으로 공고의 섹션·스킬과 이력서의 extracted_skills 를 다시 계산한다.

    사용자가 입력/수정하는 필드(제목·회사·경력·마감일·total_years 등)는 값이 있으면
    건드리지 않는다 — 규칙이 바뀌어도 사용자 판단을 덮어쓰지 않도록. 다만 등록 때
    추측했어야 할 필드(`_GUESS_FILL_FIELDS`)가 **비어 있으면** 새 규칙의 추측으로
    채운다(연도 없는 마감일은 공고 등록일 기준). Core UPDATE 로
    `updated_at` 을 그대로 두어, 규칙 갱신이 "사용자가 최근 수정함"으로 보이지 않게
    한다. 행 단위로 격리해 불량 원문 한 건이 기동을 막지 못한다.
    """
    from types import SimpleNamespace

    from sqlalchemy import select, update

    from app.models import JobPosting, Resume
    from app.services.dates import to_local_date
    from app.services.job_parser import (
        apply_parsed_sections,
        guess_posting_fields,
        normalize_newlines,
        parse_job_posting,
    )
    from app.services.skill_extractor import extract_skill_names

    columns = [JobPosting.id, JobPosting.raw_text, JobPosting.created_at]
    columns += [getattr(JobPosting, name) for name in _GUESS_FILL_FIELDS]
    session = db.SessionLocal()
    try:
        for job_id, raw_text, created_at, *current in session.execute(select(*columns)).all():
            try:
                raw_text = normalize_newlines(raw_text or "")
                fields = SimpleNamespace()
                apply_parsed_sections(fields, parse_job_posting(raw_text))
                empty = [name for name, value in zip(_GUESS_FILL_FIELDS, current, strict=True) if not value]
                if empty and raw_text:
                    guessed = guess_posting_fields(raw_text, today=to_local_date(created_at))
                    for name in empty:
                        setattr(fields, name, getattr(guessed, name))
                session.execute(
                    update(JobPosting)
                    .where(JobPosting.id == job_id)
                    .values(**vars(fields), updated_at=JobPosting.updated_at)
                )
                session.commit()
            except Exception:
                session.rollback()
                logger.warning("job_posting %s 분석 규칙 재적용 실패 — 건너뜁니다", job_id, exc_info=True)
        for resume_id, raw_text in session.execute(select(Resume.id, Resume.raw_text)).all():
            try:
                session.execute(
                    update(Resume)
                    .where(Resume.id == resume_id)
                    .values(extracted_skills=extract_skill_names(raw_text or ""), updated_at=Resume.updated_at)
                )
                session.commit()
            except Exception:
                session.rollback()
                logger.warning("resume %s 분석 규칙 재적용 실패 — 건너뜁니다", resume_id, exc_info=True)
    finally:
        session.close()


def _relax_not_null(table_name: str, column: str) -> None:
    """`column` 이 NOT NULL 로 만들어진 테이블을 현재 모델 정의로 다시 만든다.

    SQLite 는 제약을 ALTER 로 바꿀 수 없어 표준 절차(이름 바꾸기 → 새로 만들기 →
    공통 컬럼 복사 → 옛 테이블 삭제)를 쓴다. 이미 NULL 허용이면 아무것도 안 한다.
    옛 테이블에만 있는 컬럼은 버려진다(모델이 매핑하지 않는 컬럼).
    """
    from app.db import Base

    with db.engine.begin() as conn:
        info = list(conn.execute(text(f"PRAGMA table_info({table_name})")))
        if not any(row[1] == column and row[3] for row in info):
            return
        old = f"{table_name}__old"
        conn.execute(text(f"ALTER TABLE {table_name} RENAME TO {old}"))
        # 인덱스는 이름째 옛 테이블을 따라가므로, 새 테이블이 같은 이름으로 만들기 전에 지운다.
        indexes = conn.execute(text(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = :t AND sql IS NOT NULL"
        ), {"t": old})
        for (index_name,) in list(indexes):
            conn.execute(text(f'DROP INDEX "{index_name}"'))
        table = Base.metadata.tables[table_name]
        table.create(conn)
        shared = [c.name for c in table.columns if c.name in {row[1] for row in info}]
        cols = ", ".join(f'"{name}"' for name in shared)
        conn.execute(text(f"INSERT INTO {table_name} ({cols}) SELECT {cols} FROM {old}"))
        conn.execute(text(f"DROP TABLE {old}"))


def _mark_unknown_total_years() -> None:
    """total_years 가 NULL 을 허용하기 전의 0 은 '신입' 이 아니라 '못 찾음' 이었을 수 있다.
    원문에서 경력 연차를 못 찾고 "신입" 언급도 없는 이력서의 0 만 미상(NULL)으로 돌린다
    — 사용자가 신입이라 0 을 넣었다면 원문에 대개 "신입" 이 있다."""
    from sqlalchemy import select

    from app.models import Resume
    from app.services.profile_exporter import guess_total_years

    session = db.SessionLocal()
    try:
        for resume in session.scalars(select(Resume).where(Resume.total_years == 0)):
            raw = resume.raw_text or ""
            if guess_total_years(raw) is None and "신입" not in raw:
                # Core UPDATE — 사용자 편집이 아니므로 updated_at 을 건드리지 않는다.
                table = Resume.__table__
                session.execute(
                    table.update().where(table.c.id == resume.id)
                    # Core UPDATE 에도 onupdate 가 붙으므로 updated_at 을 현재 값으로 고정한다.
                    .values(total_years=None, updated_at=table.c.updated_at)
                )
        session.commit()
    finally:
        session.close()


def _run_data_migrations() -> None:
    """One-off data migrations, each guarded by its own schema_meta flag so it
    runs exactly once per database. Add a new step as another
    `if _get_meta(...) != "done": ...; _set_meta(...)` block."""
    if _get_meta("enum_codes_migrated") != "done":
        _migrate_enum_codes()
        _set_meta("enum_codes_migrated", "done")
    # v2 replaces three older passes (job_postings_backfilled /
    # sections_detected_backfilled / job_extras_backfilled) that each re-parsed
    # raw_text. A DB that already ran all three has nothing left to do, so just
    # adopt the v2 flag — re-parsing would only churn updated_at (onupdate=_now)
    # on rows whose fresh parse now differs from what's stored.
    if _get_meta("job_postings_reparsed_v2") != "done":
        _legacy_reparse_flags = (
            "job_postings_backfilled",
            "sections_detected_backfilled",
            "job_extras_backfilled",
        )
        if not all(_get_meta(f) == "done" for f in _legacy_reparse_flags):
            _reparse_all_job_postings()
        _set_meta("job_postings_reparsed_v2", "done")
    if _get_meta("job_updated_at_backfilled") != "done":
        _backfill_updated_at()
        _set_meta("job_updated_at_backfilled", "done")
    # 경력 미상(NULL) 도입 — 새로 만든 DB 는 NOT NULL 로 생성됐을 수 있어 먼저 완화한다.
    # 아래 경력 백필이 미상(None)을 쓸 수 있어야 하므로 그보다 먼저 돈다.
    if _get_meta("resume_total_years_nullable") != "done":
        _relax_not_null("resumes", "total_years")
        _relax_not_null("resume_versions", "total_years")
        _mark_unknown_total_years()
        _set_meta("resume_total_years_nullable", "done")
    if _get_meta("resume_career_backfilled") != "done":
        _backfill_resume_career()
        _set_meta("resume_career_backfilled", "done")
    # 일회성 플래그가 아니라 지문 비교 — 파서 규칙이나 스킬 사전이 바뀔 때마다 1회.
    fingerprint = analysis_rules_fingerprint()
    if _get_meta("analysis_rules_fingerprint") != fingerprint:
        _reapply_analysis_rules()
        _set_meta("analysis_rules_fingerprint", fingerprint)


def run_migrations() -> None:
    """Add missing columns, then run any pending one-off data migrations.
    Assumes `Base.metadata.create_all` has already created the base tables."""
    _ensure_schema_meta_table()
    _migrate_table_columns("job_postings", _JOB_POSTING_NEW_COLUMNS)
    _migrate_table_columns("resumes", _RESUME_NEW_COLUMNS)
    _run_data_migrations()
