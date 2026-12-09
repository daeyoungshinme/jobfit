"""테스트용 HWP 5.0 / HWPX 파일 생성기 (한글 프로그램 없이 형식 명세대로 만든다).

- HWP 5.0: OLE 복합 파일(CFB v3, 512바이트 섹터). 스트림이 모두 4096바이트 미만이라
  미니 스트림에 담는다. 읽기는 실제 `olefile` 이 하므로 컨테이너 구성이 명세와
  어긋나면 테스트가 실패한다.
- HWPX: zip + OWPML section XML.
"""

import io
import struct
import zipfile
import zlib

_ENDOFCHAIN, _FREESECT, _FATSECT, _NOSTREAM = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD, 0xFFFFFFFF
_SECTOR, _MINI = 512, 64

HWPTAG_PARA_TEXT = 0x10 + 51
HWPTAG_PARA_HEADER = 0x10 + 50


# --- 레코드 ---------------------------------------------------------------------

def record(tag: int, payload: bytes, level: int = 0) -> bytes:
    size = len(payload)
    if size >= 0xFFF:
        return struct.pack("<II", tag | (level << 10) | (0xFFF << 20), size) + payload
    return struct.pack("<I", tag | (level << 10) | (size << 20)) + payload


def wchars(*parts) -> bytes:
    """문자열은 UTF-16LE 로, 정수는 제어 문자 하나(WCHAR)로. 확장 컨트롤은 호출부가 8 WCHAR 로 넣는다."""
    out = b""
    for part in parts:
        out += part.encode("utf-16-le") if isinstance(part, str) else struct.pack("<H", part)
    return out


def extended_control(code: int) -> bytes:
    """인라인·확장 컨트롤 = 코드 + 6 WCHAR 정보 + 코드 (총 8 WCHAR)."""
    return struct.pack("<H", code) + b"tbl " + b"\x00" * 8 + struct.pack("<H", code)


def para(text_payload: bytes, level: int = 0) -> bytes:
    """문단 = PARA_HEADER(내용 무관) + PARA_TEXT."""
    return record(HWPTAG_PARA_HEADER, b"\x00" * 22, level) + record(HWPTAG_PARA_TEXT, text_payload, level + 1)


def section(*paragraphs: bytes, compress: bool = True) -> bytes:
    body = b"".join(paragraphs)
    if not compress:
        return body
    co = zlib.compressobj(9, zlib.DEFLATED, -15)
    return co.compress(body) + co.flush()


def file_header(*, compressed=True, password=False, distribution=False) -> bytes:
    flags = (1 if compressed else 0) | (2 if password else 0) | (4 if distribution else 0)
    head = b"HWP Document File".ljust(32, b"\x00") + struct.pack("<II", 0x05000300, flags)
    return head.ljust(256, b"\x00")


# --- CFB 컨테이너 ----------------------------------------------------------------

def _dir_entry(name, kind, *, left=_NOSTREAM, right=_NOSTREAM, child=_NOSTREAM, start=0, size=0) -> bytes:
    encoded = (name + "\x00").encode("utf-16-le") if name else b""
    return (
        encoded.ljust(64, b"\x00")
        + struct.pack("<HBB", len(encoded), kind, 1)
        + struct.pack("<III", left, right, child)
        + b"\x00" * 16 + b"\x00" * 4 + b"\x00" * 16
        + struct.pack("<IQ", start, size)
    )


def _chain(table: list, start: int, count: int) -> None:
    for i in range(count):
        table[start + i] = start + i + 1 if i < count - 1 else _ENDOFCHAIN


