"""Pure HTTP caching rules and cache key construction."""

import unittest
from email.utils import formatdate

from gateforge.cache_policy import cache_key, request_policy, response_lifetime

NOW = 1_800_000_000.0


def fields(*pairs):
    return [(name.lower().encode(), value.encode()) for name, value in pairs]


def lifetime(*pairs, status=200, ttl=60):
    return response_lifetime(status, fields(*pairs), ttl, NOW)


class RequestPolicyTests(unittest.TestCase):
    def test_only_plain_get_takes_part(self):
        self.assertTrue(request_policy("GET", []).lookup)
        self.assertTrue(request_policy("GET", fields(("Accept", "*/*"), ("Content-Length", "0"))).lookup)
        for method in ("HEAD", "OPTIONS", "POST", "PUT", "PATCH", "DELETE"):
            with self.subTest(method=method):
                self.assertIsNone(request_policy(method, []))

    def test_credentials_ranges_validators_and_bodies_bypass(self):
        for name in ("Authorization", "Cookie", "Proxy-Authorization", "Range", "If-Match",
                     "If-None-Match", "If-Modified-Since", "If-Unmodified-Since", "If-Range",
                     "Transfer-Encoding", "Upgrade"):
            with self.subTest(name=name):
                self.assertIsNone(request_policy("GET", fields((name, "x"))))
        self.assertIsNone(request_policy("GET", fields(("Content-Length", "3"))))

    def test_request_cache_control(self):
        self.assertIsNone(request_policy("GET", fields(("Cache-Control", "no-store"))))
        self.assertIsNone(request_policy("GET", fields(("Cache-Control", "max-age=5, No-Store"))))
        for value in ("no-cache", "only-if-cached", "min-fresh=5", "max-age=oops"):
            with self.subTest(value=value):
                self.assertFalse(request_policy("GET", fields(("Cache-Control", value))).lookup)
        self.assertFalse(request_policy("GET", fields(("Pragma", "no-cache"))).lookup)
        policy = request_policy("GET", fields(("Cache-Control", "max-age=30")))
        self.assertEqual((policy.lookup, policy.max_age), (True, 30))

    def test_well_formed_fields_still_take_part(self):
        for value in ("", ",", "max-age=30,", "max-age = 30", 'max-age="30"', 'ext="a, no-store b"',
                      'ext="quoted \\" no-store", max-age=30', "no-cache, max-stale", "X-Extension"):
            with self.subTest(value=value):
                self.assertIsNotNone(request_policy("GET", fields(("Cache-Control", value))))

    def test_a_malformed_field_keeps_the_request_out_of_the_cache(self):
        # Each could be a garbled "no-store".
        for value in ("no-store;x", "max-age=5;no-store", "max-age=5 no-store", "ext=1 no-store",
                      '"no-store"', 'ext="open, no-cache' + '" no-store', "max-age=", "a=b=c"):
            with self.subTest(value=value):
                self.assertIsNone(request_policy("GET", fields(("Cache-Control", value))))
        # One bad field is enough, whatever the others say.
        self.assertIsNone(request_policy("GET", fields(("Cache-Control", "max-age=5"), ("Cache-Control", "x y"))))


class ResponseLifetimeTests(unittest.TestCase):
    def test_configured_ttl_applies_and_caps_upstream_freshness(self):
        self.assertEqual(lifetime(), (60, 0))
        self.assertEqual(lifetime(("Cache-Control", "public")), (60, 0))
        self.assertEqual(lifetime(("Cache-Control", "max-age=10")), (10, 0))
        self.assertEqual(lifetime(("Cache-Control", "max-age=9999")), (60, 0))
        self.assertEqual(lifetime(("Cache-Control", "max-age=9999, s-maxage=5")), (5, 0))
        self.assertEqual(lifetime(("Cache-Control", "max-age=100"), ("Age", "70")), (30, 70))
        self.assertEqual(lifetime(("Age", "20")), (40, 20))

    def test_expires_is_measured_from_the_upstream_date(self):
        headers = (("Date", formatdate(NOW - 1000, usegmt=True)),
                   ("Expires", formatdate(NOW - 980, usegmt=True)))
        self.assertEqual(lifetime(*headers), (20, 0))
        self.assertEqual(lifetime(("Expires", formatdate(NOW + 15, usegmt=True))), (15, 0))
        # max-age takes precedence over Expires.
        self.assertEqual(lifetime(*headers, ("Cache-Control", "max-age=45")), (45, 0))

    def test_responses_that_must_not_be_stored(self):
        for pairs in (
            [("Set-Cookie", "a=1")],
            [("Cache-Control", "private")], [("Cache-Control", "PRIVATE, max-age=60")],
            [("Cache-Control", 'private="X-User"')], [("Cache-Control", "no-store")],
            [("Cache-Control", "no-cache")], [("Cache-Control", "public"), ("Cache-Control", "no-store")],
            [("Cache-Control", "max-age=0")], [("Cache-Control", "s-maxage=0, max-age=60")],
            [("Cache-Control", "private;max-age=60")], [("Cache-Control", "max-age:60")],
            # Malformed fields that hide a directive from a lenient parser.
            [("Cache-Control", "ext=1 private")], [("Cache-Control", "public=1 no-store")],
            [("Cache-Control", "public"), ("Cache-Control", "x private")],
            [("Cache-Control", "max-age=-1")], [("Cache-Control", "max-age=1.5")],
            [("Cache-Control", "max-age=10"), ("Cache-Control", "max-age=20")],
            [("Cache-Control", "max-age=10"), ("Age", "10")], [("Age", "soon")],
            [("Expires", "0")], [("Expires", formatdate(NOW - 1, usegmt=True))],
            [("Vary", "*")], [("Vary", "Accept, *")],
            [("Content-Encoding", "gzip")], [("Content-Range", "bytes 0-1/2")], [("Pragma", "no-cache")],
        ):
            with self.subTest(pairs=pairs):
                self.assertIsNone(lifetime(*pairs))
        for status in (201, 204, 206, 301, 302, 304, 400, 404, 500, 503):
            with self.subTest(status=status):
                self.assertIsNone(lifetime(status=status))


class CacheKeyTests(unittest.TestCase):
    def key(self, **changes):
        parts = {"client": "a", "service": "demo", "fingerprint": "f", "method": "GET", "path": "x",
                 "query": b"a=1&b=2", "headers": fields(("Accept", "text/plain"), ("X-Tenant", "1"))}
        return cache_key(**{**parts, **changes})

    def test_deterministic_and_independent_of_header_order(self):
        self.assertEqual(self.key(), self.key())
        self.assertEqual(self.key(), self.key(headers=fields(("X-Tenant", "1"), ("Accept", "text/plain"))))

    def test_every_input_separates_entries(self):
        base = self.key()
        for change in (
            {"client": "b"}, {"client": None}, {"service": "other"}, {"fingerprint": "g"},
            {"method": "HEAD"}, {"path": "y"}, {"query": b"b=2&a=1"}, {"query": b""},
            {"headers": fields(("Accept", "text/plain"), ("X-Tenant", "2"))},
            {"headers": fields(("Accept", "text/plain"))},
        ):
            with self.subTest(change=change):
                self.assertNotEqual(self.key(**change), base)

    def test_repeated_header_order_is_significant(self):
        self.assertNotEqual(self.key(headers=fields(("X", "1"), ("X", "2"))),
                            self.key(headers=fields(("X", "2"), ("X", "1"))))

    def test_boundaries_between_values_are_unambiguous(self):
        self.assertNotEqual(self.key(service="ab", fingerprint="c"), self.key(service="a", fingerprint="bc"))
