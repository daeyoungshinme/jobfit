"""스킬 보완 추천 — "부족한 스킬 하나를 채우면 매칭 점수가 얼마나 오르나".

대시보드가 보여 주는 공고 목록·점수 설정(희소성 가중치, 경력·직무 축 반영 여부)을
그대로 받아, 후보 스킬을 이력서에 하나씩 더한 가상 이력서로 `matcher.compute_match`
를 다시 돌린다. 점수 공식을 따로 흉내 내지 않으므로 대체 스킬 부분점수·`implies`
(Django → Python)·희소성 가중이 화면 점수와 똑같이 반영된다.

후보는 스킬 데이터가 있는 공고들에서 '부족한 필수/우대 스킬'로 나온 것 전체.
정렬은 공고별 점수 상승의 합(많은 공고에서 조금씩 + 한 공고에서 크게를 같이 잰다),
동점이면 필수 요건을 완성시키는 공고 수, 그다음 이름순.

성능: 스킬 하나를 더해 점수가 바뀔 수 있는 공고는 그 스킬(+ `implies` 로 함께
생기는 스킬)이나 그 대체 스킬을 요구하는 공고뿐이다. 경력·직무 축은 스킬과 무관.
그래서 후보마다 '영향 스킬 집합'을 요구하는 공고만 다시 계산하고(역색인),
나머지는 상승 0 으로 둔다 — 결과는 전 공고 재계산과 같다.
"""

from dataclasses import dataclass

from app.models import JobPosting
from app.services.matcher import DEFAULT_CONFIG, MatchConfig, compute_match
from app.services.skill_extractor import (
    generic_skill_names,
    implied_skill_map,
    related_skill_map,
    skill_category_map,
)


@dataclass(frozen=True)
class SkillUpside:
    skill: str
    category: str
    total_gain: float       # 공고별 점수 상승의 합
    improved_jobs: int      # 점수가 오르는 공고 수
    avg_gain: float         # 오르는 공고들의 평균 상승폭
    required_in: int        # 이 스킬을 필수로 요구하는(지금 미보유) 공고 수
    completes_required: int  # 이 스킬 하나로 부족한 필수 스킬이 0개가 되는 공고 수
    best_job_id: int
    best_job_title: str
    best_before: float
    best_after: float


def skill_upside(
    resume_skills: list[str],
    jobs: list[JobPosting],
    *,
    config: MatchConfig = DEFAULT_CONFIG,
    skill_weights: dict[str, float] | None = None,
    resume=None,
    limit: int = 5,
) -> list[SkillUpside]:
    """점수 상승이 큰 순으로 최대 `limit` 개. 오르는 공고가 없는 스킬은 뺀다."""

    def match(skills, job):
        return compute_match(skills, job, config=config, skill_weights=skill_weights, resume=resume)

    baseline = [(job, match(resume_skills, job)) for job in jobs]
    baseline = [(job, m) for job, m in baseline if m.has_skill_data]
    candidates = sorted({s for _, m in baseline for s in (*m.missing_required, *m.missing_preferred)})
    categories = skill_category_map()
    implied = implied_skill_map()
    related = related_skill_map()

    # 스킬 → 그 스킬을 필수/우대로 요구하는 baseline 인덱스 (역색인).
    generic = generic_skill_names()
    jobs_needing: dict[str, set[int]] = {}
    for index, (job, _) in enumerate(baseline):
        for name in (*(job.required_skills or []), *(job.preferred_skills or [])):
            if name not in generic:
                jobs_needing.setdefault(name, set()).add(index)

    results: list[SkillUpside] = []
    for skill in candidates:
        trial_skills = [*resume_skills, skill]
        gains: list[tuple[float, JobPosting, float, float]] = []
        required_in = sum(1 for _, before in baseline if skill in before.missing_required)
        completes = 0
        gained = {skill, *implied.get(skill, ())}
        touched = set(gained).union(*(related.get(name, ()) for name in gained))
        affected = sorted(set().union(*(jobs_needing.get(name, ()) for name in touched)))
        for index in affected:
            job, before = baseline[index]
            after = match(trial_skills, job)
            if before.missing_required and not after.missing_required:
                completes += 1
            gain = round(after.score - before.score, 1)
            if gain > 0:
                gains.append((gain, job, before.score, after.score))
        if not gains:
            continue
        total = round(sum(g for g, *_ in gains), 1)
        best_gain, best_job, best_before, best_after = max(gains, key=lambda g: (g[0], -g[1].id))
        results.append(SkillUpside(
            skill=skill,
            category=categories.get(skill, ""),
            total_gain=total,
            improved_jobs=len(gains),
            avg_gain=round(total / len(gains), 1),
            required_in=required_in,
            completes_required=completes,
            best_job_id=best_job.id,
            best_job_title=best_job.title,
            best_before=best_before,
            best_after=best_after,
        ))
    results.sort(key=lambda u: (-u.total_gain, -u.completes_required, u.skill))
    return results[:limit]
