"""규칙 기반 면접 예상 질문 + 스터디 주제 생성.

`job_fit_coach` 와 같은 계층의 순수 서비스. 외부 AI 없이 매칭 결과, 공고 주요
업무, 이력서 섹션, 이력서 리뷰 신호, `app/data/interview_guide.json` 사전을
조합해 결과를 만든다. 공고(job)가 없으면(이력서 단독 모드) 갭·직무 적합성
질문을 빼고 보유 스킬·프로젝트·행동 질문만 생성한다.

같은 문장 틀이 반복되지 않도록 사전의 템플릿 목록을 돌려 쓴다(`_pick`/`_rotate`).
기준점(seed)은 이력서·공고 id 라서 같은 조합은 언제 열어도(인쇄해도) 같은 질문,
다른 공고를 고르면 다른 질문 틀이 나온다. 같은 카테고리의 스킬끼리는 서로 다른
틀을 받는다. 템플릿의 `을(를)` 같은 조사 표기는 `korean.resolve_particles` 가
앞말 받침에 맞게 고른다.
"""

import json
from functools import lru_cache
from pathlib import Path

from app.enums import POSITION
from app.models import JobPosting, Resume
from app.schemas import (
    InterviewPrep,
    InterviewQuestion,
    InterviewQuestionGroup,
    MatchResult,
    StudyTopic,
)
from app.services.experience import experience_bucket
from app.services.korean import resolve_particles
from app.services.matcher import compute_match
from app.services.resume_reviewer import review_resume
from app.services.resume_sections import (
    detect_sections,
    first_line_label,
    sections_for_resume,
    split_blocks,
)
from app.services.skill_extractor import expand_owned_skills, related_skill_map, skill_category_map
from app.services.text_utils import (
    QUANT_PATTERN,
    UNKNOWN_CATEGORY,
    dedupe,
    strip_bullet,
    strip_edge_decoration,
    truncate,
)

GUIDE_PATH = Path(__file__).resolve().parent.parent / "data" / "interview_guide.json"

_CAT_ROLE_FIT = "직무 적합성"
_CAT_TECH = "기술 심화"
_CAT_PROJECT = "프로젝트 심화"
_CAT_GAP = "갭 대응"
_CAT_RESUME = "이력서 보완"
_CAT_BEHAVIORAL = "인성·행동"

_CATEGORY_ORDER: list[tuple[str, str]] = [
    (_CAT_ROLE_FIT, "채용공고의 포지션·주요 업무에서 나올 법한 질문입니다."),
    (_CAT_TECH, "이력서에 적힌 기술의 깊이를 확인하는 질문입니다."),
    (_CAT_PROJECT, "이력서의 프로젝트·경력을 파고드는 질문입니다."),
    (_CAT_GAP, "공고가 요구하지만 이력서에서 확인되지 않은 스킬에 대한 질문입니다."),
    (_CAT_RESUME, "이력서 서술의 약점을 면접관이 짚을 법한 질문입니다."),
    (_CAT_BEHAVIORAL, "협업·성장·실패 경험을 묻는 공통 행동 질문입니다."),
]

_MAX_ROLE_FIT_Q = 3
_MAX_MAIN_TASK_Q = 3
_MAX_TECH_Q = 6
_MAX_PROJECT_BLOCKS = 4
_MAX_GAP_Q = 6
_MAX_BEHAVIORAL_COMMON = 4

_PRIORITY_RANK = {"높음": 0, "중간": 1, "기본": 2}

_GENERIC_TECH_TEMPLATE = "{skill} 관련 경험 중 기술적으로 가장 깊이 파고들었던 부분을 설명해주세요."
_DEFAULT_GAP_TEMPLATE = "이 포지션은 {skill} 경험을 요구합니다. 보완 계획을 설명해주세요."


@lru_cache(maxsize=1)
def load_interview_guide() -> dict:
    return json.loads(GUIDE_PATH.read_text(encoding="utf-8"))


def _fmt(template: str, **kwargs) -> str:
    try:
        text = template.format(**kwargs)
    except (KeyError, IndexError, ValueError):
        text = template
    return resolve_particles(text)


def _pick(templates: list[str], index: int) -> str:
    return templates[index % len(templates)]


def _rotate(items: list, seed: int, count: int) -> list:
    """seed 위치부터 원형으로 count 개 (목록 순서는 유지한 채 시작점만 옮긴다)."""
    if len(items) <= count:
        return list(items)
    start = seed % len(items)
    return [items[(start + i) % len(items)] for i in range(count)]


def _seed(resume: Resume, job: JobPosting | None) -> int:
    return (resume.id or 0) + (job.id or 0 if job is not None else 0)


def _q(category: str, question: str, rationale: str = "") -> InterviewQuestion:
    return InterviewQuestion(category=category, question=question, rationale=rationale)


