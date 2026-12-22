"""
Tests for GlobalRateLimitMiddleware. They use an in-memory fake Redis and need
no database or Redis server.
"""
from unittest import mock

from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, override_settings
from rest_framework_simplejwt.tokens import AccessToken

from backend import middleware
from backend.middleware import (
    GlobalRateLimitMiddleware,
    SlidingWindowCounter,
    _get_client_ip,
    _get_jwt_user_id,
)


class FakeRedis:
    """Just enough of redis-py for SlidingWindowCounter (incr/expire/get)."""

    def __init__(self):
        self.data = {}

    def pipeline(self):
        return FakePipeline(self)


class FakePipeline:
    def __init__(self, redis):
        self.redis, self.ops = redis, []

    def incr(self, key):
        self.ops.append(("incr", key))

    def expire(self, key, ttl):
        self.ops.append(("expire", key))

    def get(self, key):
        self.ops.append(("get", key))

    def execute(self):
        out = []
        for op, key in self.ops:
            if op == "incr":
                self.redis.data[key] = self.redis.data.get(key, 0) + 1
                out.append(self.redis.data[key])
            elif op == "expire":
                out.append(True)
            else:
                value = self.redis.data.get(key)
                out.append(None if value is None else str(value))
        return out


class BrokenRedis:
    def pipeline(self):
        raise ConnectionError("redis down")


TIERS = {
    "AUTHENTICATED": {"LIMIT": 5, "WINDOW": 60},
    "ANONYMOUS": {"LIMIT": 2, "WINDOW": 60},
}


def _token_for(user_id):
    token = AccessToken()
    token["user_id"] = user_id
    return str(token)


class SlidingWindowCounterTests(SimpleTestCase):
    def test_blocks_after_limit_in_one_window(self):
        counter = SlidingWindowCounter(FakeRedis(), limit=3, window=60)
        with mock.patch("backend.middleware.time.time", return_value=6000.0):
            results = [counter.is_allowed("k")[0] for _ in range(5)]
        self.assertEqual(results, [True, True, True, False, False])

    def test_previous_window_is_weighted(self):
        redis = FakeRedis()
        counter = SlidingWindowCounter(redis, limit=10, window=60)
        with mock.patch("backend.middleware.time.time", return_value=6000.0):  # slot 100, start
            for _ in range(10):
                counter.is_allowed("k")
        # Halfway into the next window the previous bucket still counts ~50%.
        with mock.patch("backend.middleware.time.time", return_value=6090.0):  # slot 101, 30s in
            allowed, estimated = counter.is_allowed("k")
        self.assertTrue(allowed)
        self.assertEqual(estimated, 6)  # 10 * 0.5 + 1

    def test_fails_open_when_redis_is_down(self):
        counter = SlidingWindowCounter(BrokenRedis(), limit=1, window=60)
        self.assertEqual(counter.is_allowed("k"), (True, 0))


@override_settings(RATE_LIMIT_TRUSTED_PROXIES={"10.0.0.1"})
class ClientIpTests(SimpleTestCase):
    def test_forwarded_header_ignored_from_untrusted_peer(self):
        request = RequestFactory().get("/", REMOTE_ADDR="1.2.3.4", HTTP_X_FORWARDED_FOR="9.9.9.9")
        self.assertEqual(_get_client_ip(request), "1.2.3.4")

    def test_forwarded_header_used_from_trusted_proxy(self):
        request = RequestFactory().get(
            "/", REMOTE_ADDR="10.0.0.1", HTTP_X_FORWARDED_FOR="9.9.9.9, 10.0.0.1"
        )
        self.assertEqual(_get_client_ip(request), "9.9.9.9")


class JwtUserTests(SimpleTestCase):
    def _request(self, header):
        return RequestFactory().get("/", HTTP_AUTHORIZATION=header)

    @mock.patch("auth_app.selectors.auth_selectors.is_access_token_blacklisted", return_value=False)
    def test_valid_token_returns_user_id(self, _):
        self.assertEqual(_get_jwt_user_id(self._request(f"Bearer {_token_for(7)}")), 7)

    @mock.patch("auth_app.selectors.auth_selectors.is_access_token_blacklisted", return_value=True)
    def test_blacklisted_token_is_anonymous(self, _):
        self.assertIsNone(_get_jwt_user_id(self._request(f"Bearer {_token_for(7)}")))

    def test_garbage_and_missing_tokens_are_anonymous(self):
        self.assertIsNone(_get_jwt_user_id(self._request("Bearer not-a-token")))
        self.assertIsNone(_get_jwt_user_id(RequestFactory().get("/")))


@override_settings(RATE_LIMIT_ENABLED=True, RATE_LIMIT=TIERS, RATE_LIMIT_TRUSTED_PROXIES=set())
class MiddlewareTests(SimpleTestCase):
    def setUp(self):
        self.redis = FakeRedis()
        patcher = mock.patch.object(middleware, "_get_redis_client", return_value=self.redis)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.mw = GlobalRateLimitMiddleware(lambda request: HttpResponse("ok"))
        self.rf = RequestFactory()

    def test_anonymous_limited_per_ip(self):
        statuses = [self.mw(self.rf.get("/", REMOTE_ADDR="1.1.1.1")).status_code for _ in range(3)]
        self.assertEqual(statuses, [200, 200, 429])
        # A different IP has its own budget.
        self.assertEqual(self.mw(self.rf.get("/", REMOTE_ADDR="2.2.2.2")).status_code, 200)

    @mock.patch("auth_app.selectors.auth_selectors.is_access_token_blacklisted", return_value=False)
    def test_authenticated_user_gets_the_higher_limit(self, _):
        header = f"Bearer {_token_for(42)}"
        statuses = [
            self.mw(self.rf.get("/", REMOTE_ADDR="1.1.1.1", HTTP_AUTHORIZATION=header)).status_code
            for _ in range(6)
        ]
        self.assertEqual(statuses, [200] * 5 + [429])
        self.assertIn("rl:user:42", " ".join(k for k in self.redis.data))

    def test_429_has_retry_after(self):
        for _ in range(2):
            self.mw(self.rf.get("/", REMOTE_ADDR="3.3.3.3"))
        response = self.mw(self.rf.get("/", REMOTE_ADDR="3.3.3.3"))
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response["Retry-After"], "60")

    def test_options_requests_are_not_counted(self):
        for _ in range(10):
            self.assertEqual(self.mw(self.rf.options("/", REMOTE_ADDR="4.4.4.4")).status_code, 200)

    def test_redis_outage_does_not_block_requests(self):
        with mock.patch.object(middleware, "_get_redis_client", return_value=BrokenRedis()):
            mw = GlobalRateLimitMiddleware(lambda request: HttpResponse("ok"))
            for _ in range(5):
                self.assertEqual(mw(self.rf.get("/", REMOTE_ADDR="5.5.5.5")).status_code, 200)

    @override_settings(RATE_LIMIT_ENABLED=False)
    def test_can_be_disabled(self):
        for _ in range(10):
            self.assertEqual(self.mw(self.rf.get("/", REMOTE_ADDR="6.6.6.6")).status_code, 200)
