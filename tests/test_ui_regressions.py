"""화면 버그 회귀 방지 — 렌더 결과 마크업과 정적 CSS 계약을 확인한다.

브라우저 동작(JS)은 여기서 돌리지 않는다. 대신 "JS 없이도 동작" 원칙이 기대는
마크업/CSS 조건을 고정한다.
"""

from pathlib import Path

STYLE_CSS = (Path(__file__).resolve().parent.parent / "app" / "static" / "style.css").read_text(encoding="utf-8")


def test_job_filters_render_open_so_desktop_and_nojs_can_reach_them(client):
    html = client.get("/jobs").text
    assert '<details class="filter-details card" open data-collapse-mobile>' in html


def test_job_filters_mark_active_filters_for_mobile(client):
    html = client.get("/jobs?status=applied").text
    assert "data-has-active" in html


def test_closed_details_trick_is_gone():
    # 닫힌 <details> 안의 콘텐츠는 display 를 강제해도 보이지 않는다.
    assert "display: flex !important" not in STYLE_CSS


def test_tab_panels_are_hidden_only_with_js():
    assert ".js .tab-panel { display: none; }" in STYLE_CSS
    assert "\n.tab-panel { display: none; }" not in STYLE_CSS
    assert "html:not(.js) .tabs { display: none; }" in STYLE_CSS


def test_resume_form_errors_link_to_real_inputs(client):
    response = client.post("/resumes/form", data={"label": ""})

    assert response.status_code == 422
    html = response.text
    assert 'href="#form-label"' in html
    assert 'id="form-label"' in html
    assert 'href="#rf-career"' in html
    assert 'id="rf-career" rows="5"' in html
    assert 'aria-describedby="rf-career-error"' in html


def test_resume_upload_error_links_to_file_tab_label(client):
    response = client.post(
        "/resumes/upload", data={"label": ""}, files={"file": ("r.txt", b"Python developer", "text/plain")}
    )
    assert response.status_code == 422
    assert 'href="#file-label"' in response.text


def test_resume_edit_form_shows_zero_years(client, resume_factory):
    resume = resume_factory(total_years=0)
    html = client.get(f"/resumes/{resume.id}/edit").text
    assert 'name="total_years" id="cm-total-years" min="0" max="60" step="1" value="0"' in html


def test_tailor_file_resume_shows_chips_as_plain_tags(client, job_factory, file_resume_factory):
    job = job_factory(required_skills=["Kafka"])
    resume = file_resume_factory(extracted_skills=["Python"])

    html = client.get(f"/analysis/tailor?resume_id={resume.id}&job_id={job.id}").text

    assert "gap-chip" not in html
    assert "원문에 경험이 드러나도록" in html


def test_tailor_form_resume_keeps_clickable_chips(client, job_factory, resume_factory):
    job = job_factory(required_skills=["Kafka"])
    resume = resume_factory()

    html = client.get(f"/analysis/tailor?resume_id={resume.id}&job_id={job.id}").text

    assert 'type="button" class="tag tag-required gap-chip"' in html


def test_pick_target_placeholder_cannot_be_submitted(client, job_factory, resume_factory):
    resume_factory()
    job = job_factory()
    html = client.get(f"/jobs/{job.id}").text
    assert 'data-autosubmit required>' in html
    assert '<option value="">' in html


def test_job_meta_has_no_leading_separator_without_company(client, job_factory):
    job = job_factory(company="")
    html = client.get(f"/jobs/{job.id}").text
    assert '<p class="meta">백엔드 개발자' in html
