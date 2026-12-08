import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DICTIONARY_PATH = Path(__file__).resolve().parent.parent / "data" / "skills_dictionary.json"

_HAS_KOREAN = re.compile(r"[가-힣]")


@dataclass(frozen=True)
class SkillEntry:
    name: str
    category: str
    terms: tuple[str, ...]  # lowercased name + aliases, used for matching
    related: tuple[str, ...] = ()  # 대체/인접 스킬 이름 (매칭 부분 점수용)


@lru_cache(maxsize=1)
def load_skill_entries() -> tuple[SkillEntry, ...]:
    raw = json.loads(DICTIONARY_PATH.read_text(encoding="utf-8"))
    entries = []
    for category, skills in raw.items():
        for skill in skills:
            terms = tuple({skill["name"].lower(), *[a.lower() for a in skill.get("aliases", [])]})
            entries.append(SkillEntry(
                name=skill["name"], category=category, terms=terms,
                related=tuple(skill.get("related", [])),
            ))
    return tuple(entries)


@lru_cache(maxsize=1)
def related_skill_map() -> dict[str, frozenset[str]]:
    """스킬 이름 → 대체/인접 스킬 이름 집합. 사전의 `related` 를 대칭으로 보정한다
    (A 가 B 를 가리키면 B → A 도 성립하게)."""
    pairs: dict[str, set[str]] = {}
    for entry in load_skill_entries():
        for other in entry.related:
            pairs.setdefault(entry.name, set()).add(other)
            pairs.setdefault(other, set()).add(entry.name)
    return {name: frozenset(v - {name}) for name, v in pairs.items()}


# Common Korean case/topic particles (조사) that attach directly to a noun
# with no space ("인프라를", "거버넌스는"). Used to relax the right-side word
# boundary for Korean terms so a trailing particle doesn't hide an otherwise
# exact match, while still rejecting compound words like "복지카드" (카드 isn't
# a particle) or "인프라스트럭처" (스트럭처 isn't a particle) as a match.
_KOREAN_PARTICLES = (
    "이라는|이라도|이나|이며|이랑|이란|라는|으로|에서|에선|에게|한테|부터|까지|처럼|만큼|보다|밖에|마저|조차|뿐"
    "|은|는|이|가|을|를|의|에|와|과|도|만|로|나|며|랑|란"
)
# 조사는 겹쳐 붙기도 한다 ("쿠버네티스에서는", "파이썬으로도", "자바와의") — 최대 2개.
_KOREAN_PARTICLE_CHAIN = f"(?:{_KOREAN_PARTICLES})(?:{_KOREAN_PARTICLES})?"

# 한 글자 영문 스킬(C, R)은 일반 문장 속 알파벳과 헷갈리기 쉽다 — "C++"/"C#"의 일부,
# "A/B/C 테스트", "시리즈 C 투자", "C-level" 은 스킬이 아니다.
_SINGLE_LETTER_LEFT = r"(?<![a-z0-9/+#.\-])(?<!시리즈 )(?<!series )"
_SINGLE_LETTER_RIGHT = r"(?![a-z0-9+#/\-])"

# 일반 영어 표현과 겹치는 용어의 제외 문맥 (용어 → (앞 lookbehind, 뒤 lookahead)).
_TERM_EXCLUSIONS: dict[str, tuple[str, str]] = {
    "go": (r"(?<!no-)(?<!no )", r"(?!\s*/\s*no)"),  # "Go/No-Go" 의사결정
    "requests": (r"(?<!pull )(?<!merge )(?<!feature )", ""),  # "Pull Requests" 리뷰
}


@lru_cache(maxsize=512)
def term_pattern(term: str) -> re.Pattern:
    # Korean grammar attaches particles (조사) directly to words (e.g. "Python은",
    # "인프라를"), so only guard against splitting *within* a same-script
    # token: an English term's boundary only cares about adjacent latin/digit
    # chars, while a Korean term's boundary only cares about adjacent Korean
    # chars — except a trailing particle, which is grammar, not a new word.
    #
    # Shared with app.services.job_parser for position-keyword matching, since
    # both need the same script-aware boundary behavior.
    # IGNORECASE is the single case-folding strategy — callers pass raw text
    # (job_parser passes untouched posting text; extract_skills no longer
    # pre-lowercases). Terms are still stored lowercased only so alias sets
    # like {"JS", "js"} dedupe to one.
    escaped = re.escape(term)
    if _HAS_KOREAN.search(term):
        left = r"(?<![가-힣])"
        right = rf"(?=[^가-힣]|$|{_KOREAN_PARTICLE_CHAIN}(?![가-힣]))"
    elif len(term) == 1:
        left, right = _SINGLE_LETTER_LEFT, _SINGLE_LETTER_RIGHT
    else:
        left = r"(?<![a-z0-9])"
        # 버전 숫자가 바로 붙는 표기("Vue3", "Java8", "Python3")도 같은 스킬이다.
        # 숫자로 끝나는 용어("ec2", "s3")는 뒤에 숫자가 더 붙으면 다른 단어로 본다.
        right = r"(?![a-z0-9])" if term[-1].isdigit() else r"(?![a-z])"
    extra_left, extra_right = _TERM_EXCLUSIONS.get(term, ("", ""))
    return re.compile(rf"{left}{extra_left}{escaped}{right}{extra_right}", re.IGNORECASE)


def extract_skills(text: str) -> list[dict]:
    """Return unique skill hits found in text as [{"name": ..., "category": ...}, ...].

    겹치는 매치는 긴 쪽만 인정한다 — "Node.js" 안의 "js"(JavaScript), "C++" 안의
    "C", "Google Cloud" 안의 "cloud" 가 별도 스킬로 잡히지 않도록. 결과 순서는
    사전 순서를 따른다.
    """
    if not text:
        return []
    entries = load_skill_entries()
    candidates: list[tuple[int, int, int]] = []  # (start, end, entry index)
    for index, entry in enumerate(entries):
        for term in entry.terms:
            for match in term_pattern(term).finditer(text):
                candidates.append((match.start(), match.end(), index))

    taken: list[tuple[int, int]] = []
    found: set[int] = set()
    for start, end, index in sorted(candidates, key=lambda c: (c[0] - c[1], c[0])):
        # 이미 찾은 스킬의 다른 언급도 범위는 차지한다 — 두 번째 "Node.js" 안의
        # "js" 가 JavaScript 로 잡히지 않도록.
        if any(start < t_end and t_start < end for t_start, t_end in taken):
            continue
        taken.append((start, end))
        found.add(index)
    return [{"name": entries[i].name, "category": entries[i].category} for i in sorted(found)]


def extract_skill_names(text: str) -> list[str]:
    return [hit["name"] for hit in extract_skills(text)]


@lru_cache(maxsize=1)
def skill_category_map() -> dict[str, str]:
    """Skill name -> dictionary category, for grouping already-known skill names."""
    return {entry.name: entry.category for entry in load_skill_entries()}
