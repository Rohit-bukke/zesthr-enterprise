from django.urls import path
from rest_framework.routers import DefaultRouter

from .auth_views import (
    AuthMeAPIView,
    JWTLoginAPIView,
    JWTLogoutAPIView,
    JWTRefreshAPIView,
    JWTVerifyAPIView,
)
from .views import (
    AttendanceViewSet,
    EmployeeViewSet,
    LeaveApplicationViewSet,
    SalaryViewSet,
)


router = DefaultRouter()

router.register(
    "employees",
    EmployeeViewSet,
    basename="api-employees",
)

router.register(
    "attendance",
    AttendanceViewSet,
    basename="api-attendance",
)

router.register(
    "leaves",
    LeaveApplicationViewSet,
    basename="api-leaves",
)

router.register(
    "payroll",
    SalaryViewSet,
    basename="api-payroll",
)

urlpatterns = [
    path("auth/login/", JWTLoginAPIView.as_view(), name="api-auth-login"),
    path("auth/refresh/", JWTRefreshAPIView.as_view(), name="api-auth-refresh"),
    path("auth/logout/", JWTLogoutAPIView.as_view(), name="api-auth-logout"),
    path("auth/verify/", JWTVerifyAPIView.as_view(), name="api-auth-verify"),
    path("auth/me/", AuthMeAPIView.as_view(), name="api-auth-me"),
] + router.urls