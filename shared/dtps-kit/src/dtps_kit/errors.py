"""Errors that become RFC 9457 problem responses."""

from dataclasses import dataclass, field


@dataclass
class ApiError(Exception):
    status: int
    code: str
    title: str
    retry_after: int | None = None
    errors: list[dict[str, str]] = field(default_factory=list)


def not_found() -> ApiError:
    return ApiError(404, "NOT_FOUND", "The resource does not exist")


def forbidden(title: str = "You do not have permission for this action") -> ApiError:
    return ApiError(403, "FORBIDDEN", title)


def unauthorized(title: str = "Sign in to continue") -> ApiError:
    return ApiError(401, "UNAUTHORIZED", title)


def conflict(code: str, title: str) -> ApiError:
    return ApiError(409, code, title)


def invalid(field_name: str, code: str, message: str) -> ApiError:
    problem = {"field": field_name, "code": code, "message": message}
    return ApiError(422, "VALIDATION_ERROR", "Some fields are not valid", errors=[problem])


def unavailable(title: str = "The service is temporarily unavailable") -> ApiError:
    return ApiError(503, "UNAVAILABLE", title, retry_after=2)
