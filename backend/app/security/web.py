"""Checks on every request to the web backend, before any other code runs."""

from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_BODY_BYTES = 64 * 1024  # the longest question fits many times over
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
DOCS_PATHS = frozenset({"/docs", "/openapi.json"})  # exist only in development


def _refusal(headers: Headers, method: str) -> tuple[int, str] | None:
    if method in SAFE_METHODS:
        return None
    # Browsers say where a request comes from. The session cookie is SameSite=Strict, but that
    # still lets in other subdomains of the same site.
    site = headers.get("sec-fetch-site")
    origin = headers.get("origin")
    if site and site != "same-origin":
        return 403, "Requests from other websites are not allowed."
    if origin and urlsplit(origin).netloc != headers.get("host"):
        return 403, "Requests from other websites are not allowed."
    if "transfer-encoding" in headers:
        return 411, "The length of the request is missing."
    length = headers.get("content-length", "0")
    if not (length.isascii() and length.isdigit()) or int(length) > MAX_BODY_BYTES:
        return 413, "The request is too large."
    return None


class WebSecurityMiddleware:
    def __init__(self, app: ASGIApp, *, https: bool) -> None:
        self._app = app
        self._https = https

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Content-Type-Options"] = "nosniff"
                headers["X-Frame-Options"] = "DENY"
                headers["Referrer-Policy"] = "no-referrer"
                headers.setdefault("Cache-Control", "no-store")
                if scope["path"] not in DOCS_PATHS:
                    headers["Content-Security-Policy"] = (
                        "default-src 'none'; frame-ancestors 'none'"
                    )
                if self._https:
                    headers["Strict-Transport-Security"] = "max-age=31536000"
            await send(message)

        if refusal := _refusal(Headers(scope=scope), scope["method"]):
            status, detail = refusal
            response = JSONResponse({"detail": detail}, status_code=status)
            await response(scope, receive, send_with_headers)
            return
        await self._app(scope, receive, send_with_headers)
