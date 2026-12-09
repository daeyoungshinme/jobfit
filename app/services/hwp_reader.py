"""한글(HWP) 이력서 텍스트 추출 — HWPX(.hwpx)와 HWP 5.0(.hwp).

- **HWPX**: zip + XML(OWPML). `Contents/section{N}.xml` 의 `<hp:t>` 텍스트를 문단
  (`<hp:p>`) 단위로 모은다. 표 안의 문단도 문서 순서대로 나온다. 표준 라이브러리만 쓴다.
- **HWP 5.0**: OLE 복합 파일(`olefile`). `BodyText/Section{N}` 스트림(보통 raw deflate
  압축)의 레코드 중 `HWPTAG_PARA_TEXT` 의 UTF-16LE 문자열에서 제어 문자를 걷어낸다.
  암호 문서·배포용 문서는 본문이 암호화돼 읽을 수 없으므로 안내 메시지로 거절한다.

확장자보다 파일 시그니처를 믿는다 — .hwp 이름의 HWPX(zip)도 있다.
실패는 사용자에게 그대로 보여줄 한국어 `ValueError` 로 올린다.
"""

import io
import re
import struct
import zipfile
import zlib
from xml.etree import ElementTree

import olefile

_ZIP_MAGIC = b"PK\x03\x04"
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

# 압축 해제 후 크기 상한 — zip/deflate 폭탄 방어 (이력서 본문 XML 은 수 MB 를 넘지 않는다).
_MAX_UNPACKED_BYTES = 30 * 1024 * 1024

UNREADABLE = "한글 파일을 읽을 수 없습니다. 파일이 손상됐을 수 있으니 한글에서 PDF로 저장해 올려주세요."
ENCRYPTED = "암호가 걸린 한글 문서는 읽을 수 없습니다. 한글에서 암호를 해제하거나 PDF로 저장해 올려주세요."
DISTRIBUTION = "배포용(편집 제한) 한글 문서는 본문이 암호화돼 읽을 수 없습니다. 한글에서 PDF로 저장해 올려주세요."


def extract_hwp_text(content: bytes) -> str:
    """.hwp / .hwpx 파일 바이트 → 평문. 형식은 시그니처로 판별한다."""
    if content.startswith(_ZIP_MAGIC):
        return _extract_hwpx(content)
    if content.startswith(_OLE_MAGIC):
        return _extract_hwp5(content)
    raise ValueError(UNREADABLE)


# --- HWPX ---------------------------------------------------------------------

_SECTION_NAME = re.compile(r"^Contents/section(\d+)\.xml$", re.IGNORECASE)


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _extract_hwpx(content: bytes) -> str:
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as exc:
        raise ValueError(UNREADABLE) from exc
    with archive:
        sections = sorted(
            (int(m.group(1)), info)
            for info in archive.infolist()
            if (m := _SECTION_NAME.match(info.filename))
        )
        if not sections:
            raise ValueError(UNREADABLE)
        if sum(info.file_size for _, info in sections) > _MAX_UNPACKED_BYTES:
            raise ValueError(UNREADABLE)
        paragraphs: list[str] = []
        for _, info in sections:
            try:
                paragraphs.extend(_hwpx_section_paragraphs(archive.read(info)))
            except (ElementTree.ParseError, zipfile.BadZipFile, OSError) as exc:
                raise ValueError(UNREADABLE) from exc
    return _join_paragraphs(paragraphs)


def _hwpx_section_paragraphs(xml_bytes: bytes) -> list[str]:
    """문단 순서대로 텍스트. 표 셀 안 문단은 바깥 문단보다 먼저 끝나므로 먼저 나온다."""
    paragraphs: list[str] = []
    stack: list[list[str]] = []  # 열린 <p> 마다 모으는 조각
    for event, element in ElementTree.iterparse(io.BytesIO(xml_bytes), events=("start", "end")):
        name = _local(element.tag)
        if event == "start":
            if name == "p":
                stack.append([])
            continue
        if name == "t" and stack:
            stack[-1].append(_hwpx_run_text(element))
        elif name == "p" and stack:
            paragraphs.append("".join(stack.pop()))
            element.clear()
    return paragraphs


def _hwpx_run_text(t_element) -> str:
    """<hp:t>글자<hp:tab/>글자<hp:lineBreak/>…</hp:t> → 평문."""
    pieces = [t_element.text or ""]
    for child in t_element:
        name = _local(child.tag)
        if name == "tab":
            pieces.append("\t")
        elif name == "lineBreak":
            pieces.append("\n")
        pieces.append(child.tail or "")
    return "".join(pieces)


# --- HWP 5.0 ------------------------------------------------------------------

