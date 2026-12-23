import csv
import json
import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from compare_db.adapters.mysql import MySQLAdapter
from compare_db.cli import main
from compare_db.config import (
    AppConfig,
    CollectionConfig,
    ConnectionConfig,
    MappingConfig,
)
from compare_db.errors import AdapterError, ConfigError
from compare_db.runner import (
    EXIT_DIFFERENCES,
    EXIT_ERROR,
    EXIT_MATCH,
    run_comparison,
)
from compare_db.snapshot import load_snapshot
from tests.fakes import FakeAdapter, exact, table


def connection(db_type="mysql"):
    port = 3306 if db_type == "mysql" else 5432
    return ConnectionConfig(db_type, "db.example", port, "reader", "DB_PASSWORD")


def app_config(output_dir, **mapping_kwargs):
    return AppConfig(
        source=connection(),
        target=connection(),
        mappings=(
            MappingConfig(
                id="orders",
                source_database="src",
                target_database="dst",
                **mapping_kwargs
            ),
        ),
        collection=CollectionConfig(
            concurrency=2, retry_backoff_seconds=0, timeout_seconds=10
        ),
        output_dir=str(output_dir),
    )


def make_adapters(source_counts, target_counts, fail_source_tables=()):
    def handler(counts):
        def count_handler(ref, mode, timeout, n):
            if (ref.database, ref.table) in fail_source_tables:
                raise AdapterError("permission denied", retryable=False)
            return exact(counts[(ref.database, ref.table)])

        return count_handler

    source = FakeAdapter(
        inventory={("src", None): [table(name) for _, name in source_counts]},
        count_handler=handler(source_counts),
    )
    target = FakeAdapter(
        inventory={("dst", None): [table(name) for _, name in target_counts]},
        count_handler=handler(target_counts),
    )
    return source, target


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.output_dir = Path(self.directory.name) / "results"

    def test_differences_return_exit_code_1_and_full_artifacts(self):
        source, target = make_adapters(
            {("src", "orders"): 2, ("src", "customers"): 5},
            {("dst", "orders"): 2, ("dst", "customers"): 4},
        )
        result = run_comparison(
            app_config(self.output_dir), source, target, run_id="run-diff"
        )

        self.assertEqual(result.exit_code, EXIT_DIFFERENCES)
        self.assertEqual(result.run_dir, self.output_dir / "run-diff")
        self.assertTrue(result.files.csv_path.exists())
        self.assertTrue(result.files.summary_path.exists())
        source_snapshot = load_snapshot(
            result.run_dir / "source_snapshot.json", expected_side="source"
        )
        target_snapshot = load_snapshot(
            result.run_dir / "target_snapshot.json", expected_side="target"
        )
        self.assertTrue(source_snapshot.complete)
        self.assertTrue(target_snapshot.complete)

        summary = json.loads(result.files.summary_path.read_text(encoding="utf-8"))
        self.assertEqual(summary["total_tables"], 2)
        self.assertEqual(summary["differences"], 1)
        self.assertEqual(summary["counts"]["COUNT_MISMATCH"], 1)
        with result.files.csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        by_source = {row["source_table"]: row for row in rows}
        self.assertEqual(by_source["orders"]["result"], "MATCH")
        self.assertEqual(by_source["customers"]["result"], "COUNT_MISMATCH")
        self.assertEqual(by_source["customers"]["source_rows"], "5")
        self.assertEqual(by_source["customers"]["target_rows"], "4")

    def test_consistent_run_returns_0_and_still_writes_report(self):
        source, target = make_adapters(
            {("src", "orders"): 3}, {("dst", "orders"): 3}
        )
        result = run_comparison(
            app_config(self.output_dir), source, target, run_id="run-match"
        )
        self.assertEqual(result.exit_code, EXIT_MATCH)
        self.assertTrue(result.files.csv_path.exists())
        self.assertEqual(result.report.difference_count(), 0)

    def test_failed_table_returns_2_and_never_writes_a_comparison_report(self):
        source, target = make_adapters(
            {("src", "orders"): 2, ("src", "customers"): 5},
            {("dst", "orders"): 2, ("dst", "customers"): 5},
            fail_source_tables={("src", "customers")},
        )
        result = run_comparison(
            app_config(self.output_dir), source, target, run_id="run-failed"
        )

        self.assertEqual(result.exit_code, EXIT_ERROR)
        self.assertIsNone(result.report)
        self.assertIsNone(result.files)
        self.assertFalse(
            (result.run_dir / "comparison_summary.csv").exists()
        )
        # The target side is still collected, and both snapshots are kept for diagnosis.
        self.assertEqual(len(target.count_calls), 2)
        source_snapshot = load_snapshot(
            result.run_dir / "source_snapshot.json", expected_side="source"
        )
        target_snapshot = load_snapshot(
            result.run_dir / "target_snapshot.json", expected_side="target"
        )
        self.assertFalse(source_snapshot.complete)
        self.assertTrue(target_snapshot.complete)
        failed = [r for r in source_snapshot.records if r.value is None]
        self.assertEqual([r.table for r in failed], ["customers"])
        self.assertIn("permission denied", failed[0].error)

    def test_inventory_failure_returns_2(self):
        def list_handler(database, schema, timeout):
            raise AdapterError("access denied", retryable=False)

        source = FakeAdapter(list_handler=list_handler)
        target = FakeAdapter(count_handler=lambda *args: exact(1))
        result = run_comparison(
            app_config(self.output_dir), source, target, run_id="run-inventory"
        )
        self.assertEqual(result.exit_code, EXIT_ERROR)
        self.assertFalse(result.source_snapshot.complete)
        self.assertEqual(len(result.source_snapshot.inventory_errors), 1)
        self.assertFalse(result.files is not None)

    def test_invalid_mapping_is_rejected_before_run_directory_is_created(self):
        config = app_config(self.output_dir, source_schema="other")
        source = MySQLAdapter(connection(), "pw")
        target = MySQLAdapter(connection(), "pw")
        with self.assertRaises(ConfigError):
            run_comparison(config, source, target, run_id="run-bad")
        self.assertFalse((self.output_dir / "run-bad").exists())

    def test_auto_generated_run_ids_avoid_overwriting_previous_artifacts(self):
        config = app_config(self.output_dir)
        first_source, first_target = make_adapters(
            {("src", "orders"): 1}, {("dst", "orders"): 1}
        )
        second_source, second_target = make_adapters(
            {("src", "orders"): 1}, {("dst", "orders"): 1}
        )
        first = run_comparison(config, first_source, first_target)
        second = run_comparison(config, second_source, second_target)
        self.assertNotEqual(first.run_id, second.run_id)
        self.assertTrue((first.run_dir / "comparison_summary.csv").exists())
        self.assertTrue((second.run_dir / "comparison_summary.csv").exists())


class CliTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.output_dir = self.root / "out"

    def tearDown(self):
        # main() configures the root logger; do not leak that into other tests.
        root = logging.getLogger()
        root.handlers[:] = [logging.NullHandler()]

    def base_argv(self):
        return [
            "--source-type", "mysql",
            "--source-host", "source.example",
            "--source-user", "reader",
            "--source-password-env", "SOURCE_DB_PASSWORD",
            "--source-database", "src",
            "--target-type", "mysql",
            "--target-host", "target.example",
            "--target-user", "reader",
            "--target-password-env", "TARGET_DB_PASSWORD",
            "--target-database", "dst",
            "--output-dir", str(self.output_dir),
            "--retry-backoff-seconds", "0",
            "--log-level", "ERROR",
        ]

    def test_cli_single_mapping_exit_codes_and_password_env(self):
        source, target = make_adapters(
            {("src", "orders"): 2, ("src", "customers"): 5},
            {("dst", "orders"): 2, ("dst", "customers"): 4},
        )
        env = {
            "SOURCE_DB_PASSWORD": "source-secret",
            "TARGET_DB_PASSWORD": "target-secret",
        }
        with mock.patch.dict(os.environ, env, clear=False):
            with mock.patch(
                "compare_db.cli.create_adapter",
                side_effect=[source, target],
            ) as factory:
                code = main(self.base_argv())
        self.assertEqual(code, EXIT_DIFFERENCES)
        self.assertEqual(factory.call_count, 2)
        # Adapters receive resolved passwords; config/Snapshots never store them.
        self.assertEqual(factory.call_args_list[0][0][1], "source-secret")
        self.assertEqual(factory.call_args_list[1][0][1], "target-secret")
        csv_files = list(self.output_dir.glob("*/comparison_summary.csv"))
        self.assertEqual(len(csv_files), 1)
        snapshot_text = next(self.output_dir.glob("*/source_snapshot.json")).read_text(
            encoding="utf-8"
        )
        self.assertNotIn("source-secret", snapshot_text)

    def test_cli_missing_password_env_returns_2_without_connecting(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch("compare_db.config.os.isatty", return_value=False):
                with mock.patch("compare_db.cli.create_adapter") as factory:
                    with self.assertLogs("compare_db.cli", level="ERROR"):
                        code = main(self.base_argv())
        self.assertEqual(code, EXIT_ERROR)
        factory.assert_not_called()
        self.assertFalse(self.output_dir.exists())

    def test_cli_config_file_mode_and_overrides(self):
        source = FakeAdapter(
            inventory={("src", None): [table("Orders")]},
            count_handler=lambda *args: exact(4),
        )
        target = FakeAdapter(
            inventory={("dst", None): [table("orders")]},
            count_handler=lambda *args: exact(4),
        )
        config_path = self.root / "config.json"
        config_path.write_text(
            json.dumps(
                {
                    "source": {
                        "type": "mysql",
                        "host": "source.example",
                        "user": "reader",
                        "password_env": "SOURCE_DB_PASSWORD",
                    },
                    "target": {
                        "type": "mysql",
                        "host": "target.example",
                        "user": "reader",
                        "password_env": "TARGET_DB_PASSWORD",
                    },
                    "mappings": [
                        {
                            "id": "orders",
                            "source_database": "src",
                            "target_database": "dst",
                            "table_name_case": "insensitive",
                        }
                    ],
                    "collection": {"concurrency": 1},
                }
            ),
            encoding="utf-8",
        )
        env = {
            "SOURCE_DB_PASSWORD": "a",
            "TARGET_DB_PASSWORD": "b",
        }
        argv = [
            "--config", str(config_path),
            "--output-dir", str(self.output_dir),
            "--concurrency", "3",
            "--timeout-seconds", "17",
            "--retry-backoff-seconds", "0",
            "--log-level", "ERROR",
        ]
        with mock.patch.dict(os.environ, env, clear=False):
            with mock.patch(
                "compare_db.cli.create_adapter", side_effect=[source, target]
            ):
                code = main(argv)
        self.assertEqual(code, EXIT_MATCH)
        summary_paths = list(self.output_dir.glob("*/comparison_summary.json"))
        self.assertEqual(len(summary_paths), 1)
        summary = json.loads(summary_paths[0].read_text(encoding="utf-8"))
        self.assertTrue(summary["consistent"])
        # CLI collection overrides were applied before adapters were called.
        self.assertEqual(target.count_calls[0][2], 17.0)

    def test_config_cannot_be_combined_with_connection_flags(self):
        config_path = self.root / "config.json"
        config_path.write_text("{}", encoding="utf-8")
        argv = ["--config", str(config_path), "--source-host", "other.example"]
        with mock.patch("compare_db.cli.create_adapter") as factory:
            with self.assertLogs("compare_db.cli", level="ERROR"):
                code = main(argv + ["--log-level", "ERROR"])
        self.assertEqual(code, EXIT_ERROR)
        factory.assert_not_called()

    def test_config_file_errors_return_2(self):
        with mock.patch("compare_db.cli.create_adapter") as factory:
            with self.assertLogs("compare_db.cli", level="ERROR"):
                code = main(
                    [
                        "--config", str(self.root / "missing.json"),
                        "--log-level", "ERROR",
                    ]
                )
        self.assertEqual(code, EXIT_ERROR)
        factory.assert_not_called()


if __name__ == "__main__":
    unittest.main()
