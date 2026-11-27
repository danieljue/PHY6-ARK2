"""all user api views"""

import logging

from common.serializers import ErrorResponseSerializer
from common.views import ApiBaseView
from django.contrib.auth import authenticate, login, logout
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework.permissions import AllowAny
from django.core.cache import caches
from rest_framework.throttling import AnonRateThrottle
from rest_framework.response import Response
from rest_framework.views import APIView
from user.models import Account
from user.serializers import (
    AccountSerializer,
    LoginSerializer,
    UserMeConfigSerializer,
)
from user.src.user_config import UserConfig

logger = logging.getLogger(__name__)


class UserAccountView(ApiBaseView):
    """resolves to /api/user/account/
    GET: return current user account
    """

    @extend_schema(
        responses=AccountSerializer(),
    )
    def get(self, request):
        """get user account"""
        user_id = request.user.id
        account = Account.objects.get(id=user_id)
        account_serializer = AccountSerializer(account)
        return Response(account_serializer.data)


class UserConfigView(ApiBaseView):
    """resolves to /api/user/me/
    GET: return current user config
    POST: update user config
    """

    @extend_schema(responses=UserMeConfigSerializer())
    def get(self, request):
        """get user config"""
        config = UserConfig(request.user.id).get_config()
        serializer = UserMeConfigSerializer(config)

        return Response(serializer.data)

    @extend_schema(
        request=UserMeConfigSerializer(required=False),
        responses={
            200: UserMeConfigSerializer(),
            400: OpenApiResponse(
                ErrorResponseSerializer(), description="Bad request"
            ),
        },
    )
    def post(self, request):
        """update config, allows partial update"""

        data_serializer = UserMeConfigSerializer(
            data=request.data, partial=True
        )
        data_serializer.is_valid(raise_exception=True)
        validated_data = data_serializer.validated_data
        UserConfig(request.user.id).update_config(to_update=validated_data)
        config = UserConfig(request.user.id).get_config()
        serializer = UserMeConfigSerializer(config)

        return Response(serializer.data)


class LoginRateThrottle(AnonRateThrottle):
    """Ten attempts a minute per address.

    Enough for a person who has forgotten which password this deployment uses, not enough to
    walk a list of them. Upstream ships no throttle on the login endpoint, so every instance
    of this fork would otherwise be a free credential-stuffing target -- and the failure path
    answers 400 with a distinguishable body, which makes guessing cheap.
    """

    scope = "login"
    rate = "10/min"
    # Shared across web workers: the default cache is per-process, and with several worker
    # processes a "10 per minute" limit silently becomes ten per worker per minute.
    cache = caches["throttle"]

    def allow_request(self, request, view):
        """Fail open when the cache is unreachable.

        A rate limiter that turns a redis hiccup into "nobody can log in" is worse than the
        risk it addresses: this is a self-hosted archive, not a public login page.
        """
        try:
            return super().allow_request(request, view)
        except Exception:  # noqa: BLE001 - see docstring
            return True


@method_decorator(csrf_exempt, name="dispatch")
class LoginApiView(APIView):
    """resolves to /api/user/login/
    POST: return token and username after successful login
    """

    permission_classes = [AllowAny]
    throttle_classes = [LoginRateThrottle]
    SEC_IN_DAY = 60 * 60 * 24

    @extend_schema(
        request=LoginSerializer(),
        responses={204: OpenApiResponse(description="login successful")},
    )
    def post(self, request, *args, **kwargs):
        """login with username and password"""
        # pylint: disable=no-member
        data_serializer = LoginSerializer(data=request.data)
        data_serializer.is_valid(raise_exception=True)
        validated_data = data_serializer.validated_data

        username = validated_data["username"]
        password = validated_data["password"]
        remember_me = validated_data.get("remember_me")

        user = authenticate(request, username=username, password=password)
        if user is None:
            error = ErrorResponseSerializer({"error": "Invalid credentials"})
            return Response(error.data, status=400)

        if remember_me == "on":
            request.session.set_expiry(self.SEC_IN_DAY * 365)
        else:
            request.session.set_expiry(self.SEC_IN_DAY * 2)

        logger.info(f"expire session in {request.session.get_expiry_age()} secs")

        login(request, user)  # Creates a session for the user
        return Response(status=204)


class LogoutApiView(ApiBaseView):
    """resolves to /api/user/logout/
    POST: handle logout
    """

    @extend_schema(
        responses={204: OpenApiResponse(description="logout successful")}
    )
    def post(self, request, *args, **kwargs):
        """logout user from session"""
        logout(request)
        return Response(status=204)
