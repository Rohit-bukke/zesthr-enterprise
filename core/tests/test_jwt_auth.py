from datetime import timedelta
import json

import jwt
from django.contrib.auth.models import Group
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from core import roles
from core.models import AccountSecurity, SecurityEvent
from core.services import accounts, jwt_auth

from .test_permissions import BaseTest

PW = "pw-12345-x"
NEW_PW = "N3w-Str0ng-Passw0rd!"


class HomeSecurityTests(BaseTest):
    def test_home_page_never_exposes_demo_passwords(self):
        r = self.client.get(reverse("home"))
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "admin123")
        self.assertNotContains(r, "emp123")

    def test_account_pending_requires_authentication(self):
        r = self.client.get(reverse("account_pending"))
        self.assertEqual(r.status_code, 302)
        self.assertIn(reverse("login"), r["Location"])


class JWTAuthenticationTests(BaseTest):
    def _api_post(self, name, data=None, **extra):
        return self.client.post(
            reverse(name),
            data=json.dumps(data or {}),
            content_type="application/json",
            **extra,
        )

    def test_api_login_issues_valid_jwt_pair_and_authenticates_api_requests(self):
        r = self._api_post("api-auth-login", {"username": "hradmin", "password": PW})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertEqual(body["token_type"], "Bearer")
        self.assertIn("access", body)
        self.assertIn("refresh", body)
        self.assertEqual(body["user"]["username"], "hradmin")
        self.assertEqual(SecurityEvent.objects.filter(event_type=SecurityEvent.LOGIN_SUCCESS, user=self.hr_admin).count(), 1)

        me = self.client.get(reverse("api-auth-me"), HTTP_AUTHORIZATION=f"Bearer {body['access']}")
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json()["user"]["username"], "hradmin")

        emps = self.client.get(reverse("api-employees-list"), HTTP_AUTHORIZATION=f"Bearer {body['access']}")
        self.assertEqual(emps.status_code, 200)

    def test_rbac_still_enforced_with_valid_jwt(self):
        r = self._api_post("api-auth-login", {"username": "alice", "password": PW})
        token = r.json()["access"]
        # Alice has no view_employee permission, so /api/v1/employees/ must return 403
        emps = self.client.get(reverse("api-employees-list"), HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(emps.status_code, 403)
        # Self-service leaves endpoint is allowed and returns 200
        leaves = self.client.get(reverse("api-leaves-list"), HTTP_AUTHORIZATION=f"Bearer {token}")
        self.assertEqual(leaves.status_code, 200)

    def test_tampered_expired_and_wrong_type_tokens_are_rejected(self):
        r = self._api_post("api-auth-login", {"username": "alice", "password": PW})
        access = r.json()["access"]
        refresh = r.json()["refresh"]

        # Tampered signature
        bad_token = access[:-4] + ("AAAA" if access[-4:] != "AAAA" else "BBBB")
        self.assertEqual(
            self.client.get(reverse("api-auth-me"), HTTP_AUTHORIZATION=f"Bearer {bad_token}").status_code,
            401,
        )

        # Refresh token cannot be used as access token
        self.assertEqual(
            self.client.get(reverse("api-auth-me"), HTTP_AUTHORIZATION=f"Bearer {refresh}").status_code,
            401,
        )

        # Access token cannot be used on refresh endpoint
        self.assertEqual(
            self._api_post("api-auth-refresh", {"refresh": access}).status_code,
            401,
        )

        # Expired token is rejected
        expired_payload = jwt.decode(access, jwt_auth._signing_key(), algorithms=[jwt_auth.JWT_ALGORITHM],
                                     audience=jwt_auth.JWT_AUDIENCE, issuer=jwt_auth.JWT_ISSUER)
        expired_payload["exp"] = int((timezone.now() - timedelta(minutes=5)).timestamp())
        expired_token = jwt.encode(expired_payload, jwt_auth._signing_key(), algorithm=jwt_auth.JWT_ALGORITHM)
        self.assertEqual(
            self.client.get(reverse("api-auth-me"), HTTP_AUTHORIZATION=f"Bearer {expired_token}").status_code,
            401,
        )

    def test_api_login_enforces_lockout_and_forced_password_change(self):
        for _ in range(5):
            resp = self._api_post("api-auth-login", {"username": "alice", "password": "wrong-password"},
                                  REMOTE_ADDR="198.51.100.77")
            self.assertEqual(resp.status_code, 401)
        blocked = self._api_post("api-auth-login", {"username": "alice", "password": PW},
                                 REMOTE_ADDR="198.51.100.77")
        self.assertEqual(blocked.status_code, 429)
        self.assertEqual(blocked.json()["code"], "LOGIN_BLOCKED")

        accounts.require_password_change(self.bob_user)
        forced = self._api_post("api-auth-login", {"username": "bob", "password": PW},
                                REMOTE_ADDR="198.51.100.78")
        self.assertEqual(forced.status_code, 403)
        self.assertEqual(forced.json()["code"], "PASSWORD_CHANGE_REQUIRED")

    def test_refresh_and_logout_revocation(self):
        r = self._api_post("api-auth-login", {"username": "alice", "password": PW})
        tokens = r.json()

        refreshed = self._api_post("api-auth-refresh", {"refresh": tokens["refresh"]})
        self.assertEqual(refreshed.status_code, 200)
        new_access = refreshed.json()["access"]
        new_refresh = refreshed.json()["refresh"]

        # Logout revokes all existing tokens by bumping token_version
        out = self._api_post("api-auth-logout", HTTP_AUTHORIZATION=f"Bearer {new_access}")
        self.assertEqual(out.status_code, 200)

        self.assertEqual(
            self.client.get(reverse("api-auth-me"), HTTP_AUTHORIZATION=f"Bearer {new_access}").status_code,
            401,
        )
        self.assertEqual(
            self._api_post("api-auth-refresh", {"refresh": new_refresh}).status_code,
            401,
        )

    def test_password_change_and_deactivation_revoke_existing_jwts(self):
        tokens = jwt_auth.issue_token_pair(self.alice_user)
        accounts.mark_password_changed(self.alice_user)
        self.assertEqual(
            self.client.get(reverse("api-auth-me"), HTTP_AUTHORIZATION=f"Bearer {tokens['access']}").status_code,
            401,
        )

        tokens2 = jwt_auth.issue_token_pair(self.bob_user)
        accounts.set_account_active(self.bob_user, False)
        self.assertEqual(
            self.client.get(reverse("api-auth-me"), HTTP_AUTHORIZATION=f"Bearer {tokens2['access']}").status_code,
            401,
        )

    def test_web_login_sets_httponly_jwt_cookies_and_survives_session_loss(self):
        r = self.client.post(reverse("login"), {"username": "alice", "password": PW})
        self.assertEqual(r.status_code, 302)
        self.assertIn(jwt_auth.ACCESS_COOKIE_NAME, r.cookies)
        self.assertTrue(r.cookies[jwt_auth.ACCESS_COOKIE_NAME]["httponly"])
        self.assertIn(jwt_auth.REFRESH_COOKIE_NAME, r.cookies)

        # Simulate stateless serverless container without DB session row
        from django.contrib.sessions.models import Session
        Session.objects.all().delete()

        dash = self.client.get(reverse("dashboard"))
        self.assertEqual(dash.status_code, 200)

        # Logout clears JWT cookies
        out = self.client.post(reverse("logout"))
        self.assertEqual(out.status_code, 302)
        self.assertEqual(out.cookies[jwt_auth.ACCESS_COOKIE_NAME].value, "")
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 302)

    def test_password_change_invalidates_other_browser_session(self):
        client_other = self.client_class()
        self.assertEqual(client_other.post(reverse("login"), {"username": "alice", "password": PW}).status_code, 302)
        self.assertEqual(self.client.post(reverse("login"), {"username": "alice", "password": PW}).status_code, 302)

        # Primary client changes password
        r = self.client.post(reverse("password_change"), {
            "old_password": PW,
            "new_password1": NEW_PW,
            "new_password2": NEW_PW,
        })
        self.assertEqual(r.status_code, 302)
        # Primary client stays signed in
        self.assertEqual(self.client.get(reverse("dashboard")).status_code, 200)
        # Other device's session + JWT cookie are immediately invalidated
        self.assertEqual(client_other.get(reverse("dashboard")).status_code, 302)
