import os
import unittest
from unittest.mock import patch

from gateforge.config import load_routes


class RouteConfigTests(unittest.TestCase):
    def test_default_and_environment_routes(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(str(load_routes()["demo"]), "http://127.0.0.1:8001")
        with patch.dict(os.environ, {"GATEFORGE_UPSTREAMS": '{"catalog":"https://catalog.test/v1"}'}):
            self.assertEqual(str(load_routes()["catalog"]), "https://catalog.test/v1")

    def test_explicit_config_precedes_env_and_is_copied(self):
        provided = {"one": "http://[::1]:8001/api%20path", "two": "https://example.test/"}
        with patch.dict(os.environ, {"GATEFORGE_UPSTREAMS": "invalid"}):
            loaded = load_routes(provided)
            provided.clear()
            self.assertEqual(str(loaded["one"]), "http://[::1]:8001/api%20path")
            self.assertEqual(str(loaded["two"]), "https://example.test/")
            self.assertEqual(load_routes({}), {})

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
