from app.models import JobPosting, Resume
from app.services.interview_prep import _CATEGORY_ORDER, build_interview_prep


def _make_job(*, required=None, preferred=None, position="backend", main_tasks="", experience_level="y3_5"):
    job = JobPosting(
        title="테스트 공고",
        company="테스트회사",
        position=position,
        raw_text="",
        main_tasks=main_tasks,
        experience_level=experience_level,
        required_skills=required or [],
        preferred_skills=preferred or [],
    )
    job.id = 1
    return job


def _make_resume(*, skills=None, projects="", career="Python 백엔드 3년", source_type="form", raw_text=None):
    structured = {"career": career, "projects": projects, "education": "", "skills_text": ", ".join(skills or [])}
    return Resume(
        label="테스트 이력서",
        source_type=source_type,
        raw_text=raw_text if raw_text is not None else f"[경력]\n{career}\n\n[프로젝트]\n{projects}\n\n[학력]\n\n[기술 스택]\n",
        structured=structured if source_type == "form" else {"original_filename": "r.pdf"},
        extracted_skills=skills or [],
    )


def _group(prep, category):
    return next((g for g in prep.groups if g.category == category), None)


def test_matched_skill_produces_tech_deep_question():
    job = _make_job(required=["Kafka"])
    prep = build_interview_prep(_make_resume(skills=["Kafka"]), job)
    tech = _group(prep, "기술 심화")
    assert tech is not None
    assert any("Kafka" in q.question for q in tech.questions)


def test_missing_required_produces_gap_question_and_study_topic():
    job = _make_job(required=["Kafka"])
    prep = build_interview_prep(_make_resume(skills=[]), job)

    gap = _group(prep, "갭 대응")
    assert gap is not None
    assert any("Kafka" in q.question for q in gap.questions)

    assert any(t.priority == "높음" and "Kafka" in t.title for t in prep.study_topics)


def test_main_tasks_bullets_become_role_fit_questions():
    job = _make_job(required=["Python"], main_tasks="- 결제 시스템 개발\n- 정산 배치 운영")
    prep = build_interview_prep(_make_resume(skills=["Python"]), job)
    role_fit = _group(prep, "직무 적합성")
    assert role_fit is not None
    assert any("결제 시스템 개발" in q.question for q in role_fit.questions)


def test_position_study_topics_from_guide():
    job = _make_job(required=["Python"], position="backend")
    prep = build_interview_prep(_make_resume(skills=["Python"]), job)
    assert any(t.source.startswith("직무 공통") for t in prep.study_topics)


def test_position_gita_and_skill_less_job_do_not_crash():
    job = _make_job(required=[], preferred=[], position="other", main_tasks="")
    prep = build_interview_prep(_make_resume(skills=[]), job)
    assert prep.groups  # 최소 한 그룹(인성·행동)은 존재
    assert prep.match is not None and prep.match.has_skill_data is False


def test_file_resume_project_section_is_scanned():
    resume = _make_resume(
        source_type="file",
        raw_text="프로젝트\n결제 게이트웨이 구축 및 운영\n\n학력\nOO대 졸업",
        skills=["Python"],
    )
    prep = build_interview_prep(resume, _make_job(required=["Python"]))
    projects = _group(prep, "프로젝트 심화")
    assert projects is not None
    assert any("결제 게이트웨이" in q.question for q in projects.questions)


def test_form_resume_uses_structured_projects():
    resume = _make_resume(skills=["Python"], projects="추천 시스템 고도화")
    prep = build_interview_prep(resume, _make_job(required=["Python"]))
    projects = _group(prep, "프로젝트 심화")
    assert projects is not None
    assert any("추천 시스템 고도화" in q.question for q in projects.questions)


def test_short_resume_yields_resume_signal_questions():
    resume = _make_resume(skills=["Python"], career="개발 함", projects="")
    prep = build_interview_prep(resume, _make_job(required=["Python"]))
    assert _group(prep, "이력서 보완") is not None


def test_resume_only_mode_skips_job_specific_groups():
    prep = build_interview_prep(_make_resume(skills=["Python", "Kafka"], projects="결제 시스템"), None)
    assert prep.job_linked is False
    assert prep.match is None
    categories = {g.category for g in prep.groups}
    assert "갭 대응" not in categories
    assert "직무 적합성" not in categories
    assert "인성·행동" in categories
    assert "기술 심화" in categories
    assert prep.study_topics
    assert all(t.priority == "기본" for t in prep.study_topics)


