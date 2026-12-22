"""RFC 9457 problem responses. Bodies carry a stable code and the request ID, never internals."""

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException


class ProblemError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        title: str,
        detail: str = "",
        headers: dict[str, str] | None = None,
        audit: bool = False,
    ) -> None:
        self.status = status
        self.code = code
        self.title = title
        self.detail = detail
        self.headers = headers or {}
        # True when the denial is a security signal worth an audit event.
        self.audit = audit


def not_found(what: str = "resource", *, audit: bool = False) -> ProblemError:
    """Used for both missing and not-permitted resources so existence never leaks."""
    return ProblemError(404, "not_found", "Not found", f"The {what} was not found.", audit=audit)


def forbidden(detail: str = "You do not have permission to do this.") -> ProblemError:
    return ProblemError(403, "forbidden", "Forbidden", detail, audit=True)


def _problem(
    request: Request, status: int, code: str, title: str, detail: str
) -> dict[str, object]:
    return {
        "type": f"https://atlas.example/problems/{code}",
        "title": title,
        "status": status,
        "code": code,
        "detail": detail,
        "request_id": getattr(request.state, "request_id", None),
    }


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ProblemError)
    async def _problem_error(request: Request, exc: ProblemError) -> JSONResponse:
        return JSONResponse(
            _problem(request, exc.status, exc.code, exc.title, exc.detail),
            status_code=exc.status,
            headers=exc.headers,
            media_type="application/problem+json",
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        return JSONResponse(
            _problem(request, exc.status_code, "http_error", "Request failed", ""),
            status_code=exc.status_code,
            media_type="application/problem+json",
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        fields = [".".join(str(p) for p in e["loc"] if p != "body") for e in exc.errors()]
        return JSONResponse(
            _problem(request, 422, "validation_error", "Invalid request", ", ".join(fields)),
            status_code=422,
            media_type="application/problem+json",
        )