def _role_fit_questions(job: JobPosting, seed: int) -> list[InterviewQuestion]:
    guide = load_interview_guide()
    out: list[InterviewQuestion] = []

    position_label = POSITION.label_of(job.position)
    position_guide = guide.get("positions", {}).get(position_label, {})
    for question in _rotate(position_guide.get("fit_questions", []), seed, _MAX_ROLE_FIT_Q):
        out.append(_q(_CAT_ROLE_FIT, question, f"{position_label} 직무에 자주 나오는 질문입니다."))

    task_templates = guide.get("main_task_question_templates") or ['"{task}" 관련 경험을 설명해주세요.']
    tasks: list[str] = []
    for line in (job.main_tasks or "").splitlines():
        cleaned = strip_edge_decoration(strip_bullet(line))
        if len(cleaned) > 6:
            tasks.append(cleaned)
    for index, task in enumerate(dedupe(tasks)[:_MAX_MAIN_TASK_Q]):
        question = _fmt(_pick(task_templates, seed + index), task=truncate(task))
        out.append(_q(_CAT_ROLE_FIT, question, "공고 주요 업무에서 도출한 질문입니다."))

    return out


def _tech_skill_order(owned: list[str], match: MatchResult | None) -> list[str]:
    if match is not None:
        return dedupe([*match.matched_required, *match.matched_preferred])
    return dedupe(owned)


def _tech_deep_questions(owned: list[str], match: MatchResult | None, seed: int) -> list[InterviewQuestion]:
    guide = load_interview_guide()
    cat_map = skill_category_map()
    skills_guide = guide.get("skills", {})
    categories_guide = guide.get("categories", {})

    rationale = (
        "이력서와 공고가 함께 요구하는 스킬이라 깊이 검증될 가능성이 높습니다."
        if match is not None
        else "이력서에서 인식된 스킬입니다."
    )

    out: list[InterviewQuestion] = []
    per_category: dict[str, int] = {}  # 같은 카테고리 스킬끼리 다른 틀을 받도록
    for skill in _tech_skill_order(owned, match)[:_MAX_TECH_Q]:
        category = cat_map.get(skill, UNKNOWN_CATEGORY)
        own = skills_guide.get(skill, {}).get("question_templates")
        if own:
            template = _pick(own, seed)
        else:
            occurrence = per_category.get(category, 0)
            per_category[category] = occurrence + 1
            templates = categories_guide.get(category, {}).get("question_templates") or [_GENERIC_TECH_TEMPLATE]
            template = _pick(templates, seed + occurrence)
        out.append(_q(_CAT_TECH, _fmt(template, skill=skill), rationale))
    return out


def _project_questions(sections: dict[str, str], seed: int) -> list[InterviewQuestion]:
    guide = load_interview_guide()
    project_templates = guide.get("project_question_templates") or ['"{project}"에 대해 설명해주세요.']
    quant_followups = guide.get("project_quant_followups") or ['"{project}"의 성과를 수치로 표현해주세요.']

    text = sections.get("projects") or sections.get("career") or ""
    out: list[InterviewQuestion] = []
    index = 0
    for block in split_blocks(text)[:_MAX_PROJECT_BLOCKS]:
        label = first_line_label(block)
        if not label:
            continue
        question = _fmt(_pick(project_templates, seed + index), project=label)
        out.append(_q(_CAT_PROJECT, question, "이력서에 기재된 프로젝트/경력입니다."))
        if not QUANT_PATTERN.search(block):
            followup = _fmt(_pick(quant_followups, seed + index), project=label)
            out.append(_q(_CAT_PROJECT, followup, "이 항목에 정량적 성과 표현이 없어 나올 수 있는 후속 질문입니다."))
        index += 1
    return out


def _gap_questions(match: MatchResult, owned: list[str], seed: int) -> list[InterviewQuestion]:
    """부족한 필수 스킬마다 한 질문. 대체(related) 스킬을 갖고 있으면 그 경험을 짚는다."""
    gap_guide = load_interview_guide().get("gap", {})
    templates = gap_guide.get("question_templates") or [_DEFAULT_GAP_TEMPLATE]
    related_template = gap_guide.get("related_question_template")
    owned_set = expand_owned_skills(owned)
    related_map = related_skill_map()

    out: list[InterviewQuestion] = []
    for index, name in enumerate(match.missing_required[:_MAX_GAP_Q]):
        related = sorted(owned_set & related_map.get(name, frozenset()))
        if related and related_template:
            question = _fmt(related_template, skill=name, related=", ".join(related[:2]))
            rationale = "공고 필수 요건이며, 이력서에는 비슷한 스킬만 있습니다."
        else:
            question = _fmt(_pick(templates, seed + index), skill=name)
            rationale = "공고 필수 요건이지만 이력서에서 확인되지 않았습니다."
        out.append(_q(_CAT_GAP, question, rationale))
    return out


_SIGNAL_KEYWORDS = ["정량", "액션 동사", "분량", "섹션"]


def _resume_signal_questions(resume: Resume) -> list[InterviewQuestion]:
    guide = load_interview_guide()
    signal_map = guide.get("resume_signal_questions", {})
    reviews = review_resume(
        resume.raw_text or "", len(resume.extracted_skills or []), sections=detect_sections(resume)
    )

    out: list[InterviewQuestion] = []
    used: set[str] = set()
    for review in reviews:
        if review.status != "warning":
            continue
        title = review.title
        for keyword in _SIGNAL_KEYWORDS:
            if keyword in title and keyword not in used and keyword in signal_map:
                used.add(keyword)
                out.append(_q(_CAT_RESUME, signal_map[keyword], "이력서 리뷰에서 확인된 개선 포인트입니다."))
                break
    return out