def test_question_count_and_group_order_and_topic_sorting():
    job = _make_job(required=["Python", "AWS"], preferred=["Redis"], main_tasks="- 결제 시스템 개발")
    prep = build_interview_prep(_make_resume(skills=["Python"], projects="A\n\nB"), job)

    assert prep.question_count == sum(len(g.questions) for g in prep.groups)

    order = [c for c, _ in _CATEGORY_ORDER]
    seen = [g.category for g in prep.groups]
    assert seen == [c for c in order if c in seen]

    ranks = [{"높음": 0, "중간": 1, "기본": 2}[t.priority] for t in prep.study_topics]
    assert ranks == sorted(ranks)


def test_questions_are_deduped_within_group():
    job = _make_job(required=["Python"], main_tasks="- 결제 시스템 개발\n- 결제 시스템 개발")
    prep = build_interview_prep(_make_resume(skills=["Python"]), job)
    role_fit = _group(prep, "직무 적합성")
    texts = [q.question for q in role_fit.questions]
    assert len(texts) == len(set(texts))


# --- 문장 틀 다양화 · 조사 처리 ----------------------------------------------------

_MARKERS = ("을(를)", "이(가)", "은(는)", "과(와)", "으로(로)", "이나(나)")


def _all_questions(prep):
    return [q.question for g in prep.groups for q in g.questions]


def test_same_category_skills_get_different_question_frames():
    # Django·Flask·FastAPI 는 모두 프레임워크 — 같은 틀("…의 요청 처리 흐름")이 반복되면 안 된다.
    resume = _make_resume(skills=["Django", "Flask", "FastAPI"])
    tech = _group(build_interview_prep(resume, None), "기술 심화")
    frames = {q.question.replace(skill, "{skill}") for q, skill in zip(tech.questions, ["Django", "Flask", "FastAPI"], strict=True)}
    assert len(frames) == 3


def test_same_inputs_give_same_questions_and_other_jobs_vary():
    resume = _make_resume(skills=["Python", "Kafka"], projects="결제 시스템 개발")
    resume.id = 7
    first = _all_questions(build_interview_prep(resume, _make_job(required=["Python", "Kafka"], main_tasks="- 결제 시스템 개발")))
    again = _all_questions(build_interview_prep(resume, _make_job(required=["Python", "Kafka"], main_tasks="- 결제 시스템 개발")))
    assert first == again  # 다시 열어도(인쇄해도) 같은 질문

    other_job = _make_job(required=["Python", "Kafka"], main_tasks="- 결제 시스템 개발")
    other_job.id = 2
    assert _all_questions(build_interview_prep(resume, other_job)) != first


def test_behavioral_questions_rotate_through_the_pool():
    seen = set()
    for job_id in range(1, 10):
        job = _make_job(required=["Python"])
        job.id = job_id
        group = _group(build_interview_prep(_make_resume(skills=["Python"]), job), "인성·행동")
        common = [q.question for q in group.questions if "공통 질문" in q.rationale]
        assert len(common) == 4
        seen.update(common)
    assert len(seen) > 4


def test_no_particle_markers_left_in_questions_or_topics():
    for job_id in range(1, 6):
        job = _make_job(
            required=["Python", "MySQL", "Kubernetes"], preferred=["Kafka"],
            main_tasks="- 정산 배치 운영\n- 결제 API 개발\n- 데이터 파이프라인 구축",
        )
        job.id = job_id
        resume = _make_resume(skills=["Python", "Django", "Git"], projects="주문 시스템 개편\n\n검색 고도화")
        prep = build_interview_prep(resume, job)
        texts = _all_questions(prep) + [t.detail for t in prep.study_topics]
        for text in texts:
            assert not any(marker in text for marker in _MARKERS), text


def test_particles_follow_the_preceding_word():
    resume = _make_resume(skills=["Python"])
    found = set()
    for job_id in range(1, 4):  # 주요 업무 틀 3종을 모두 거친다
        job = _make_job(required=["Python"], main_tasks="- 정산 배치 운영")
        job.id = job_id
        found.update(q.question for q in _group(build_interview_prep(resume, job), "직무 적합성").questions)
    assert any('"정산 배치 운영"이 있습니다' in q for q in found)
    assert any('"정산 배치 운영"과 비슷한' in q for q in found)


def test_gap_question_mentions_owned_related_skill():
    job = _make_job(required=["Django"])
    gap = _group(build_interview_prep(_make_resume(skills=["Flask"]), job), "갭 대응")
    question = gap.questions[0]
    assert "Django 대신 Flask 경험이 있습니다" in question.question
    assert "Django로 옮겨 갈 때" in question.question
    assert "비슷한 스킬" in question.rationale
