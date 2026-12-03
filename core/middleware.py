from django.conf import settings
from django.contrib import messages
from django.contrib.auth import logout
from django.shortcuts import redirect
from django.urls import reverse

from .services import accounts, jwt_auth


class JWTAuthCookieMiddleware:
    """Authenticate web requests from HttpOnly signed JWT cookies when stateless or session-less,
    and invalidate browser sessions whose token_version was revoked."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        refreshed_tokens = None
        clear_cookies = False

        if request.user.is_authenticated:
            session_tv = request.session.get("_hros_tv")
            if session_tv is not None and int(session_tv) != accounts.token_version(request.user):
                logout(request)
                clear_cookies = True
        else:
            access_cookie = request.COOKIES.get(jwt_auth.ACCESS_COOKIE_NAME)
            refresh_cookie = request.COOKIES.get(jwt_auth.REFRESH_COOKIE_NAME)
            if access_cookie:
                try:
                    user, _ = jwt_auth.verify_token(
                        access_cookie,
                        expected_type="access",
                        allow_pending_password_change=True,
                    )
                    request.user = user
                    request._cached_user = user
                except jwt_auth.JWTAuthError as exc:
                    if exc.code == "token_expired" and refresh_cookie:
                        try:
                            user, refreshed_tokens = jwt_auth.refresh_token_pair(refresh_cookie)
                            request.user = user
                            request._cached_user = user
                        except jwt_auth.JWTAuthError:
                            clear_cookies = True
                    else:
                        clear_cookies = True
            elif refresh_cookie:
                try:
                    user, refreshed_tokens = jwt_auth.refresh_token_pair(refresh_cookie)
                    request.user = user
                    request._cached_user = user
                except jwt_auth.JWTAuthError:
                    clear_cookies = True

        response = self.get_response(request)
        if clear_cookies:
            jwt_auth.clear_jwt_cookies(response)
        elif refreshed_tokens is not None:
            jwt_auth.set_jwt_cookies(response, request.user, request=request, tokens=refreshed_tokens)
        return response


class ForcePasswordChangeMiddleware:
    """Signed-in users flagged `must_change_password` can only change it or sign out."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = request.user
        if user.is_authenticated and accounts.must_change_password(user):
            allowed = (reverse("password_change"), reverse("logout"))
            if request.path not in allowed and not request.path.startswith(settings.STATIC_URL):
                messages.warning(request, "Please choose a new password before continuing.")
                return redirect("password_change")
        return self.get_response(request)


class NeonSessionMiddleware:
    """Revalidate remote sessions; provider outages fail closed for protected pages."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated and request.session.get('_auth_user_backend') == 'core.auth_backends.NeonBackend':
            from django.contrib.auth import logout
            from core.services import neon_auth
            from core.models import NeonIdentity
            try:
                profile = neon_auth.session_user(request.session.get('neon_cookie', ''))
                valid = NeonIdentity.objects.filter(user=request.user, issuer=settings.NEON_AUTH_BASE_URL.rstrip('/'),
                                                    subject=str(profile['id'])).exists()
                if not valid:
                    raise neon_auth.NeonAuthError('Session identity changed.')
                from core.auth_backends import sync_profile_name
                sync_profile_name(request.user, profile)
            except neon_auth.NeonAuthError:
                logout(request)
                return redirect('login')
        return self.get_response(request)


class TenantScopeMiddleware:
    """Cache memberships for this HTTP request only, never on long-lived user objects."""
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated:
            from apps.organizations.tenancy import organization_ids_for
            request.user._hros_request_organization_ids = list(organization_ids_for(request.user))
        return self.get_response(request)
