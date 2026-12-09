import io
import logging
import re
from dataclasses import dataclass

import pdfplumber
from docx import Document
from docx.text.paragraph import Paragraph

from app.constants import RESUME_OCR_DPI, RESUME_OCR_MAX_PAGES
from app.services.hwp_reader import extract_hwp_text
from app.services.ocr import ocr_image

logger = logging.getLogger("jobfit.resume_parser")

# 이보다 글자가 적은 PDF 페이지는 스캔(이미지) 페이지로 보고 OCR 한다 —
# 쪽 번호나 머리글 몇 글자만 텍스트로 박힌 스캔본도 있다.
_MIN_PAGE_TEXT_CHARS = 20


@dataclass(frozen=True)
class ExtractedText:
    text: str
    ocr_pages: int = 0  # OCR 로 읽은 쪽 수
    unread_pages: int = 0  # 스캔 페이지인데 읽지 못한 쪽 수 (OCR 쪽수 상한 초과 / OCR 실패)


def extract_upload(filename: str, content: bytes) -> ExtractedText:
    """Extract plain text from an uploaded résumé file (PDF, DOCX, HWP/HWPX, or TXT).

    스캔(이미지) PDF 는 텍스트가 없는 페이지만 골라 OCR 한다(`_extract_pdf`).
    """
    lower = filename.lower()
    if lower.endswith(".pdf"):
        return _extract_pdf(content)
    if lower.endswith(".docx"):
        return ExtractedText(_extract_docx(content))
    if lower.endswith((".hwp", ".hwpx")):
        return ExtractedText(extract_hwp_text(content))
    if lower.endswith(".txt"):
        return ExtractedText(_decode_text(content))
    raise ValueError(f"지원하지 않는 파일 형식입니다: {filename}")


def extract_text_from_upload(filename: str, content: bytes) -> str:
    return extract_upload(filename, content).text


def _decode_text(content: bytes) -> str:
    """Decode a .txt upload, falling back from UTF-8 to CP949.

    Plain UTF-8-only decoding silently mangles the EUC-KR/CP949 text files
    that older Korean-Windows editors (e.g. legacy Notepad) still produce.
    """
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return content.decode("cp949")
    except UnicodeDecodeError:
        return content.decode("utf-8", errors="replace")


_HAS_WORD_CHAR = re.compile(r"[0-9A-Za-z가-힣]")


def clean_ocr_text(text: str) -> str:
    """OCR 결과의 잡음 정리 — 글자·숫자가 하나도 없는 줄("=", ">", "—")을 버리고
    빈 줄 연속을 하나로 줄인다. 내용이 있는 줄은 오인식이 있어도 그대로 둔다
    (사용자가 수정 화면에서 고친다)."""
    lines = [line.rstrip() for line in (text or "").splitlines()]
    kept = [line if _HAS_WORD_CHAR.search(line) else "" for line in lines]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


_PDF_UNREADABLE = "PDF 파일을 읽을 수 없습니다. 파일이 손상되었거나 암호로 보호되어 있을 수 있습니다."


def _extract_pdf(content: bytes) -> ExtractedText:
    """페이지마다 텍스트 레이어를 읽고, 거의 비어 있는 페이지는 렌더링해 OCR 한다.

    - OCR 은 최대 `RESUME_OCR_MAX_PAGES` 쪽 (한 쪽에 수 초 걸린다).
    - Tesseract 가 없는 등 OCR 이 실패하면 남은 스캔 페이지도 건너뛴다. 읽은 글자가
      하나도 없을 때만 그 안내 메시지를 `ValueError` 로 올린다 — 텍스트 PDF 에 섞인
      그림 한 장 때문에 업로드가 막히지 않도록.
    """
    parts: list[str] = []
    ocr_pages = unread_pages = 0
    ocr_error: str | None = None
    try:
        pdf = pdfplumber.open(io.BytesIO(content))
    except Exception as exc:
        raise ValueError(_PDF_UNREADABLE) from exc
    with pdf:
        for page in pdf.pages:
            try:
                page_text = page.extract_text() or ""
            except Exception as exc:
                raise ValueError(_PDF_UNREADABLE) from exc
            if len(page_text.strip()) >= _MIN_PAGE_TEXT_CHARS:
                parts.append(page_text)
                continue
            if ocr_error is not None or ocr_pages >= RESUME_OCR_MAX_PAGES:
                unread_pages += 1
                if page_text.strip():
                    parts.append(page_text)
                continue
            try:
                image = page.to_image(resolution=RESUME_OCR_DPI).original
                recognized = ocr_image(image)
            except RuntimeError as exc:  # Tesseract 미설치·언어팩 없음 — 한국어 안내 메시지
                ocr_error = str(exc)
                unread_pages += 1
                if page_text.strip():
                    parts.append(page_text)
                continue
            except Exception:  # 렌더링 실패 등 — 그 페이지 OCR 만 포기
                logger.warning("PDF 페이지 렌더링/OCR 실패 — 건너뜁니다", exc_info=True)
                unread_pages += 1
                if page_text.strip():
                    parts.append(page_text)
                continue
            ocr_pages += 1
            # 스캔본에 박힌 몇 글자(쪽 번호 등)보다 OCR 결과가 낫다.
            recognized = clean_ocr_text(recognized)
            parts.append(recognized if recognized.strip() else page_text)

    text = "\n".join(part for part in parts if part.strip())
    if not text.strip() and ocr_error:
        raise ValueError(f"글자가 없는 스캔 PDF로 보여 OCR로 읽으려 했지만 실패했습니다. {ocr_error}")
    return ExtractedText(text, ocr_pages=ocr_pages, unread_pages=unread_pages)


def _extract_docx(content: bytes) -> str:
    """본문을 **문서 순서대로** 읽는다 — 문단과 표가 섞인 순서를 지키고 셀 안의 표도 읽는다.

    한국어 이력서 양식은 표가 많다. 예전처럼 표를 문단 뒤에 몰아 붙이면 '경력' 표가
    자기소개 아래로 밀려 섹션 인식이 틀어지고, `row.cells` 는 병합 셀을 칸 수만큼
    되풀이했다. XML 을 직접 걸으면 가로 병합은 `<w:tc>` 하나(gridSpan), 세로 병합의
    이어지는 칸은 빈 셀이라 중복이 생기지 않는다.
    """
    try:
        document = Document(io.BytesIO(content))
        paragraphs: list[str] = []
        _collect_docx_text(document.element.body, document, paragraphs)
    except Exception as exc:
        raise ValueError("DOCX 파일을 읽을 수 없습니다. 파일이 손상되었거나 지원하지 않는 형식일 수 있습니다.") from exc
    return "\n".join(paragraphs)


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _collect_docx_text(container, parent, out: list[str]) -> None:
    """`<w:body>`·`<w:tc>`·`<w:sdtContent>` 의 문단·표를 순서대로 `out` 에 모은다."""
    for child in container.iterchildren():
        if child.tag == f"{_W}p":
            text = Paragraph(child, parent).text
            if text.strip():
                out.append(text)
        elif child.tag == f"{_W}tbl":
            for row in child.iterchildren(f"{_W}tr"):
                for cell in row.iterchildren(f"{_W}tc"):
                    _collect_docx_text(cell, parent, out)
        elif child.tag == f"{_W}sdt":  # 콘텐츠 컨트롤(양식 칸) 안의 본문
            content = child.find(f"{_W}sdtContent")
            if content is not None:
                _collect_docx_text(content, parent, out)
