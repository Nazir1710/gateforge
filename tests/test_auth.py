import contextlib
import io
import json
import os
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from support import FakeClock, make_key

from gateforge import auth, keygen
from gateforge.auth import KEY_PATTERN, Authenticator, generate_key, hash_key
from gateforge.config import load_api_keys


class KeyTests(unittest.TestCase):
    def test_generated_keys_are_unique_and_well_formed(self):
        keys = [generate_key() for _ in range(100)]
        self.assertEqual(len({api_key for _, api_key in keys}), 100)
        for key_id, api_key in keys:
            self.assertEqual(KEY_PATTERN.fullmatch(api_key)[1], key_id)

    def test_record_holds_a_digest_and_hides_it_from_repr(self):
        api_key, record = make_key()
        loaded, = load_api_keys([record])
        self.assertEqual(loaded.digest, hash_key(api_key))
        self.assertNotIn(api_key, json.dumps(record))
        self.assertNotIn("digest", repr(loaded))

    def test_authenticates_only_one_exact_key(self):
        api_key, record = make_key("billing", ("demo",))
        other_key, _ = make_key()
        authenticator = Authenticator(load_api_keys([record]))

        principal = authenticator.authenticate([api_key])
        self.assertEqual((principal.client, principal.key_id), ("billing", record["id"]))
        self.assertTrue(principal.allows("demo"))
        self.assertFalse(principal.allows("other"))

        wrong_secret = api_key[:-1] + ("A" if api_key[-1] != "A" else "B")
        for presented in ([], [""], [wrong_secret], [other_key], [api_key, api_key], [api_key + "x"],
                          [api_key[:-1]], [f" {api_key}"], [f"{api_key}\n"], ["gf_é"]):
            with self.subTest(presented=len(presented)):
                self.assertIsNone(authenticator.authenticate(presented))

    def test_secret_is_compared_in_constant_time_even_for_unknown_ids(self):
        api_key, record = make_key()
        unknown_key, _ = make_key()
        authenticator = Authenticator(load_api_keys([record]))
        for presented in (api_key, unknown_key):
            with patch.object(auth.hmac, "compare_digest", wraps=auth.hmac.compare_digest) as compare:
                authenticator.authenticate([presented])
                compare.assert_called_once()

    def test_expiry_boundary(self):
        expires = datetime(2030, 1, 1, tzinfo=timezone.utc)
        clock = FakeClock(expires.timestamp() - 1)
        api_key, record = make_key(expires_at="2030-01-01T00:00:00Z")
        authenticator = Authenticator(load_api_keys([record]), clock)
        self.assertIsNotNone(authenticator.authenticate([api_key]))
        clock.advance(1)
        self.assertIsNone(authenticator.authenticate([api_key]))

    def test_revoked_key_is_rejected_and_sibling_still_works(self):
        old_key, old = make_key("billing", revoked=True)
        new_key, new = make_key("billing")
        authenticator = Authenticator(load_api_keys([old, new]))
        self.assertIsNone(authenticator.authenticate([old_key]))
        self.assertIsNotNone(authenticator.authenticate([new_key]))

    def test_no_services_means_no_access(self):
        api_key, record = make_key(services=())
        principal = Authenticator(load_api_keys([record])).authenticate([api_key])
        self.assertFalse(principal.allows("demo"))


class KeyConfigTests(unittest.TestCase):
    def test_inline_environment_and_file_sources(self):
        _, record = make_key()
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(load_api_keys(), [])
        with patch.dict(os.environ, {"GATEFORGE_API_KEYS": json.dumps([record])}, clear=True):
            self.assertEqual(load_api_keys()[0].key_id, record["id"])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "keys.json")
            path.write_text(json.dumps([record]), encoding="utf-8")
            with patch.dict(os.environ, {"GATEFORGE_API_KEYS_FILE": str(path)}, clear=True):
                self.assertEqual(load_api_keys()[0].key_id, record["id"])
                with patch.dict(os.environ, {"GATEFORGE_API_KEYS": "[]"}):
                    with self.assertRaisesRegex(ValueError, "only one"):
                        load_api_keys()
            with patch.dict(os.environ, {"GATEFORGE_API_KEYS_FILE": directory + "/absent"}, clear=True):
                with self.assertRaisesRegex(ValueError, "cannot be read"):
                    load_api_keys()

    def test_invalid_records_fail_without_echoing_values(self):
        plaintext, record = make_key()
        invalid = (
            "text", {}, {**record, "hash": plaintext}, {**record, "key": plaintext},
            {**record, "revokd": True}, {**record, "revoked": "false"}, {**record, "id": "short"},
            {**record, "client": "with space"}, {**record, "client": "a}:b"},
            {**record, "client": ""}, {**record, "services": "demo"},
            {**record, "services": ["a/b"]}, {**record, "expires_at": "2030-01-01T00:00:00"},
            {**record, "expires_at": "soon"}, {**record, "expires_at": 1}, {**record, "expires_at": None},
        )
        for item in invalid:
            with self.subTest(item=type(item).__name__), self.assertRaises(ValueError) as error:
                load_api_keys([item])
            self.assertNotIn(plaintext, str(error.exception))

    def test_duplicate_ids_and_fields_are_rejected(self):
        api_key, record = make_key()
        with self.assertRaisesRegex(ValueError, "repeats an id"):
            load_api_keys([record, record])
        # Plain JSON parsing would keep the last value and undo the revocation.
        text = json.dumps([{**record, "revoked": True}])[:-2] + ',"revoked":false}]'
        for value in (text, f"[{api_key}]", "{}"):
            with self.subTest(), patch.dict(os.environ, {"GATEFORGE_API_KEYS": value}, clear=True):
                with self.assertRaises(ValueError) as error:
                    load_api_keys()
                self.assertNotIn(api_key, str(error.exception))


class KeygenTests(unittest.TestCase):
    def run_keygen(self, *argv):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            keygen.main(argv)
        return json.loads(output.getvalue())

    def test_output_authenticates_and_stores_only_the_hash(self):
        result = self.run_keygen("--client", "billing", "--service", "demo", "--service", "catalog",
                                 "--expires-days", "30")
        record = result["record"]
        self.assertNotIn(result["api_key"], json.dumps(record))
        principal = Authenticator(load_api_keys([record])).authenticate([result["api_key"]])
        self.assertEqual(principal.services, {"demo", "catalog"})
        self.assertIn("expires_at", record)

    def test_invalid_arguments_produce_no_key(self):
        for argv in (["--client", "bad name", "--service", "demo"],
                     ["--client", "a", "--service", "a/b"],
                     ["--client", "a", "--service", "demo", "--expires-days", "0"],
                     ["--client", "a", "--service", "demo", "--expires-days", "999999999"]):
            output, errors = io.StringIO(), io.StringIO()
            with self.subTest(argv=argv), contextlib.redirect_stdout(output), \
                    contextlib.redirect_stderr(errors), self.assertRaises(SystemExit):
                keygen.main(argv)
            self.assertEqual(output.getvalue(), "")
