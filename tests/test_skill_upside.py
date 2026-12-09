"""스킬 보완 추천 — 부족한 스킬 하나를 채웠을 때의 점수 상승 계산과 대시보드 노출."""

from types import SimpleNamespace

from app.services.matcher import MatchConfig, compute_match
from app.services.skill_upside import skill_upside


def _by_skill(upsides):
    return {u.skill: u for u in upsides}


def test_ranks_by_total_gain_across_jobs(job_factory):
    jobs = [
        job_factory(title="A", required_skills=["Python", "Kafka"]),
        job_factory(title="B", required_skills=["Python", "Kafka"], preferred_skills=["Docker"]),
        job_factory(title="C", required_skills=["Python", "Kubernetes"]),
    ]
    upsides = skill_upside(["Python"], jobs)

    assert [u.skill for u in upsides] == ["Kafka", "Kubernetes", "Docker"]
    kafka = upsides[0]
    # A: 필수 1/2 → 2/2 = 35점 상승, B 도 필수 축만 35점 상승.
    assert kafka.improved_jobs == 2
    assert kafka.total_gain == 70.0
    assert kafka.avg_gain == 35.0
    assert kafka.required_in == 2
    assert kafka.completes_required == 2
    assert kafka.category  # 사전 카테고리
    docker = _by_skill(upsides)["Docker"]
    assert docker.required_in == 0
    assert docker.completes_required == 0
    assert docker.total_gain == 30.0


def test_gain_matches_compute_match_exactly(job_factory):
    job = job_factory(required_skills=["Python", "Kafka", "Redis"], preferred_skills=["Docker"])
    weights = {"Kafka": 2.0, "Redis": 1.0, "Python": 1.0, "Docker": 1.5}
    config = MatchConfig(axes_weight=0.25)
    resume = SimpleNamespace(total_years=1, target_position="frontend")
    upside = _by_skill(skill_upside(["Python"], [job], config=config, skill_weights=weights, resume=resume))

    before = compute_match(["Python"], job, config=config, skill_weights=weights, resume=resume).score
    after = compute_match(["Python", "Kafka"], job, config=config, skill_weights=weights, resume=resume).score
    assert upside["Kafka"].best_before == before
    assert upside["Kafka"].best_after == after
    assert upside["Kafka"].total_gain == round(after - before, 1)
    # 희소 가중치가 큰 Kafka 가 Redis 보다 더 많이 오른다.
    assert upside["Kafka"].total_gain > upside["Redis"].total_gain
    assert upside["Kafka"].completes_required == 0  # Redis 가 여전히 부족


def test_implied_skills_count_toward_gain(job_factory):
    # Django 보유는 Python 보유로 보므로 Python 을 요구하는 공고에서도 오른다.
    jobs = [
        job_factory(title="Django 공고", required_skills=["Django"]),
        job_factory(title="Python 공고", required_skills=["Python"]),
    ]
    upside = _by_skill(skill_upside([], jobs))
    assert upside["Django"].improved_jobs == 2
    assert upside["Python"].improved_jobs == 1
    assert upside["Django"].total_gain > upside["Python"].total_gain


def test_related_skill_already_owned_gives_partial_gain(job_factory):
    job = job_factory(required_skills=["Django"])
    with_related = skill_upside(["Flask"], [job])[0]  # Flask ↔ Django 대체 스킬, 이미 절반 인정
    without = skill_upside([], [job])[0]
    assert with_related.skill == without.skill == "Django"
    assert with_related.total_gain < without.total_gain


def test_best_job_is_the_largest_single_gain(job_factory):
    small = job_factory(title="우대만", required_skills=["Python"], preferred_skills=["Kafka", "Docker"])
    big = job_factory(title="필수", required_skills=["Python", "Kafka"])
    kafka = _by_skill(skill_upside(["Python"], [small, big]))["Kafka"]
    assert kafka.best_job_id == big.id
    assert kafka.best_job_title == "필수"
    assert (kafka.best_before, kafka.best_after) == (65.0, 100.0)


def test_nothing_to_recommend(job_factory):
    jobs = [
        job_factory(required_skills=["Python"]),
        job_factory(title="스킬 없음", required_skills=[], preferred_skills=[]),
    ]
    assert skill_upside(["Python"], jobs) == []
    assert skill_upside(["Python"], []) == []


def test_jobs_without_skill_data_are_ignored(job_factory):
    jobs = [job_factory(title="스킬 없음", required_skills=[], preferred_skills=[])]
    assert skill_upside([], jobs) == []


def test_limit_and_name_tiebreak(job_factory):
    job = job_factory(required_skills=["Kafka", "Redis", "Docker"])
    upsides = skill_upside([], [job], limit=2)
    assert [u.skill for u in upsides] == ["Docker", "Kafka"]  # 상승폭 동점 → 이름순


# --- 대시보드 ---------------------------------------------------------------------

