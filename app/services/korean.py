"""한국어 조사 처리 — 앞말의 받침에 맞춰 을/를·이/가·은/는·과/와·으로/로·이나/나 를 고른다.

템플릿에는 `{skill}을(를)` 처럼 **받침 있는 형태(받침 없는 형태)** 표기를 쓰고
`resolve_particles()` 가 실제 조사로 바꾼다. 앞말이 따옴표·괄호로 끝나도
(`"정산 배치 운영"이(가)`) 그 안쪽 마지막 글자를 본다.

영문 기술명은 한국어 독음의 끝소리를 규칙으로 추정한다 — `Python`(파이썬)→을,
`Kafka`(카프카)→를, `MySQL`(…큐엘)→로, `AWS`(…에스)→를, `Git`(깃)→을. 판단할 수
없는 말(기호 등)은 표기를 그대로 남겨 틀린 조사보다 병기가 보이게 한다.
"""

import re

_NONE, _RIEUL, _OTHER = "none", "rieul", "other"  # 받침 없음 / ㄹ 받침 / 그 밖의 받침

_MARKERS = {
    "을(를)": ("을", "를"),
    "이(가)": ("이", "가"),
    "은(는)": ("은", "는"),
    "과(와)": ("과", "와"),
    "이나(나)": ("이나", "나"),
    "으로(로)": ("으로", "로"),
}
_MARKER_RE = re.compile("|".join(re.escape(m) for m in sorted(_MARKERS, key=len, reverse=True)))
_CLOSERS = "\"'”’)]」』>"
_WORD_RE = re.compile(r"[0-9A-Za-z가-힣.+#/_\-]+$")

# 기술명 속 숫자는 영어로 읽는다(S3 에스쓰리, Vue3 뷰쓰리, EC2 이씨투):
# zero one two three four five six seven eight nine → 원·세븐·나인만 받침.
_DIGIT_FINAL = {"1": _OTHER, "7": _OTHER, "9": _OTHER}
# 알파벳 이름의 끝소리 (약어 끝 글자): 엘 엠 엔 알
_LETTER_NAME_FINAL = {"L": _RIEUL, "M": _OTHER, "N": _OTHER, "R": _RIEUL}
_SPECIAL = {"c#": _OTHER, ".net": _OTHER, "c++": _NONE, "datadog": _OTHER}


def _latin_final(word: str) -> str | None:
    lower = word.lower()
    if lower in _SPECIAL:
        return _SPECIAL[lower]
    if lower.endswith(".js"):
        return _NONE  # …제이에스
    if lower.endswith("+"):
        return _NONE  # 플러스
    if lower.endswith("#"):
        return _OTHER  # 샵
    stripped = re.sub(r"[^0-9A-Za-z]+$", "", word)
    if not stripped:
        return None
    last = stripped[-1]
    if last.isdigit():
        return _DIGIT_FINAL.get(last, _NONE)
    # 끝이 대문자 2글자 이상(AWS, MySQL 의 SQL, FastAPI 의 API)이거나 대문자 한 글자로
    # 끝나는 짧은 말(R, C)은 알파벳 이름으로 읽는다.
    caps = re.search(r"[A-Z]+$", stripped)
    if caps and (len(caps.group()) >= 2 or len(stripped) <= 2):
        return _LETTER_NAME_FINAL.get(last, _NONE)
    lower = stripped.lower()
    if lower.endswith("ng"):
        return _OTHER  # 스프링
    if lower.endswith("le") or last == "l":
        return _RIEUL  # 오라클, 엑셀
    if last in "mn":
        return _OTHER  # 테라폼, 파이썬
    if last == "p" and not lower.endswith("oup"):
        return _OTHER  # 하둡 (BeautifulSoup 수프는 받침 없음)
    if lower.endswith(("ck", "ook")):
        return _OTHER  # 슬랙, 노트북
    if re.search(r"(?:^|[^aeiou])[aeiou]t$", lower):
        return _OTHER  # 깃, 로켓 (부트·리액트는 받침 없음)
    if lower.endswith("ab"):
        return _OTHER  # 깃랩
    return _NONE


def final_sound(word: str) -> str | None:
    """마지막 글자의 받침 종류: "none" / "rieul" / "other", 모르면 None."""
    word = word.strip()
    if not word:
        return None
    last = word[-1]
    if "가" <= last <= "힣":
        jong = (ord(last) - 0xAC00) % 28
        if jong == 0:
            return _NONE
        return _RIEUL if jong == 8 else _OTHER
    if re.search(r"[0-9A-Za-z+#]$", word):
        return _latin_final(word)
    return None


def particle(word: str, marker: str) -> str | None:
    """`word` 뒤에 붙일 조사. marker 는 "을(를)" 같은 표기. 판단 불가면 None."""
    sound = final_sound(word)
    if sound is None:
        return None
    with_final, without_final = _MARKERS[marker]
    if marker == "으로(로)":
        return without_final if sound in (_NONE, _RIEUL) else with_final
    return without_final if sound == _NONE else with_final


def josa(word: str, marker: str) -> str:
    """word + 알맞은 조사 (판단 불가면 표기 그대로)."""
    return word + (particle(word, marker) or marker)


def resolve_particles(text: str) -> str:
    """문장 안의 `을(를)`·`이(가)` 등 표기를 앞말에 맞는 조사로 바꾼다."""

    def replace(match: re.Match) -> str:
        before = text[: match.start()].rstrip(_CLOSERS)
        word = _WORD_RE.search(before)
        chosen = particle(word.group(), match.group()) if word else None
        return chosen or match.group()

    return _MARKER_RE.sub(replace, text)
