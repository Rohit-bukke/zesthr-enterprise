"""REST API JWT authentication endpoints: login, refresh, logout, verify, and profile."""
from django.conf import settings
from django.contrib.auth import authenticate
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.organizations.tenancy import organization_ids_for
from core.models import SecurityEvent
from core.permissions import get_employee_profile
from core.services import accounts, jwt_auth


def _user_claims(user):
    employee = get_employee_profile(user)
    return {
        "id": user.pk,
        "username": user.username,
        "email": user.email,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "is_staff": user.is_staff,
        "is_superuser": user.is_superuser,
        "roles": list(user.groups.values_list("name", flat=True)),
        "organization_ids": list(organization_ids_for(user)),
        "employee_id": employee.pk if employee else None,
    }


class JWTLoginAPIView(APIView):
    """Exchange credentials for signed access & refresh JWTs with lockout & audit logging."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        username = str(request.data.get("username", "")).strip()
        password = request.data.get("password", "")
        ip = accounts.client_ip(request)

        if not username or not isinstance(password, str) or not password:
            return Response(
                {"code": "MISSING_CREDENTIALS", "detail": "Username and password are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if accounts.is_login_blocked(username, ip):
            accounts.record_event(SecurityEvent.LOGIN_BLOCKED, request=request, username=username, detail="API JWT login")
            return Response(
                {
                    "code": "LOGIN_BLOCKED",
                    "detail": f"Too many failed attempts. Wait {settings.LOGIN_FAILURE_WINDOW_MINUTES} minutes before retrying.",
                },
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        user = authenticate(request, username=username, password=password)
        if user is None:
            # ModelBackend/auth.authenticate already dispatches user_login_failed -> SecurityEvent.LOGIN_FAILED
            return Response(
                {"code": "INVALID_CREDENTIALS", "detail": "Invalid username or password."},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        if not user.is_active:
            accounts.record_event(SecurityEvent.LOGIN_FAILED, request=request, username=username, detail="API JWT inactive")
            return Response(
                {"code": "INVALID_CREDENTIALS", "detail": "Invalid username or password."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        if accounts.must_change_password(user):
            return Response(
                {
                    "code": "PASSWORD_CHANGE_REQUIRED",
                    "detail": "You must change your password before obtaining API access tokens.",
                },
                status=status.HTTP_403_FORBIDDEN,
            )

        accounts.record_event(SecurityEvent.LOGIN_SUCCESS, request=request, user=user, detail="API JWT login")
        tokens = jwt_auth.issue_token_pair(user)
        response = Response({**tokens, "user": _user_claims(user)}, status=status.HTTP_200_OK)
        if request.data.get("set_cookies"):
            jwt_auth.set_jwt_cookies(response, user, request=request, tokens=tokens)
        return response


class JWTRefreshAPIView(APIView):
    """Rotate refresh token and issue a fresh JWT access/refresh pair."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        raw_refresh = request.data.get("refresh") or request.COOKIES.get(jwt_auth.REFRESH_COOKIE_NAME)
        if not raw_refresh:
            return Response(
                {"code": "MISSING_REFRESH_TOKEN", "detail": "Refresh token is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            user, tokens = jwt_auth.refresh_token_pair(raw_refresh)
        except jwt_auth.JWTAuthError as exc:
            return Response({"code": exc.code, "detail": str(exc)}, status=status.HTTP_401_UNAUTHORIZED)

        response = Response(tokens, status=status.HTTP_200_OK)
        if jwt_auth.REFRESH_COOKIE_NAME in request.COOKIES:
            jwt_auth.set_jwt_cookies(response, user, request=request, tokens=tokens)
        return response


class JWTLogoutAPIView(APIView):
    """Revoke all active JWTs for the current user and clear auth cookies."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        accounts.revoke_tokens(request.user)
        accounts.record_event(SecurityEvent.LOGOUT, request=request, user=request.user, detail="API JWT logout")
        response = Response({"detail": "Signed out and all active tokens revoked."}, status=status.HTTP_200_OK)
        jwt_auth.clear_jwt_cookies(response)
        return response


class JWTVerifyAPIView(APIView):
    """Verify whether a presented access token is currently valid and unrevoked."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        token = request.data.get("token") or jwt_auth.get_bearer_token(request)
        try:
            user, payload = jwt_auth.verify_token(token, expected_type="access")
        except jwt_auth.JWTAuthError as exc:
            return Response({"valid": False, "code": exc.code, "detail": str(exc)}, status=status.HTTP_401_UNAUTHORIZED)
        return Response(
            {"valid": True, "expires_at": payload["exp"], "user": _user_claims(user)},
            status=status.HTTP_200_OK,
        )


class AuthMeAPIView(APIView):
    """Return the authenticated caller's identity, roles, and organization scope."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response({"user": _user_claims(request.user)}, status=status.HTTP_200_OK)
