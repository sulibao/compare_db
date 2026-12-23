import json
import tempfile
import unittest
from pathlib import Path

from compare_db.config import (
    AppConfig,
    CollectionConfig,
    ConnectionConfig,
    MappingConfig,
    load_config,
    override_config,
    resolve_password,
)
from compare_db.errors import ConfigError


def write_json(data):
    directory = tempfile.TemporaryDirectory()
    path = Path(directory.name) / "config.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return directory, path


def minimal_config():
    return {
        "source": {
            "type": "mysql",
            "host": "source.example",
            "user": "reader",
            "password_env": "SOURCE_DB_PASSWORD",
        },
        "target": {
            "type": "postgresql",
            "host": "target.example",
            "port": 5432,
            "user": "reader",
            "password_env": "TARGET_DB_PASSWORD",
        },
        "mappings": [
            {
                "id": "orders",
                "source_database": "orders_db",
                "target_database": "orders_db",
                "target_schema": "public",
            }
        ],
    }


class ConfigTests(unittest.TestCase):
    def test_load_config_defaults_and_types(self):
        directory, path = write_json(minimal_config())
        self.addCleanup(directory.cleanup)
        config = load_config(path)

        self.assertIsInstance(config, AppConfig)
        self.assertEqual(config.source.type, "mysql")
        self.assertEqual(config.source.port, 3306)
        self.assertEqual(config.target.port, 5432)
        self.assertEqual(config.mappings[0].id, "orders")
        self.assertEqual(config.mappings[0].include, ("*",))
        self.assertEqual(config.mappings[0].table_name_case, "exact")
        self.assertEqual(config.collection.concurrency, 4)
        self.assertEqual(config.collection.count_mode, "exact")
        self.assertFalse(config.collection.include_views)
        self.assertEqual(config.output_dir, "compare_results")

    def test_empty_exclude_list_is_allowed_but_empty_include_is_not(self):
        raw = minimal_config()
        raw["mappings"][0]["exclude"] = []
        directory, path = write_json(raw)
        self.addCleanup(directory.cleanup)
        self.assertEqual(load_config(path).mappings[0].exclude, ())

        raw = minimal_config()
        raw["mappings"][0]["include"] = []
        directory, path = write_json(raw)
        self.addCleanup(directory.cleanup)
        with self.assertRaisesRegex(ConfigError, "include"):
            load_config(path)

    def test_load_config_reads_collection_settings(self):
        raw = minimal_config()
        raw["collection"] = {
            "concurrency": 2,
            "timeout_seconds": 15,
            "retries": 1,
            "retry_backoff_seconds": 0,
            "count_mode": "estimate",
            "include_views": True,
        }
        raw["mappings"][0].update(
            {"include": ["orders_*"], "exclude": ["*_tmp"], "table_name_case": "insensitive"}
        )
        directory, path = write_json(raw)
        self.addCleanup(directory.cleanup)
        config = load_config(path)

        self.assertEqual(config.collection, CollectionConfig(
            concurrency=2,
            timeout_seconds=15,
            retries=1,
            retry_backoff_seconds=0,
            count_mode="estimate",
            include_views=True,
        ))
        self.assertEqual(config.mappings[0].include, ("orders_*",))
        self.assertEqual(config.mappings[0].exclude, ("*_tmp",))
        self.assertEqual(config.mappings[0].table_name_case, "insensitive")

    def test_password_field_is_rejected(self):
        raw = minimal_config()
        raw["source"]["password"] = "secret"
        directory, path = write_json(raw)
        self.addCleanup(directory.cleanup)
        with self.assertRaisesRegex(ConfigError, "not supported; use password_env"):
            load_config(path)

    def test_unknown_fields_are_rejected(self):
        raw = minimal_config()
        raw["mappings"][0]["include_tables"] = ["orders"]
        directory, path = write_json(raw)
        self.addCleanup(directory.cleanup)
        with self.assertRaisesRegex(ConfigError, "Unknown field"):
            load_config(path)

    def test_duplicate_mapping_ids_are_rejected(self):
        raw = minimal_config()
        duplicate = dict(raw["mappings"][0])
        raw["mappings"].append(duplicate)
        directory, path = write_json(raw)
        self.addCleanup(directory.cleanup)
        with self.assertRaisesRegex(ConfigError, "Duplicate mapping id"):
            load_config(path)

    def test_required_and_typed_fields_are_validated(self):
        raw = minimal_config()
        del raw["mappings"][0]["target_database"]
        directory, path = write_json(raw)
        self.addCleanup(directory.cleanup)
        with self.assertRaisesRegex(ConfigError, "target_database"):
            load_config(path)

        with self.assertRaises(ConfigError):
            CollectionConfig(concurrency=0)
        with self.assertRaises(ConfigError):
            CollectionConfig(timeout_seconds=0)
        with self.assertRaises(ConfigError):
            CollectionConfig(include_views="yes")
        with self.assertRaises(ConfigError):
            CollectionConfig(count_mode="fast")
        with self.assertRaises(ConfigError):
            MappingConfig(
                source_database="a",
                target_database="b",
                include=(),
            )

    def test_invalid_json_and_missing_file(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "broken.json"
        path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(ConfigError):
            load_config(path)
        with self.assertRaises(ConfigError):
            load_config(Path(directory.name) / "missing.json")

    def test_password_resolution_prefers_environment(self):
        connection = ConnectionConfig(
            type="mysql",
            host="h",
            port=3306,
            user="u",
            password_env="DB_TEST_PASSWORD",
        )
        self.assertEqual(
            resolve_password(connection, "source", environ={"DB_TEST_PASSWORD": "pw"}, allow_prompt=False),
            "pw",
        )
        self.assertEqual(
            resolve_password(connection, "source", environ={"DB_TEST_PASSWORD": ""}, allow_prompt=False),
            "",
        )
        with self.assertRaisesRegex(ConfigError, "DB_TEST_PASSWORD"):
            resolve_password(connection, "source", environ={}, allow_prompt=False)

    def test_override_config(self):
        config = AppConfig(
            source=ConnectionConfig("mysql", "h", 3306, "u", "P1"),
            target=ConnectionConfig("mysql", "h", 3306, "u", "P2"),
            mappings=(MappingConfig("a", "b"),),
        )
        updated = override_config(
            config,
            concurrency=2,
            timeout_seconds=12,
            include_views=True,
            output_dir="out",
        )
        self.assertEqual(updated.collection.concurrency, 2)
        self.assertEqual(updated.collection.timeout_seconds, 12)
        self.assertTrue(updated.collection.include_views)
        self.assertEqual(updated.output_dir, "out")
        self.assertEqual(updated.collection.retries, config.collection.retries)
        self.assertEqual(config.collection.concurrency, 4)


if __name__ == "__main__":
    unittest.main()