def ole_file(streams: dict[str, bytes]) -> bytes:
    """{"FileHeader": b"...", "BodyText/Section0": b"..."} → CFB 바이트. 깊이 2단계까지."""
    # 디렉터리 트리: 루트 아래 스트림/스토리지, 스토리지 아래 스트림. 형제는 right 로 잇는다.
    top: dict[str, object] = {}
    for path, data in streams.items():
        parts = path.split("/")
        if len(parts) == 1:
            top[parts[0]] = data
        else:
            top.setdefault(parts[0], {})[parts[1]] = data

    entries: list[dict] = [{"name": "Root Entry", "kind": 5}]
    mini = bytearray()
    mini_fat: list[int] = []

    def add_stream(name, data):
        start = len(mini) // _MINI
        count = max(1, -(-len(data) // _MINI))
        mini.extend(data.ljust(count * _MINI, b"\x00"))
        mini_fat.extend([0] * count)
        _chain(mini_fat, start, count)
        entries.append({"name": name, "kind": 2, "start": start, "size": len(data)})
        return len(entries) - 1

    def link_siblings(ids):
        for a, b in zip(ids, ids[1:], strict=False):
            entries[a]["right"] = b
        return ids[0] if ids else _NOSTREAM

    root_kids = []
    for name, value in top.items():
        if isinstance(value, dict):
            entries.append({"name": name, "kind": 1})
            storage_id = len(entries) - 1
            entries[storage_id]["child"] = link_siblings([add_stream(n, d) for n, d in value.items()])
            root_kids.append(storage_id)
        else:
            root_kids.append(add_stream(name, value))
    entries[0]["child"] = link_siblings(root_kids)

    dir_bytes = b"".join(
        _dir_entry(e["name"], e["kind"], right=e.get("right", _NOSTREAM), child=e.get("child", _NOSTREAM),
                   start=e.get("start", 0), size=e.get("size", 0))
        for e in entries
    )
    dir_count = -(-len(dir_bytes) // _SECTOR)
    dir_bytes = dir_bytes.ljust(dir_count * _SECTOR, b"\x00")  # 빈 엔트리(kind 0)로 채움
    # 빈 엔트리의 형제/자식 id 는 NOSTREAM 이어야 한다.
    blank = _dir_entry("", 0)
    dir_bytes = b"".join(
        dir_bytes[i:i + 128] if dir_bytes[i:i + 128].strip(b"\x00") else blank
        for i in range(0, len(dir_bytes), 128)
    )

    minifat_bytes = b"".join(struct.pack("<I", v) for v in mini_fat)
    minifat_count = -(-len(minifat_bytes) // _SECTOR)
    minifat_bytes = minifat_bytes.ljust(minifat_count * _SECTOR, b"\xff")
    ministream_count = -(-len(mini) // _SECTOR)
    ministream_bytes = bytes(mini).ljust(ministream_count * _SECTOR, b"\x00")

    # 섹터 배치: 0 = FAT, 그 뒤 디렉터리 → MiniFAT → 미니 스트림 컨테이너
    dir_start = 1
    minifat_start = dir_start + dir_count
    ministream_start = minifat_start + minifat_count
    total = ministream_start + ministream_count
    assert total <= _SECTOR // 4, "테스트 픽스처는 FAT 섹터 1개 범위 안에서만 만든다"
    fat = [_FREESECT] * (_SECTOR // 4)
    fat[0] = _FATSECT
    _chain(fat, dir_start, dir_count)
    _chain(fat, minifat_start, minifat_count)
    _chain(fat, ministream_start, ministream_count)

    # 루트 엔트리 = 미니 스트림 컨테이너
    root = _dir_entry("Root Entry", 5, child=entries[0]["child"], start=ministream_start, size=len(mini))
    dir_bytes = root + dir_bytes[128:]

    header = (
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 16
        + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6) + b"\x00" * 6
        + struct.pack("<IIIII", 0, 1, dir_start, 0, 4096)
        + struct.pack("<IIII", minifat_start, minifat_count, _ENDOFCHAIN, 0)
        + struct.pack("<I", 0) + struct.pack("<I", _FREESECT) * 108
    )
    assert len(header) == _SECTOR
    fat_bytes = b"".join(struct.pack("<I", v) for v in fat)
    return header + fat_bytes + dir_bytes + minifat_bytes + ministream_bytes


def hwp5_file(*sections: bytes, compressed=True, password=False, distribution=False) -> bytes:
    streams = {"FileHeader": file_header(compressed=compressed, password=password, distribution=distribution)}
    for index, data in enumerate(sections):
        streams[f"BodyText/Section{index}"] = data
    return ole_file(streams)


# --- HWPX ----------------------------------------------------------------------

_HP = "http://www.hancom.co.kr/hwpml/2011/paragraph"


def hwpx_paragraph(*runs: str) -> str:
    return f'<hp:p><hp:run><hp:t>{"".join(runs)}</hp:t></hp:run></hp:p>'


def hwpx_section(*paragraphs: str) -> bytes:
    body = "".join(paragraphs)
    return (f'<?xml version="1.0" encoding="UTF-8"?><hs:sec xmlns:hs="http://www.hancom.co.kr/hwpml/2011/section" '
            f'xmlns:hp="{_HP}">{body}</hs:sec>').encode()


def hwpx_file(*sections: bytes, extra: dict[str, bytes] | None = None) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("mimetype", "application/hwp+zip")
        archive.writestr("Contents/content.hpf", "<opf:package/>")
        for index, data in enumerate(sections):
            archive.writestr(f"Contents/section{index}.xml", data)
        for name, data in (extra or {}).items():
            archive.writestr(name, data)
    return buffer.getvalue()
