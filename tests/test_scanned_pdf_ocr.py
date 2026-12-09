"""스캔(이미지) PDF 이력서 OCR — 페이지별 폴백, 쪽수 상한, 실패 처리, 업로드 안내."""

import io

import pytest
from PIL import Image

from app.models import Resume
from app.services import resume_parser
from app.services.resume_parser import clean_ocr_text, extract_upload


def _image_pdf(pages: int = 1) -> bytes:
    """글자 레이어 없이 이미지만 든 PDF (스캔본과 같은 모양)."""
    images = [Image.new("RGB", (400, 560), "white") for _ in range(pages)]
    buffer = io.BytesIO()
    images[0].save(buffer, "PDF", resolution=72, save_all=True, append_images=images[1:])
    return buffer.getvalue()


class _FakePage:
    def __init__(self, text: str, render_error: Exception | None = None):
        self._text, self._render_error = text, render_error

    def extract_text(self):
        return self._text

    def to_image(self, resolution):
        if self._render_error:
            raise self._render_error
        return type("Rendered", (), {"original": Image.new("RGB", (10, 10))})()


class _FakePdf:
    def __init__(self, pages):
        self.pages = pages

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _use_pages(monkeypatch, pages):
    monkeypatch.setattr(resume_parser.pdfplumber, "open", lambda _f: _FakePdf(pages))


def _ocr_returns(monkeypatch, text="OCR로 읽은 경력 Python Django"):
    calls = []

    def fake(image):
        calls.append(image.size)
        return text

    monkeypatch.setattr(resume_parser, "ocr_image", fake)
    return calls


# --- 실제 렌더링 경로 -----------------------------------------------------------

def test_image_only_pdf_is_rendered_and_ocrd(monkeypatch):
    calls = _ocr_returns(monkeypatch)
    result = extract_upload("scan.pdf", _image_pdf(pages=2))
    assert result.ocr_pages == 2
    assert result.unread_pages == 0
    assert result.text.count("OCR로 읽은 경력") == 2
    # 72pt 페이지를 300dpi 로 렌더링 → 약 4.2배
    assert calls[0][0] > 1500


def test_image_only_pdf_without_tesseract_raises_guidance():
    # conftest 의 기본 스텁 = Tesseract 없음
    with pytest.raises(ValueError, match="스캔 PDF로 보여 OCR로 읽으려 했지만 실패했습니다. Tesseract-OCR"):
        extract_upload("scan.pdf", _image_pdf())


# --- 페이지별 판단 --------------------------------------------------------------

def test_text_pages_skip_ocr_and_only_scanned_pages_are_ocrd(monkeypatch):
    _use_pages(monkeypatch, [_FakePage("텍스트 레이어가 있는 첫 페이지입니다 Kotlin Spring"), _FakePage("")])
    calls = _ocr_returns(monkeypatch, "두 번째 페이지 OCR Kafka")
    result = extract_upload("mixed.pdf", b"%PDF")
    assert len(calls) == 1
    assert result.ocr_pages == 1
    assert "Kotlin" in result.text and "Kafka" in result.text


def test_page_with_only_a_page_number_is_treated_as_scanned(monkeypatch):
    _use_pages(monkeypatch, [_FakePage("- 1 -")])
    _ocr_returns(monkeypatch, "스캔 본문")
    result = extract_upload("scan.pdf", b"%PDF")
    assert result.text == "스캔 본문"  # OCR 결과가 쪽 번호보다 우선


def test_ocr_page_limit(monkeypatch):
    monkeypatch.setattr(resume_parser, "RESUME_OCR_MAX_PAGES", 2)
    _use_pages(monkeypatch, [_FakePage("") for _ in range(5)])
    calls = _ocr_returns(monkeypatch)
    result = extract_upload("long.pdf", b"%PDF")
    assert len(calls) == 2
    assert (result.ocr_pages, result.unread_pages) == (2, 3)


def test_missing_tesseract_keeps_text_pages(monkeypatch):
    _use_pages(monkeypatch, [_FakePage("텍스트 레이어가 있는 페이지 Python FastAPI 개발"), _FakePage("")])
    result = extract_upload("mixed.pdf", b"%PDF")  # 기본 스텁 = Tesseract 없음
    assert "Python" in result.text
    assert (result.ocr_pages, result.unread_pages) == (0, 1)


def test_render_failure_skips_only_that_page(monkeypatch, caplog):
    _use_pages(monkeypatch, [_FakePage("12", render_error=OSError("broken image")), _FakePage("")])
    _ocr_returns(monkeypatch, "두 번째 페이지")
    result = extract_upload("scan.pdf", b"%PDF")
    assert result.text == "12\n두 번째 페이지"
    assert (result.ocr_pages, result.unread_pages) == (1, 1)
    assert "렌더링/OCR 실패" in caplog.text


def test_non_pdf_uploads_report_no_ocr():
    result = extract_upload("resume.txt", "경력 3년".encode())
    assert (result.text, result.ocr_pages, result.unread_pages) == ("경력 3년", 0, 0)


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("On!\n\n=\n\n>\n백엔드 개발자\n\n\n\n- Python", "On!\n\n백엔드 개발자\n\n- Python"),
        ("  —  \n경력", "경력"),
        ("", ""),
    ],
)
def test_clean_ocr_text(raw, expected):
    assert clean_ocr_text(raw) == expected


# --- 업로드 라우트 --------------------------------------------------------------

def _upload(client, content: bytes, label="스캔 이력서"):
    return client.post(
        "/resumes/upload",
        data={"label": label},
        files={"file": ("scan.pdf", content, "application/pdf")},
        follow_redirects=False,
    )


def test_upload_scanned_pdf_creates_resume_with_ocr_notice(client, db_session, monkeypatch):
    _ocr_returns(monkeypatch, "경력 5년 백엔드 개발\nPython, Django, Kafka")
    response = _upload(client, _image_pdf())
    assert response.status_code == 303
    assert "msg=resume_uploaded_ocr" in response.headers["location"]
    assert "partial" not in response.headers["location"]
    resume = db_session.query(Resume).filter_by(label="스캔 이력서").one()
    assert resume.extracted_skills == ["Python", "Django", "Kafka"]
    assert resume.total_years == 5


def test_upload_partial_ocr_notice(client, monkeypatch):
    monkeypatch.setattr(resume_parser, "RESUME_OCR_MAX_PAGES", 1)
    _ocr_returns(monkeypatch)
    response = _upload(client, _image_pdf(pages=2))
    assert "msg=resume_uploaded_ocr_partial" in response.headers["location"]


def test_upload_scanned_pdf_without_tesseract_shows_guidance(client, db_session):
    response = _upload(client, _image_pdf())
    assert response.status_code == 422
    assert "Tesseract-OCR이 설치되어 있지 않습니다" in response.text
    assert db_session.query(Resume).count() == 0


def test_ocr_flash_message_renders(client, resume_factory):
    resume = resume_factory()
    text = client.get(f"/resumes/{resume.id}", params={"msg": "resume_uploaded_ocr_partial"}).text
    assert "OCR은 최대 10쪽" in text
