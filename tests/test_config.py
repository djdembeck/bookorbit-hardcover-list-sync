"""Configuration tests."""

import json
import tempfile
import unittest
from pathlib import Path

from app.config import ConfigError, build_config, load_overrides

BASE_ENV = {
    "HARDCOVER_TOKEN": "token",
    "BOOKORBIT_BASE_URL": "http://bookorbit-app:3000",
    "BOOKORBIT_API_KEY": "key",
    "HARDCOVER_LISTS": "Reading List,Next Reads",
    "STATE_DB": "/tmp/state.sqlite3",
}


class BuildConfigTests(unittest.TestCase):
    def test_defaults(self) -> None:
        config = build_config(dict(BASE_ENV))
        self.assertEqual(config.hardcover_lists, ("Reading List", "Next Reads"))
        self.assertEqual(config.bookorbit_collections, ("Reading List", "Next Reads"))
        self.assertTrue(config.sync_want_to_read)
        self.assertFalse(config.dry_run)
        self.assertEqual(config.interval_minutes, 30)
        self.assertEqual(config.request_delay_ms, 150)
        self.assertEqual(config.http_timeout_seconds, 30)
        self.assertFalse(config.create_missing_collections)
        self.assertEqual(config.max_retries, 4)

    def test_missing_required_raises(self) -> None:
        for name in ("HARDCOVER_TOKEN", "BOOKORBIT_BASE_URL", "BOOKORBIT_API_KEY", "HARDCOVER_LISTS"):
            env = dict(BASE_ENV)
            del env[name]
            with self.assertRaises(ConfigError):
                build_config(env)

    def test_collections_default_to_lists(self) -> None:
        config = build_config(dict(BASE_ENV))
        self.assertEqual(config.bookorbit_collections, config.hardcover_lists)

    def test_collections_length_mismatch_raises(self) -> None:
        env = dict(BASE_ENV, BOOKORBIT_COLLECTIONS="Only One")
        with self.assertRaises(ConfigError):
            build_config(env)

    def test_duplicate_list_names_raise(self) -> None:
        env = dict(BASE_ENV, HARDCOVER_LISTS="Same,Same")
        with self.assertRaises(ConfigError):
            build_config(env)

    def test_base_url_strips_trailing_slash(self) -> None:
        env = dict(BASE_ENV, BOOKORBIT_BASE_URL="http://bookorbit-app:3000/")
        config = build_config(env)
        self.assertEqual(config.bookorbit_base_url, "http://bookorbit-app:3000")

    def test_invalid_bool_raises(self) -> None:
        env = dict(BASE_ENV, DRY_RUN="maybe")
        with self.assertRaises(ConfigError):
            build_config(env)

    def test_invalid_int_raises(self) -> None:
        env = dict(BASE_ENV, INTERVAL_MINUTES="abc")
        with self.assertRaises(ConfigError):
            build_config(env)

    def test_negative_interval_raises(self) -> None:
        env = dict(BASE_ENV, INTERVAL_MINUTES="0")
        with self.assertRaises(ConfigError):
            build_config(env)

    def test_overrides_file_parsed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "overrides.json"
            path.write_text(json.dumps({"123": 45}), encoding="utf-8")
            env = dict(BASE_ENV, OVERRIDES_FILE=str(path))
            config = build_config(env)
            self.assertEqual(config.overrides_file, path)
            self.assertEqual(load_overrides(path), {"123": 45})

    def test_overrides_file_missing_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(BASE_ENV, OVERRIDES_FILE=str(Path(tmp) / "nope.json"))
            with self.assertRaises(ConfigError):
                build_config(env)

    def test_overrides_file_bad_value_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "overrides.json"
            path.write_text(json.dumps({"123": "not-an-int"}), encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_overrides(path)


if __name__ == "__main__":
    unittest.main()
