from app.enums import POSITION
from app.services.interview_prep import GUIDE_PATH, load_interview_guide
from app.services.skill_extractor import load_skill_entries

GUIDE_TEXT = GUIDE_PATH.read_text(encoding="utf-8")


def test_guide_parses_and_has_required_top_level_keys():
    guide = load_interview_guide()
    for key in ("positions", "categories", "skills", "behavioral", "gap", "resume_signal_questions"):
        assert key in guide
    assert guide["behavioral"].get("공통")
    assert guide["gap"]["question_templates"]
    assert all("{skill}" in t for t in guide["gap"]["question_templates"])
    assert "{related}" in guide["gap"]["related_question_template"]
    for key, placeholder in (
        ("main_task_question_templates", "{task}"),
        ("project_question_templates", "{project}"),
        ("project_quant_followups", "{project}"),
    ):
        assert guide[key] and all(placeholder in t for t in guide[key]), key


def test_category_keys_are_a_subset_of_skill_dictionary_categories():
    dict_categories = {entry.category for entry in load_skill_entries()}
    assert set(load_interview_guide()["categories"]).issubset(dict_categories)


def test_position_keys_are_known_positions():
    # interview_guide.json 은 사람이 읽는 한국어 라벨로 키를 두고, interview_prep 가
    # POSITION.label_of(job.position) 로 조회한다.
    assert set(load_interview_guide()["positions"]).issubset(set(POSITION.labels()))


def test_resume_signal_keys_match_reviewer_warning_titles():
    # interview_prep._SIGNAL_KEYWORDS 와 어긋나면 신호 매핑이 조용히 죽는다.
    from app.services.interview_prep import _SIGNAL_KEYWORDS

    assert set(load_interview_guide()["resume_signal_questions"]) == set(_SIGNAL_KEYWORDS)


def test_templates_name_their_skill():
    # 템플릿을 돌려 쓰므로 어느 틀이 뽑혀도 어떤 스킬에 대한 질문인지 드러나야 한다.
    guide = load_interview_guide()
    for name, entry in guide["skills"].items():
        for template in entry["question_templates"]:
            assert name in template, template
    for category, entry in guide["categories"].items():
        for template in entry["question_templates"]:
            assert "{skill}" in template, (category, template)


def test_templates_use_particle_markers_not_fixed_particles():
    # {skill}를 처럼 조사를 고정하면 Python를 같은 문장이 나온다 — 을(를) 표기를 쓴다.
    import re

    text = GUIDE_TEXT
    assert not re.search(r"\{(skill|task|project|related)\}(?:\\\")?(를|을|가|이|는|은|와|과|로)(?![(가-힣])", text)


def test_enough_variety_to_rotate():
    guide = load_interview_guide()
    for category, entry in guide["categories"].items():
        assert len(entry["question_templates"]) >= 3, category
    for label, entry in guide["positions"].items():
        assert len(entry["fit_questions"]) >= 3, label
    assert len(guide["behavioral"]["공통"]) > 4  # 4개씩 돌려 쓴다
