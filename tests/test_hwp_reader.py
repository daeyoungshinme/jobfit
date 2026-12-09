"""한글(HWP 5.0 / HWPX) 이력서 텍스트 추출 — 명세대로 만든 파일로 검증한다(tests/hwp_samples.py)."""

import re
import struct

import pytest

from app.models import Resume
from app.services import hwp_reader
from app.services.hwp_reader import (
    DISTRIBUTION,
    ENCRYPTED,
    UNREADABLE,
    decode_para_text,
    extract_hwp_text,
    iter_records,
)
from app.services.resume_parser import extract_text_from_upload
from tests.hwp_samples import (
    HWPTAG_PARA_TEXT,
    extended_control,
    hwp5_file,
    hwpx_file,
    hwpx_paragraph,
    hwpx_section,
    ole_file,
    para,
    record,
    section,
    wchars,
)

TAB = extended_control(9)


# --- HWPX ---------------------------------------------------------------------

def test_hwpx_paragraphs_tabs_and_line_breaks():
    data = hwpx_file(hwpx_section(
        hwpx_paragraph("경력사항"),
        hwpx_paragraph("A사 백엔드", "<hp:tab/>", "Python, Kafka"),
        hwpx_paragraph("첫 줄", "<hp:lineBreak/>", "둘째 줄"),
    ))
    assert extract_hwp_text(data) == "경력사항\nA사 백엔드\tPython, Kafka\n첫 줄\n둘째 줄"


def test_hwpx_table_cell_paragraphs_come_out_in_document_order():
    cell = '<hp:tbl><hp:tr><hp:tc><hp:subList>' + hwpx_paragraph("셀: Docker") + '</hp:subList></hp:tc></hp:tr></hp:tbl>'
    outer = f'<hp:p><hp:run><hp:t>표 앞</hp:t>{cell}</hp:run></hp:p>'
    data = hwpx_file(hwpx_section(outer, hwpx_paragraph("표 뒤")))
    assert extract_hwp_text(data) == "셀: Docker\n표 앞\n표 뒤"


def test_hwpx_sections_sorted_numerically():
    sections = [hwpx_section(hwpx_paragraph(f"구역{i}")) for i in range(11)]
    text = extract_hwp_text(hwpx_file(*sections))
    assert text.split("\n") == [f"구역{i}" for i in range(11)]  # section10 이 section2 앞에 오지 않음


def test_hwpx_escaped_xml_text():
    data = hwpx_file(hwpx_section(hwpx_paragraph("R&amp;D &lt;리드&gt;")))
    assert extract_hwp_text(data) == "R&D <리드>"


def test_hwpx_without_sections_is_unreadable():
    data = hwpx_file(extra={"Contents/header.xml": b"<x/>"})
    with pytest.raises(ValueError, match=UNREADABLE):
        extract_hwp_text(data)


def test_hwpx_broken_xml_is_unreadable():
    data = hwpx_file(b"<hs:sec><hp:p>")
    with pytest.raises(ValueError, match=UNREADABLE):
        extract_hwp_text(data)


def test_hwpx_truncated_zip_is_unreadable():
    data = hwpx_file(hwpx_section(hwpx_paragraph("경력")))
    with pytest.raises(ValueError, match=UNREADABLE):
        extract_hwp_text(data[:40])


def test_hwpx_oversized_section_is_rejected(monkeypatch):
    monkeypatch.setattr(hwp_reader, "_MAX_UNPACKED_BYTES", 100)
    data = hwpx_file(hwpx_section(hwpx_paragraph("가" * 200)))
    with pytest.raises(ValueError, match=UNREADABLE):
        extract_hwp_text(data)


# --- HWP 5.0 ------------------------------------------------------------------

@pytest.mark.parametrize("compressed", [True, False])
def test_hwp5_paragraphs_and_sections(compressed):
    data = hwp5_file(
        section(para(wchars("경력사항", 13)), para(wchars("A사 백엔드") + TAB + wchars("Python, Kafka", 13)),
                compress=compressed),
        section(para(wchars("둘째 구역 Kubernetes", 13)), compress=compressed),
        compressed=compressed,
    )
    assert extract_hwp_text(data) == "경력사항\nA사 백엔드\tPython, Kafka\n둘째 구역 Kubernetes"


def test_hwp5_skips_extended_controls_and_keeps_table_cells():
    data = hwp5_file(section(
        para(wchars("표 앞") + extended_control(11) + wchars(13)),  # 표 컨트롤
        para(wchars("셀: Docker", 13), level=2),
        para(extended_control(2) + wchars("구역 정의 뒤 본문", 13)),
    ))
    assert extract_hwp_text(data) == "표 앞\n셀: Docker\n구역 정의 뒤 본문"


def test_hwp5_sections_sorted_numerically():
    data = hwp5_file(*[section(para(wchars(f"구역{i}", 13))) for i in range(11)])
    assert extract_hwp_text(data).split("\n") == [f"구역{i}" for i in range(11)]


def test_decode_para_text_control_characters():
    payload = wchars("첫 줄", 10, "둘째", 24, "줄", 30, "끝", 31, "!", 13)
    assert decode_para_text(payload) == "첫 줄\n둘째-줄 끝 !"


