import json
from typing import Any

from fastapi import HTTPException, Request, Response
from itsdangerous import BadSignature, URLSafeTimedSerializer

from app.config import get_settings

SESSION_COOKIE = "cfp_session"
MAX_AGE = 60 * 60 * 24 * 14


def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().session_secret, salt="cfp-auth")


def _use_secure_cookie(request: Request | None) -> bool:
    if request is not None:
        if request.url.scheme == "https":
            return True
        if request.headers.get("x-forwarded-proto", "").split(",")[0].strip() == "https":
            return True
    return get_settings().app_origin.startswith("https")


def set_session(
    response: Response, data: dict[str, Any], request: Request | None = None
) -> None:
    token = _serializer().dumps(data)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        max_age=MAX_AGE,
        httponly=True,
        samesite="lax",
        secure=_use_secure_cookie(request),
    )


def clear_session(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE)


def read_session(request: Request) -> dict[str, Any] | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    try:
        return _serializer().loads(token, max_age=MAX_AGE)
    except BadSignature:
        return None


def require_auth(request: Request) -> None:
    sess = read_session(request)
    if not sess or not sess.get("authenticated"):
        raise HTTPException(status_code=401, detail="Not authenticated")


def session_json(request: Request) -> dict[str, Any]:
    sess = read_session(request)
    if not sess or not sess.get("authenticated"):
        raise HTTPException(status_code=401, detail="Not authenticated")
    return sess