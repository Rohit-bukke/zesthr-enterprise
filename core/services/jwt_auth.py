"""Signed JWT issuance, verification, revocation, and HttpOnly cookie helpers."""
from datetime import timedelta
import hashlib
import uuid

import jwt
from django.conf import settings
from django.contrib.auth import get_user_model
from django.utils import timezone

from . import accounts

JWT_ALGORITHM = "HS256"
JWT_ISSUER = "hros-portal"
JWT_AUDIENCE = "hros-api"
ACCESS_COOKIE_NAME = "hros_access_token"
REFRESH_COOKIE_NAME = "hros_refresh_token"


class JWTAuthError(Exception):
    """Raised when a JWT is missing, invalid, expired, or revoked."""

    def __init__(self, message, code="invalid_token"):
        super().__init__(message)
        self.code = code


def _signing_key():
    # Derive a fixed 256-bit domain-separated key from Django's SECRET_KEY.
    secret = str(settings.SECRET_KEY).encode("utf-8")
    return hashlib.sha256(b"hros-jwt-v1:" + secret).digest()


def access_ttl_seconds():
    minutes = int(getattr(settings, "JWT_ACCESS_MINUTES", 15))
    return max(60, minutes * 60)


def refresh_ttl_seconds():
    days = int(getattr(settings, "JWT_REFRESH_DAYS", 7))
    return max(3600, days * 86400)


def _encode(user, *, token_type, ttl_seconds, token_ver):
    now = timezone.now()
    payload = {
        "iss": JWT_ISSUER,
        "aud": JWT_AUDIENCE,
        "sub": str(user.pk),
        "username": user.username,
        "tv": int(token_ver),
        "type": token_type,
        "jti": uuid.uuid4().hex,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl_seconds)).timestamp()),
    }
    return jwt.encode(payload, _signing_key(), algorithm=JWT_ALGORITHM)


def issue_token_pair(user):
    """Return access and refresh JWTs bound to the user's current token_version."""
    if not getattr(user, "pk", None) or not user.is_active:
        raise JWTAuthError("Account is inactive.", code="inactive_user")
    tv = accounts.token_version(user)
    access_ttl = access_ttl_seconds()
    refresh_ttl = refresh_ttl_seconds()
    return {
        "access": _encode(user, token_type="access", ttl_seconds=access_ttl, token_ver=tv),
        "refresh": _encode(user, token_type="refresh", ttl_seconds=refresh_ttl, token_ver=tv),
        "token_type": "Bearer",
        "expires_in": access_ttl,
    }


def decode_raw_token(token, *, expected_type="access"):
    if not token or not isinstance(token, str):
        raise JWTAuthError("Authentication token missing.", code="missing_token")
    try:
        payload = jwt.decode(
            token.strip(),
            _signing_key(),
            algorithms=[JWT_ALGORITHM],
            issuer=JWT_ISSUER,
            audience=JWT_AUDIENCE,
            options={"require": ["exp", "iat", "sub", "tv", "type", "jti", "iss", "aud"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise JWTAuthError("Authentication token has expired.", code="token_expired") from exc
    except jwt.InvalidTokenError as exc:
        raise JWTAuthError("Authentication token is invalid.", code="invalid_token") from exc

    if payload.get("type") != expected_type:
        raise JWTAuthError("Unexpected token type.", code="invalid_token_type")
    return payload


def verify_token(token, *, expected_type="access", allow_pending_password_change=False):
    """Verify signature, expiry, active user status, and server-side token_version."""
    payload = decode_raw_token(token, expected_type=expected_type)
    try:
        user_id = int(payload["sub"])
    except (KeyError, TypeError, ValueError) as exc:
        raise JWTAuthError("Token subject is invalid.", code="invalid_token") from exc

    User = get_user_model()
    user = User.objects.filter(pk=user_id, is_active=True).first()
    if user is None:
        raise JWTAuthError("User account not found or inactive.", code="inactive_user")

    current_tv = accounts.token_version(user)
    if int(payload.get("tv", -1)) != current_tv:
        raise JWTAuthError("Token has been revoked.", code="token_revoked")

    if not allow_pending_password_change and accounts.must_change_password(user):
        raise JWTAuthError("Password change is required before accessing this resource.", code="password_change_required")

    return user, payload


def refresh_token_pair(refresh_token):
    """Validate a refresh token and issue a fresh access + refresh pair."""
    user, _ = verify_token(refresh_token, expected_type="refresh", allow_pending_password_change=False)
    return user, issue_token_pair(user)


def get_bearer_token(request):
    auth_header = request.META.get("HTTP_AUTHORIZATION", "")
    if not auth_header:
        return None
    parts = auth_header.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return ""
    return parts[1]


def _cookie_secure(request=None):
    if not settings.DEBUG:
        return True
    if request is not None and request.is_secure():
        return True
    return False


def set_jwt_cookies(response, user, *, request=None, tokens=None):
    """Attach HttpOnly JWT access and refresh cookies to a response."""
    pair = tokens or issue_token_pair(user)
    secure = _cookie_secure(request)
    response.set_cookie(
        ACCESS_COOKIE_NAME,
        pair["access"],
        max_age=access_ttl_seconds(),
        httponly=True,
        samesite="Lax",
        secure=secure,
        path="/",
    )
    response.set_cookie(
        REFRESH_COOKIE_NAME,
        pair["refresh"],
        max_age=refresh_ttl_seconds(),
        httponly=True,
        samesite="Lax",
        secure=secure,
        path="/",
    )
    return pair


def clear_jwt_cookies(response):
    """Remove HttpOnly JWT cookies on logout or invalidation."""
    response.delete_cookie(ACCESS_COOKIE_NAME, path="/", samesite="Lax")
    response.delete_cookie(REFRESH_COOKIE_NAME, path="/", samesite="Lax")
