import os
import unittest
from unittest.mock import patch

from gateforge.config import load_routes


class ServiceNameContractTests(unittest.TestCase):
    """The dashboard validates names with the same rule; see frontend/src/lib/validate.ts."""

    def test_any_length_and_property_like_names_are_accepted(self):
        for name in ("a", "-", "constructor", "__proto__", "toString", "a" * 64, "a" * 65, "a" * 2000):
            with self.subTest(name=name[:20]):
                self.assertEqual(list(load_routes({name: "http://a.test"})), [name])

    def test_other_characters_are_rejected(self):
        for name in ("", "a b", "a/b", "a.b", "demo\n", "caf\u00e9"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                load_routes({name: "http://a.test"})


class RouteConfigTests(unittest.TestCase):
    def test_default_and_environment_routes(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(str(load_routes()["demo"].instances[0].url), "http://127.0.0.1:8001")
        with patch.dict(os.environ, {"GATEFORGE_UPSTREAMS": '{"catalog":"https://catalog.test/v1"}'}):
            self.assertEqual(str(load_routes()["catalog"].instances[0].url), "https://catalog.test/v1")

    def test_explicit_config_precedes_env_and_is_copied(self):
        provided = {"one": "http://[::1]:8001/api%20path", "two": "https://example.test/"}
        with patch.dict(os.environ, {"GATEFORGE_UPSTREAMS": "invalid"}):
            loaded = load_routes(provided)
            provided.clear()
            self.assertEqual(str(loaded["one"].instances[0].url), "http://[::1]:8001/api%20path")
            self.assertEqual(str(loaded["two"].instances[0].url), "https://example.test/")
            self.assertEqual(load_routes({}), {})

    def test_pool_settings_and_legacy_routes_can_coexist(self):
        loaded = load_routes({
            "single": "http://example.test",
            "pool": {"instances": ["https://a.test", {"url": "http://b.test/base/", "weight": 3}],
                     "strategy": "weighted_round_robin", "health_check": {"path": "/ready", "timeout": 0.5}},
        })
        self.assertIsNone(loaded["single"].health_check)
        pool = loaded["pool"]
        self.assertEqual(pool.strategy, "weighted_round_robin")
        self.assertEqual([item.weight for item in pool.instances], [1, 3])
        self.assertEqual((pool.health_check.path, pool.health_check.timeout, pool.health_check.interval),
                         ("/ready", 0.5, 5))

    def test_invalid_pool_settings_fail_before_routing(self):
        instances = ["http://a.test"]
        for invalid in (
            {"instances": []}, {"instances": "http://a.test"}, {"instances": instances, "strategy": []},
            {"instances": instances, "strategy": "random"}, {"instances": instances, "health-check": {}},
            {"instances": ["http://a.test", {"url": "http://a.test/", "weight": 3}]},
            {"instances": [{"url": "http://a.test", "weight": True}]},
            {"instances": [{"url": "http://a.test", "weight": 0}]},
            {"instances": [{"url": "https://name:hidden@a.test"}]},
            *({"instances": instances, "health_check": check} for check in (
                False, {"path": "https://other.test"}, {"path": "/../ready"}, {"path": "/ready?x"},
                {"interval": float("nan")}, {"timeout": 0}, {"failure_threshold": True},
                {"recovery_threshold": 101},
            )),
        ):
            with self.subTest(settings=invalid), self.assertRaises(ValueError) as error:
                load_routes({"demo": invalid})
            self.assertNotIn("hidden", str(error.exception))

    def test_duplicate_upstream_entries_in_json_are_rejected(self):
        with patch.dict(os.environ, {"GATEFORGE_UPSTREAMS": '{"demo":"http://a.test","demo":"http://b.test"}'}):
            with self.assertRaisesRegex(ValueError, "without duplicate fields"):
                load_routes()

    def test_invalid_json_and_non_object_config_fail(self):
        for value in ("", "{", "[]", "null", '"demo"'):
            with self.subTest(value=value), patch.dict(os.environ, {"GATEFORGE_UPSTREAMS": value}):
                with self.assertRaisesRegex(ValueError, "must be a JSON object"):
                    load_routes()

    def test_invalid_service_names_fail(self):
        for name in ("", "with space", "path/name", ".", 42):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "Invalid service name"):
                load_routes({name: "http://example.test"})

    def test_invalid_upstream_bases_fail_at_configuration_time(self):
        for url in (
            None, "file:///example", "/relative", "http:///missing-host", "http://example.test:abc",
            "http://example.test:65536", "http://example.test:0", "http://example.test:",
            "http://[::1]junk", "http://user:example-password@example.test", "http://@example.test",
            "http://example.test?", "http://example.test#", "http://example.test/a?flag=1",
            "http://example.test/a#fragment", "http://exam ple.test", "http://example.test\n",
            "http://example.test/base/../v1", "http://example.test/%2e/base", "http://example.test/a%2Fb",
            "http://example.test//base", "http://example.test/a%3Bb", "http://example.test/name%",
        ):
            with self.subTest(url=url), self.assertRaisesRegex(ValueError, "Invalid configuration for service"):
                load_routes({"demo": url})

    def test_errors_omit_upstream_credentials(self):
        with self.assertRaises(ValueError) as error:
            load_routes({"demo": "http://user:example-password@example.test"})
        self.assertNotIn("example-password", str(error.exception))
