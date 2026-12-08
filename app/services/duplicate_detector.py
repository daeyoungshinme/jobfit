"""채용공고 중복 감지 — 같은 공고를 두 번 등록하는 것을 막는다.

같은 공고는 보통 세 가지 모습으로 다시 들어온다.

1. 같은 URL — 검색 결과에서 들어오면 추적 파라미터가 붙어 문자열은 달라진다
   (사람인 `relay/view?rec_idx=…&search_uuid=…`). 주요 채용 사이트는 공고 ID 를
   뽑아 비교하고, 그 밖의 사이트는 추적 파라미터·조각(#)을 떼고 비교한다.
2. 거의 같은 본문 — 다른 사이트에 올라온 같은 공고, 또는 URL 없이 붙여넣은 경우.
3. 같은 회사 + 비슷한 제목 — 본문이 조금 고쳐진 재게시. 약한 신호라 경고만 한다.

순수 함수만 둔다 — DB 조회는 라우터가 한다. 공고 수가 개인 사용 규모(수백 건)라
전수 비교로 충분하다.
"""

import re
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit

# 본문 유사도 임계값 (문자 n-gram 자카드).
SAME_TEXT_THRESHOLD = 0.85
# 같은 회사일 때 "비슷한 제목/본문" 으로 볼 임계값.
SIMILAR_TITLE_THRESHOLD = 0.6
SIMILAR_TEXT_THRESHOLD = 0.5
_SHINGLE = 5
_MAX_TEXT = 20_000  # 아주 긴 원문은 앞부분만 비교 (붙여넣기 쓰레기가 뒤에 붙는 경우가 많다)

REASON_LABELS = {
    "same_url": "같은 공고 URL",
    "same_text": "공고 본문이 거의 같음",
    "similar": "같은 회사의 비슷한 공고",
}
_REASON_RANK = {"same_url": 0, "same_text": 1, "similar": 2}

# 사이트별 공고 ID — (호스트 접미사, 경로 정규식 또는 None, ID 쿼리 파라미터 또는 None).
_SITE_ID_RULES: list[tuple[str, str | None, str | None]] = [
    ("wanted.co.kr", r"/wd/(\d+)", None),
    ("saramin.co.kr", None, "rec_idx"),
    ("jobkorea.co.kr", r"/recruit/gi_read/(\d+)", None),
    ("jumpit.saramin.co.kr", r"/position/(\d+)", None),
    ("jobplanet.co.kr", r"/job[-_]postings[-/](\d+)", None),
    ("incruit.com", None, "job"),
    ("linkedin.com", r"/jobs/view/(?:[^/]*?-)?(\d+)", "currentJobId"),
    ("rememberapp.co.kr", r"/job/postings?/(\d+)", None),
]
_TRACKING_PARAM = re.compile(
    r"^(?:utm_.*|fbclid|gclid|ref|ref_.*|t_ref.*|search.*|recommend.*|relaynonce|"
    r"view_type|paid_fl|gz|ismypage|immediately_.*|trk.*|refid|src|source)$",
    re.IGNORECASE,
)


def canonical_url(url: str) -> str:
    """비교용 URL 키. 같은 공고면 같은 키, 빈 URL 이면 빈 문자열."""
    url = (url or "").strip()
    if not url:
        return ""
    parts = urlsplit(url if "://" in url else f"https://{url}")
    host = (parts.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    if not host:
        return ""
    path = parts.path.rstrip("/").lower()
    params = dict(parse_qsl(parts.query))

    # 더 구체적인 호스트(jumpit.saramin)가 먼저 걸리도록 긴 접미사부터.
    for suffix, path_re, param in sorted(_SITE_ID_RULES, key=lambda r: -len(r[0])):
        if host != suffix and not host.endswith("." + suffix):
            continue
        if path_re and (match := re.search(path_re, path)):
            return f"{suffix}:{match.group(1)}"
        if param:
            value = next((v for k, v in params.items() if k.lower() == param.lower()), "")
            if value:
                return f"{suffix}:{value}"
        break

    kept = sorted((k, v) for k, v in params.items() if not _TRACKING_PARAM.match(k))
    query = f"?{urlencode(kept)}" if kept else ""
    return f"{host}{path}{query}"


_COMPANY_NOISE = re.compile(
    r"\(주\)|㈜|\(유\)|\(재\)|\(사\)|주식회사|유한회사|"
    r"\b(?:co\.?,?\s*ltd\.?|inc\.?|corp\.?|corporation|ltd\.?|llc)\b",
    re.IGNORECASE,
)


def normalize_company(name: str) -> str:
    """'(주)티오더' == '티오더' == '주식회사 티오더'."""
    cleaned = _COMPANY_NOISE.sub(" ", name or "")
    return re.sub(r"[\s.,·]+", "", cleaned).casefold()


_TITLE_TOKEN = re.compile(r"[가-힣]+|[a-z0-9+#]+", re.IGNORECASE)
# 제목에 흔히 붙는 꾸밈말 — 비교에서 뺀다.
_TITLE_STOPWORDS = {"채용", "모집", "신입", "경력", "정규직", "계약직", "급구", "상시", "공고", "구인", "및"}


def _title_tokens(title: str, company_key: str) -> set[str]:
    tokens = {t.casefold() for t in _TITLE_TOKEN.findall(title or "")}
    return {t for t in tokens if t not in _TITLE_STOPWORDS and t != company_key and t not in {"주", "유"}}


def _jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _shingles(text: str) -> set[str]:
    compact = re.sub(r"\s+", " ", (text or "")[:_MAX_TEXT]).strip().casefold()
    if len(compact) < _SHINGLE:
        return {compact} if compact else set()
    return {compact[i:i + _SHINGLE] for i in range(len(compact) - _SHINGLE + 1)}


@dataclass(frozen=True)
class DuplicateMatch:
    job: object
    reason: str  # REASON_LABELS 의 키
    score: float  # 0~1, 같은 reason 안에서 정렬용

    @property
    def label(self) -> str:
        return REASON_LABELS[self.reason]


def find_duplicates(
    *, title: str, company: str, url: str, raw_text: str, jobs, exclude_id: int | None = None,
) -> list[DuplicateMatch]:
    """`jobs` 중 입력한 공고와 같은(또는 같아 보이는) 공고. 강한 신호부터 정렬."""
    url_key = canonical_url(url)
    company_key = normalize_company(company)
    title_tokens = _title_tokens(title, company_key)
    text_shingles = _shingles(raw_text)

    found: list[DuplicateMatch] = []
    for job in jobs:
        if exclude_id is not None and job.id == exclude_id:
            continue
        if url_key and canonical_url(job.url) == url_key:
            found.append(DuplicateMatch(job, "same_url", 1.0))
            continue
        text_sim = _jaccard(text_shingles, _shingles(job.raw_text))
        if text_sim >= SAME_TEXT_THRESHOLD:
            found.append(DuplicateMatch(job, "same_text", text_sim))
            continue
        if company_key and normalize_company(job.company) == company_key:
            title_sim = _jaccard(title_tokens, _title_tokens(job.title, company_key))
            if title_sim >= SIMILAR_TITLE_THRESHOLD or text_sim >= SIMILAR_TEXT_THRESHOLD:
                found.append(DuplicateMatch(job, "similar", max(title_sim, text_sim)))
    found.sort(key=lambda m: (_REASON_RANK[m.reason], -m.score))
    return found
