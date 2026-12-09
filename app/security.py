"""Local-server hardening: trusted Host + same-origin check for state-changing requests.

JobFit runs on 127.0.0.1 with no login, so any web page the user visits while the
server is up could otherwise (a) submit cross-site forms to it (CSRF — e.g.
delete every posting, or plant a posting) and (b) read pages via DNS rebinding.

- `TrustedHostMiddleware` rejects requests whose `Host` isn't a local name
  (blocks DNS rebinding — the attacker's domain ends up in `Host`).
- `same_origin_guard` rejects POST/PUT/PATCH/DELETE whose `Origin` (or, failing
  that, `Referer`) points at a different host:port than the request itself.
  Browsers always send `Origin` on cross-site form POSTs, so no per-form token
  is needed. Requests carrying neither header (curl, TestClient) pass — they
  aren't a browser-borne CSRF vector.

Every response also carries `SECURITY_HEADERS` (no framing → no clickjacking,
nosniff, same-origin referrer).

Extra hosts (e.g. a LAN IP to open the app from a phone) via the comma-separated
`JOBFIT_ALLOWED_HOSTS` environment variable.
"""

import os
from urllib.parse import urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

DEFAULT_ALLOWED_HOSTS = ("127.0.0.1", "localhost", "testserver")
CROSS_ORIGIN_DETAIL = "다른 사이트에서 보낸 요청은 처리하지 않습니다. JobFit 화면에서 다시 시도해주세요."

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


def allowed_hosts() -> list[str]:
    extra = os.environ.get("JOBFIT_ALLOWED_HOSTS", "")
    return [*DEFAULT_ALLOWED_HOSTS, *(h.strip() for h in extra.split(",") if h.strip())]


def _source_netloc(request: Request) -> str | None:
    """host[:port] the request claims to come from; None when no header says."""
    origin = request.headers.get("origin")
    if origin is not None:
        # "null" (sandboxed iframe, file://, privacy redirects) can't be same-origin.
        return "" if origin == "null" else urlsplit(origin).netloc.lower()
    referer = request.headers.get("referer")
    if referer:
        return urlsplit(referer).netloc.lower()
    return None


def is_cross_origin(request: Request) -> bool:
    if request.method in _SAFE_METHODS:
        return False
    source = _source_netloc(request)
    if source is None:
        return False
    return source != request.headers.get("host", "").lower()


# 모든 응답에 붙이는 헤더.
# - 프레임 금지(클릭재킹): 다른 사이트가 JobFit 을 숨긴 iframe 에 띄워 클릭을 유도하면
#   요청이 JobFit 자기 화면에서 나가므로 same_origin_guard 를 통과한다 — 그래서 아예
#   다른 곳에 끼워 넣지 못하게 한다(구형 브라우저용 X-Frame-Options 병기).
# - nosniff: 내보내기 CSV/JSON/ICS 를 브라우저가 HTML 로 추측해 실행하지 않게.
# - Referrer-Policy same-origin: 원본 공고 링크(외부)로 나갈 때 로컬 주소·쿼리를
#   흘리지 않는다. 같은 출처 요청엔 Referer 가 그대로 가므로 same_origin_guard 의
#   Referer 대체 판정은 영향 없음.
SECURITY_HEADERS = {
    "X-Frame-Options": "DENY",
    "Content-Security-Policy": "frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
}


def install(app: FastAPI) -> None:
    @app.middleware("http")
    async def same_origin_guard(request: Request, call_next):
        if is_cross_origin(request):
            response = JSONResponse({"detail": CROSS_ORIGIN_DETAIL}, status_code=403)
        else:
            response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    # Added last = outermost: a foreign Host is rejected before anything else runs.
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts())