def test_decode_para_text_surrogate_pairs():
    assert decode_para_text(wchars("성과 🚀 달성", 13)) == "성과 🚀 달성"


def test_iter_records_extended_size_and_truncation():
    big = wchars("가" * 3000)  # 6000바이트 ≥ 0xFFF → 확장 크기 필드
    data = record(HWPTAG_PARA_TEXT, big) + record(HWPTAG_PARA_TEXT, wchars("다음"))
    assert [len(p) for _, p in iter_records(data)] == [6000, 4]
    # 잘린 꼬리는 앞부분만 쓴다
    assert [len(p) for _, p in iter_records(data[:-2])] == [6000]
    assert list(iter_records(struct.pack("<I", HWPTAG_PARA_TEXT | (0xFFF << 20)))) == []


def test_hwp5_long_paragraph_uses_extended_record():
    data = hwp5_file(section(para(wchars("Python " * 700, 13))))
    assert extract_hwp_text(data).count("Python") == 700


@pytest.mark.parametrize(
    ("flags", "message"),
    [({"password": True}, ENCRYPTED), ({"distribution": True}, DISTRIBUTION)],
)
def test_hwp5_encrypted_documents_are_rejected(flags, message):
    data = hwp5_file(section(para(wchars("비밀", 13))), **flags)
    with pytest.raises(ValueError, match=re.escape(message)):
        extract_hwp_text(data)


def test_hwp5_without_file_header_is_unreadable():
    data = ole_file({"BodyText/Section0": section(para(wchars("본문", 13)))})
    with pytest.raises(ValueError, match=UNREADABLE):
        extract_hwp_text(data)


def test_hwp5_bad_signature_is_unreadable():
    data = ole_file({"FileHeader": b"Not a HWP".ljust(256, b"\x00"), "BodyText/Section0": b""})
    with pytest.raises(ValueError, match=UNREADABLE):
        extract_hwp_text(data)


def test_hwp5_without_body_sections_is_unreadable():
    data = hwp5_file()
    with pytest.raises(ValueError, match=UNREADABLE):
        extract_hwp_text(data)


def test_hwp5_corrupt_deflate_is_unreadable():
    data = hwp5_file(b"\xff\xff\xff\xff not deflate")
    with pytest.raises(ValueError, match=UNREADABLE):
        extract_hwp_text(data)


def test_hwp5_inflate_bomb_is_rejected(monkeypatch):
    monkeypatch.setattr(hwp_reader, "_MAX_UNPACKED_BYTES", 100)
    data = hwp5_file(section(para(wchars("가" * 500, 13))))
    with pytest.raises(ValueError, match=UNREADABLE):
        extract_hwp_text(data)


def test_truncated_ole_container_is_unreadable():
    data = hwp5_file(section(para(wchars("본문", 13))))
    with pytest.raises(ValueError, match=UNREADABLE):
        extract_hwp_text(data[:600])


def test_unknown_bytes_are_unreadable():
    with pytest.raises(ValueError, match=UNREADABLE):
        extract_hwp_text(b"just some text")


# --- 업로드 경로 ----------------------------------------------------------------

def test_extension_does_not_decide_format():
    """.hwp 이름의 HWPX(zip)도, .hwpx 이름의 HWP 5.0 도 시그니처대로 읽는다."""
    hwpx = hwpx_file(hwpx_section(hwpx_paragraph("HWPX 본문")))
    hwp5 = hwp5_file(section(para(wchars("HWP5 본문", 13))))
    assert extract_text_from_upload("resume.hwp", hwpx) == "HWPX 본문"
    assert extract_text_from_upload("resume.HWPX", hwp5) == "HWP5 본문"


def test_upload_hwp_resume_extracts_skills(client, db_session):
    data = hwp5_file(section(
        para(wchars("[경력]", 13)),
        para(wchars("A사 백엔드 개발 5년") + TAB + wchars("Python, Django, Kafka", 13)),
    ))
    response = client.post(
        "/resumes/upload",
        data={"label": "한글 이력서"},
        files={"file": ("이력서.hwp", data, "application/x-hwp")},
        follow_redirects=False,
    )
    assert response.status_code == 303
    resume = db_session.query(Resume).one()
    assert "Kafka" in resume.raw_text
    assert {"Python", "Django", "Kafka"} <= set(resume.extracted_skills)


def test_upload_hwpx_resume(client, db_session):
    data = hwpx_file(hwpx_section(hwpx_paragraph("[스킬]"), hwpx_paragraph("Java, Spring Boot")))
    response = client.post(
        "/resumes/upload",
        data={"label": "HWPX 이력서"},
        files={"file": ("resume.hwpx", data, "application/octet-stream")},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "Spring Boot" in db_session.query(Resume).one().raw_text


def test_upload_encrypted_hwp_shows_message(client, db_session):
    data = hwp5_file(section(para(wchars("비밀", 13))), password=True)
    response = client.post(
        "/resumes/upload",
        data={"label": "암호 문서"},
        files={"file": ("resume.hwp", data, "application/x-hwp")},
    )
    assert response.status_code == 422
    assert "암호가 걸린 한글 문서" in response.text
    assert db_session.query(Resume).count() == 0