_FLAG_COMPRESSED = 0x1
_FLAG_PASSWORD = 0x2
_FLAG_DISTRIBUTION = 0x4

_HWPTAG_PARA_TEXT = 0x10 + 51  # HWPTAG_BEGIN + 51

# 제어 문자 — 한 글자짜리(그대로 의미가 있는 것만 치환)와, 뒤에 7 WCHAR 를 더 차지하는
# 인라인·확장 컨트롤(8 WCHAR = 16바이트). HWP 5.0 문서 형식 명세 "문단 텍스트".
_EXTENDED_CONTROLS = frozenset({1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23})
_CHAR_REPLACEMENTS = {9: "\t", 10: "\n", 13: "\n", 24: "-", 30: " ", 31: " "}


def _extract_hwp5(content: bytes) -> str:
    try:
        ole = olefile.OleFileIO(io.BytesIO(content))
    except OSError as exc:
        raise ValueError(UNREADABLE) from exc
    with ole:
        if not ole.exists("FileHeader"):
            raise ValueError(UNREADABLE)
        header = ole.openstream("FileHeader").read(256)
        if not header.startswith(b"HWP Document File") or len(header) < 40:
            raise ValueError(UNREADABLE)
        (flags,) = struct.unpack_from("<I", header, 36)
        if flags & _FLAG_PASSWORD:
            raise ValueError(ENCRYPTED)
        if flags & _FLAG_DISTRIBUTION:
            raise ValueError(DISTRIBUTION)
        sections = sorted(
            int(path[1][len("Section"):])
            for path in ole.listdir()
            if len(path) == 2 and path[0] == "BodyText" and re.fullmatch(r"Section\d+", path[1])
        )
        if not sections:
            raise ValueError(UNREADABLE)
        paragraphs: list[str] = []
        for number in sections:
            raw = ole.openstream(f"BodyText/Section{number}").read()
            data = _inflate(raw) if flags & _FLAG_COMPRESSED else raw
            paragraphs.extend(_hwp5_paragraphs(data))
    return _join_paragraphs(paragraphs)


def _inflate(raw: bytes) -> bytes:
    decompressor = zlib.decompressobj(-15)  # raw deflate (zlib 헤더 없음)
    try:
        data = decompressor.decompress(raw, _MAX_UNPACKED_BYTES)
    except zlib.error as exc:
        raise ValueError(UNREADABLE) from exc
    if decompressor.unconsumed_tail:
        raise ValueError(UNREADABLE)  # 상한 초과
    return data


def iter_records(data: bytes):
    """(tag_id, payload) — 레코드 헤더: tag 10bit · level 10bit · size 12bit(0xFFF 면 다음 4바이트)."""
    offset, end = 0, len(data)
    while offset + 4 <= end:
        (header,) = struct.unpack_from("<I", data, offset)
        offset += 4
        tag, size = header & 0x3FF, (header >> 20) & 0xFFF
        if size == 0xFFF:
            if offset + 4 > end:
                return
            (size,) = struct.unpack_from("<I", data, offset)
            offset += 4
        if offset + size > end:
            return  # 잘린 레코드 — 앞까지만 쓴다
        yield tag, data[offset:offset + size]
        offset += size


def _hwp5_paragraphs(data: bytes) -> list[str]:
    return [decode_para_text(payload) for tag, payload in iter_records(data) if tag == _HWPTAG_PARA_TEXT]


def decode_para_text(payload: bytes) -> str:
    """PARA_TEXT 의 UTF-16LE WCHAR 열에서 제어 문자를 걷어낸 문단 텍스트."""
    out: list[str] = []
    count = len(payload) // 2
    index = 0
    while index < count:
        (code,) = struct.unpack_from("<H", payload, index * 2)
        if code >= 32:
            out.append(chr(code))
            index += 1
            continue
        if code in _EXTENDED_CONTROLS:
            if code in _CHAR_REPLACEMENTS:  # 탭은 확장 크기지만 글자로 남긴다
                out.append(_CHAR_REPLACEMENTS[code])
            index += 8
            continue
        out.append(_CHAR_REPLACEMENTS.get(code, ""))
        index += 1
    # 서로게이트 쌍(이모지 등)은 WCHAR 두 개로 들어오므로 마지막에 한 번에 디코드한다.
    text = "".join(out)
    return text.encode("utf-16", "surrogatepass").decode("utf-16", "replace").rstrip("\n")


def _join_paragraphs(paragraphs: list[str]) -> str:
    text = "\n".join(p.rstrip() for p in paragraphs)
    return re.sub(r"\n{3,}", "\n\n", text).strip()