def test_dashboard_shows_upside_card(client, job_factory, resume_factory):
    job_factory(title="카프카 공고", required_skills=["Python", "Kafka"])
    resume = resume_factory()
    html = client.get(f"/analysis/dashboard?resume_id={resume.id}").text
    assert "보완하면 점수가 가장 많이 오르는 스킬" in html
    assert "<strong>Kafka</strong>" in html
    assert "필수 1곳" in html
    assert "65.0 → 100.0점" in html
    assert "공고 1곳의 필수 스킬을 모두 갖추게 됨" in html


def test_dashboard_hides_card_when_nothing_is_missing(client, job_factory, resume_factory):
    job_factory(required_skills=["Python"])
    resume = resume_factory()
    html = client.get(f"/analysis/dashboard?resume_id={resume.id}").text
    assert "보완하면 점수가 가장 많이 오르는 스킬" not in html


def test_dashboard_upside_follows_closed_filter(client, job_factory, resume_factory):
    job_factory(title="불합격 공고", required_skills=["Python", "Kafka"], status="rejected")
    job_factory(title="진행 공고", required_skills=["Python", "Redis"])
    resume = resume_factory()
    html = client.get(f"/analysis/dashboard?resume_id={resume.id}").text
    assert "<strong>Redis</strong>" in html
    assert "<strong>Kafka</strong>" not in html
    html = client.get(f"/analysis/dashboard?resume_id={resume.id}&include_closed=1").text
    assert "<strong>Kafka</strong>" in html


def _brute_force(resume_skills, jobs, **kwargs):
    """최적화 전 방식: 모든 후보 × 모든 공고를 다시 계산한 (스킬 → 지표) 기준값."""
    def match(skills, job):
        return compute_match(skills, job, **kwargs)

    baseline = [(job, match(resume_skills, job)) for job in jobs]
    baseline = [(job, m) for job, m in baseline if m.has_skill_data]
    expected = {}
    for skill in sorted({s for _, m in baseline for s in (*m.missing_required, *m.missing_preferred)}):
        gains, completes = [], 0
        for job, before in baseline:
            after = match([*resume_skills, skill], job)
            if before.missing_required and not after.missing_required:
                completes += 1
            gain = round(after.score - before.score, 1)
            if gain > 0:
                gains.append(gain)
        if gains:
            expected[skill] = (round(sum(gains), 1), len(gains), completes)
    return expected


def test_affected_jobs_only_gives_same_result_as_full_recompute(job_factory):
    # implies(Django→Python, NestJS→Node.js), related(Java↔Kotlin, JS↔TS),
    # generic(인프라), 스킬 없는 공고, 경력·직무 축까지 섞는다.
    specs = [
        (["Python", "Django"], ["Docker"]),
        (["Java", "Spring Boot"], ["Kotlin", "JPA"]),
        (["Kotlin"], ["Kafka", "인프라"]),
        (["TypeScript", "React"], ["Next.js"]),
        (["JavaScript", "Node.js"], ["NestJS"]),
        (["Go", "Kubernetes"], ["Helm", "Python"]),
        (["인프라"], []),
        ([], []),
        (["Selenium"], ["Playwright", "Python"]),
    ]
    jobs = [
        job_factory(title=f"J{i}", required_skills=req, preferred_skills=pref, experience_level="3to5", position="backend")
        for i, (req, pref) in enumerate(specs)
    ]
    kwargs = dict(
        config=MatchConfig(axes_weight=0.25),
        skill_weights={"Kafka": 2.0, "Kotlin": 1.5, "Next.js": 0.5},
        resume=SimpleNamespace(total_years=2, target_position="frontend"),
    )
    for resume_skills in ([], ["JavaScript"], ["Java", "Playwright"], ["Flask"]):
        got = {u.skill: (u.total_gain, u.improved_jobs, u.completes_required)
               for u in skill_upside(resume_skills, jobs, limit=1000, **kwargs)}
        assert got == _brute_force(resume_skills, jobs, **kwargs), resume_skills


def test_recomputes_only_jobs_that_need_the_skill(job_factory, monkeypatch):
    import app.services.skill_upside as module

    jobs = [job_factory(title=f"J{i}", required_skills=["Python", f"Skill{i}"]) for i in range(5)]
    jobs.append(job_factory(title="K", required_skills=["Python", "Kafka"]))
    calls = []
    real = module.compute_match

    def counting(skills, job, **kw):
        calls.append(job.id)
        return real(skills, job, **kw)

    monkeypatch.setattr(module, "compute_match", counting)
    upsides = skill_upside(["Python"], jobs, limit=10)

    # SkillN 은 사전에 없지만 공고에 저장된 스킬이라 후보가 된다.
    # 기준 점수 6회 + 후보 6개 각각 자기 공고 1회 = 12회 (전 공고 재계산이면 6 + 36).
    assert len(calls) == 12
    assert {u.skill for u in upsides} == {"Kafka", *(f"Skill{i}" for i in range(5))}