def _behavioral_questions(job: JobPosting | None, seed: int) -> list[InterviewQuestion]:
    guide = load_interview_guide()
    behavioral = guide.get("behavioral", {})

    out = [
        _q(_CAT_BEHAVIORAL, question, "직무·경력과 무관하게 자주 나오는 공통 질문입니다.")
        for question in _rotate(behavioral.get("공통", []), seed, _MAX_BEHAVIORAL_COMMON)
    ]
    bucket = experience_bucket(job.experience_level or "") if job is not None else None
    if bucket:
        for question in behavioral.get(bucket, []):
            out.append(_q(_CAT_BEHAVIORAL, question, f"{bucket} 지원자에게 나올 법한 질문입니다."))
    return out


def _group_questions(questions: list[InterviewQuestion]) -> list[InterviewQuestionGroup]:
    groups: list[InterviewQuestionGroup] = []
    for category, description in _CATEGORY_ORDER:
        seen: set[str] = set()
        picked: list[InterviewQuestion] = []
        for question in questions:
            if question.category != category or question.question in seen:
                continue
            seen.add(question.question)
            picked.append(question)
        if picked:
            groups.append(InterviewQuestionGroup(category=category, description=description, questions=picked))
    return groups


def _study_point_for_skill(skill: str) -> str:
    guide = load_interview_guide()
    cat_map = skill_category_map()
    points = (
        guide.get("skills", {}).get(skill, {}).get("study_points")
        or guide.get("categories", {}).get(cat_map.get(skill, UNKNOWN_CATEGORY), {}).get("study_points")
        or [guide.get("gap", {}).get("study_point_template", "{skill}: 공식 문서로 기본기를 학습하세요.")]
    )
    return _fmt(points[0], skill=skill)


def _add_topic(
    topics: list[StudyTopic], seen: set[str], *, title: str, detail: str, priority: str, source: str
) -> None:
    key = title.strip().lower()
    if key in seen:
        return
    seen.add(key)
    topics.append(StudyTopic(title=title, detail=detail, priority=priority, source=source))


def _study_topics(owned: list[str], match: MatchResult | None, job: JobPosting | None) -> list[StudyTopic]:
    guide = load_interview_guide()
    cat_map = skill_category_map()
    topics: list[StudyTopic] = []
    seen: set[str] = set()

    if job is not None and match is not None:
        for name in match.missing_required:
            _add_topic(
                topics, seen,
                title=f"{name} 학습", detail=_study_point_for_skill(name),
                priority="높음", source=f"필수 스킬 갭: {name}",
            )
        for name in match.missing_preferred:
            _add_topic(
                topics, seen,
                title=f"{name} 학습", detail=_study_point_for_skill(name),
                priority="중간", source=f"우대 스킬 갭: {name}",
            )
        position_label = POSITION.label_of(job.position)
        for topic in guide.get("positions", {}).get(position_label, {}).get("study_topics", []):
            _add_topic(
                topics, seen,
                title=topic.get("title", ""), detail=topic.get("detail", ""),
                priority="기본", source=f"직무 공통: {position_label}",
            )
    else:
        by_category: dict[str, list[str]] = {}
        for name in dedupe(owned):
            by_category.setdefault(cat_map.get(name, UNKNOWN_CATEGORY), []).append(name)
        categories_guide = guide.get("categories", {})
        for category, names in by_category.items():
            points = categories_guide.get(category, {}).get("study_points")
            if not points:
                continue
            _add_topic(
                topics, seen,
                title=f"{category} 심화", detail=_fmt(points[0], skill=", ".join(names[:2])),
                priority="기본", source=f"보유 스킬 심화: {category}",
            )

    topics.sort(key=lambda t: (_PRIORITY_RANK.get(t.priority, 9), t.title))
    return topics


def build_interview_prep(
    resume: Resume, job: JobPosting | None, *, skill_weights: dict[str, float] | None = None
) -> InterviewPrep:
    match = (
        compute_match(resume.extracted_skills or [], job, resume=resume, skill_weights=skill_weights)
        if job is not None
        else None
    )
    sections = sections_for_resume(resume)
    owned = list(resume.extracted_skills or [])

    seed = _seed(resume, job)
    questions: list[InterviewQuestion] = []
    if job is not None and match is not None:
        questions += _role_fit_questions(job, seed)
        questions += _gap_questions(match, owned, seed)
    questions += _tech_deep_questions(owned, match, seed)
    questions += _project_questions(sections, seed)
    questions += _resume_signal_questions(resume)
    questions += _behavioral_questions(job, seed)

    groups = _group_questions(questions)
    topics = _study_topics(owned, match, job)

    return InterviewPrep(
        match=match,
        job_linked=job is not None,
        groups=groups,
        study_topics=topics,
        question_count=sum(len(group.questions) for group in groups),
    )
