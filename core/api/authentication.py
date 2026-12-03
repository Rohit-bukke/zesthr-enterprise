"""Stateless JWT authentication backend for Django REST Framework."""
from rest_framework import authentication, exceptions

from apps.organizations.tenancy import organization_ids_for
from core.services import jwt_auth


class JWTAuthentication(authentication.BaseAuthentication):
    """Authenticate API clients using signed Bearer JWT access tokens."""

    www_authenticate_realm = "hros-api"

    def authenticate_header(self, request):
        return f'Bearer realm="{self.www_authenticate_realm}"'

    def authenticate(self, request):
        token = jwt_auth.get_bearer_token(request)
        if token is None:
            return None
        if token == "":
            raise exceptions.AuthenticationFailed("Malformed Authorization header.", code="invalid_header")

        try:
            user, payload = jwt_auth.verify_token(token, expected_type="access")
        except jwt_auth.JWTAuthError as exc:
            raise exceptions.AuthenticationFailed(str(exc), code=exc.code) from exc

        user._hros_request_organization_ids = list(organization_ids_for(user))
        return (user, payload)
