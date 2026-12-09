"""스킬 보완 추천 — "부족한 스킬 하나를 채우면 매칭 점수가 얼마나 오르나".

대시보드가 보여 주는 공고 목록·점수 설정(희소성 가중치, 경력·직무 축 반영 여부)을
그대로 받아, 후보 스킬을 이력서에 하나씩 더한 가상 이력서로 `matcher.compute_match`
를 다시 돌린다. 점수 공식을 따로 흉내 내지 않으므로 대체 스킬 부분점수·`implies`
(Django → Python)·희소성 가중이 화면 점수와 똑같이 반영된다.

후보는 스킬 데이터가 있는 공고들에서 '부족한 필수/우대 스킬'로 나온 것 전체.
정렬은 공고별 점수 상승의 합(많은 공고에서 조금씩 + 한 공고에서 크게를 같이 잰다),
동점이면 필수 요건을 완성시키는 공고 수, 그다음 이름순.
"""

from dataclasses import dataclass

from app.models import JobPosting
from app.services.matcher import DEFAULT_CONFIG, MatchConfig, compute_match
from app.services.skill_extractor import skill_category_map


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

    results: list[SkillUpside] = []
    for skill in candidates:
        trial_skills = [*resume_skills, skill]
        gains: list[tuple[float, JobPosting, float, float]] = []
        required_in = completes = 0
        for job, before in baseline:
            if skill in before.missing_required:
                required_in += 1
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
