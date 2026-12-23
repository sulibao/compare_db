import unittest

from compare_db.adapters.mysql import MySQLAdapter
from compare_db.adapters.postgresql import PostgreSQLAdapter
from compare_db.compare import compare_snapshots, resolve_mappings
from compare_db.config import (
    ConnectionConfig,
    MappingConfig,
    ResolvedMapping,
)
from compare_db.errors import ComparisonError, ConfigError
from compare_db.models import (
    CollectionError,
    ComparisonStatus,
    CountRecord,
    CountStatus,
    Snapshot,
)


def record(database, table, value, schema=None, object_type="table", status=None):
    if status is None:
        status = CountStatus.EXACT
    return CountRecord(
        database=database,
        schema=schema,
        table=table,
        object_type=object_type,
        status=status,
        value=value,
        method="COUNT(*)" if status != CountStatus.FAILED else "",
        error="boom" if status == CountStatus.FAILED else None,
    )


def snapshot(side, records, run_id="run-1", complete=True, errors=None):
    return Snapshot(
        run_id=run_id,
        side=side,
        database_type="mysql",
        started_at="2026-01-01T00:00:00Z",
        finished_at="2026-01-01T00:00:01Z",
        records=list(records),
        inventory_errors=list(errors or []),
        complete=complete,
    )


def mapping(
    mapping_id="m1",
    source_database="src",
    target_database="dst",
    source_schema=None,
    target_schema=None,
    include=("*",),
    exclude=(),
    table_name_case="exact",
):
    return ResolvedMapping(
        id=mapping_id,
        source_database=source_database,
        source_schema=source_schema,
        target_database=target_database,
        target_schema=target_schema,
        include=include,
        exclude=exclude,
        table_name_case=table_name_case,
    )


class CompareTests(unittest.TestCase):
    def test_all_result_categories_and_all_tables_are_reported(self):
        source = snapshot(
            "source",
            [
                record("src", "a", 1),
                record("src", "b", 2),
                record("src", "c", 3),
            ],
        )
        target = snapshot(
            "target",
            [
                record("dst", "a", 1),
                record("dst", "b", 5),
                record("dst", "d", 4),
            ],
        )
        report = compare_snapshots(source, target, [mapping()])

        self.assertEqual(
            [(row.source.table if row.source else row.target.table, row.status) for row in report.rows],
            [
                ("a", ComparisonStatus.MATCH),
                ("b", ComparisonStatus.COUNT_MISMATCH),
                ("c", ComparisonStatus.MISSING_IN_TARGET),
                ("d", ComparisonStatus.EXTRA_IN_TARGET),
            ],
        )
        self.assertTrue(report.rows[2].target is None)
        self.assertTrue(report.rows[3].source is None)
        self.assertTrue(report.has_differences())
        self.assertEqual(report.difference_count(), 3)
        self.assertEqual(report.run_id, "run-1")

    def test_zero_rows_is_not_confused_with_missing_table(self):
        source = snapshot("source", [record("src", "empty", 0)])
        target = snapshot("target", [])
        report = compare_snapshots(source, target, [mapping()])
        self.assertEqual(report.rows[0].status, ComparisonStatus.MISSING_IN_TARGET)
        source = snapshot("source", [record("src", "empty", 0)])
        target = snapshot("target", [record("dst", "empty", 0)])
        report = compare_snapshots(source, target, [mapping()])
        self.assertEqual(report.rows[0].status, ComparisonStatus.MATCH)

    def test_object_type_mismatch(self):
        source = snapshot("source", [record("src", "orders", 5)])
        target = snapshot(
            "target", [record("dst", "orders", 5, object_type="view")]
        )
        report = compare_snapshots(source, target, [mapping()])
        self.assertEqual(
            report.rows[0].status, ComparisonStatus.OBJECT_TYPE_MISMATCH
        )

    def test_mapping_filters_are_applied_to_both_sides(self):
        source = snapshot(
            "source",
            [
                record("src", "orders", 1),
                record("src", "orders_tmp", 2),
                record("src", "customers", 3),
            ],
        )
        target = snapshot(
            "target",
            [
                record("dst", "orders", 1),
                record("dst", "orders_tmp", 99),
                record("dst", "extra_ignored", 4),
            ],
        )
        report = compare_snapshots(
            source,
            target,
            [mapping(include=("orders*",), exclude=("*_tmp",))],
        )
        self.assertEqual(len(report.rows), 1)
        self.assertEqual(report.rows[0].status, ComparisonStatus.MATCH)

    def test_case_insensitive_matching_uses_case_insensitive_patterns(self):
        source = snapshot("source", [record("src", "Orders", 3)])
        target = snapshot("target", [record("dst", "orders", 3)])
        report = compare_snapshots(
            source,
            target,
            [mapping(include=("orders",), table_name_case="insensitive")],
        )
        self.assertEqual(len(report.rows), 1)
        self.assertEqual(report.rows[0].status, ComparisonStatus.MATCH)

    def test_case_insensitive_collision_is_rejected(self):
        source = snapshot(
            "source",
            [record("src", "Orders", 3), record("src", "orders", 3)],
        )
        target = snapshot("target", [record("dst", "orders", 3)])
        with self.assertRaisesRegex(ComparisonError, "ambiguous"):
            compare_snapshots(
                source,
                target,
                [mapping(table_name_case="insensitive")],
            )

    def test_incomplete_snapshot_is_never_compared(self):
        failed = record("src", "bad", None, status=CountStatus.FAILED)
        source = snapshot("source", [failed], complete=False)
        target = snapshot("target", [])
        with self.assertRaisesRegex(ComparisonError, "incomplete"):
            compare_snapshots(source, target, [mapping()])

        inconsistent = snapshot("source", [failed], complete=True)
        with self.assertRaisesRegex(ComparisonError, "incomplete"):
            compare_snapshots(inconsistent, target, [mapping()])

        source = snapshot(
            "source", [], complete=False,
            errors=[CollectionError("src", None, "access denied")],
        )
        with self.assertRaisesRegex(ComparisonError, "incomplete"):
            compare_snapshots(source, target, [mapping()])

    def test_mismatched_run_ids_or_sides_are_rejected(self):
        source = snapshot("source", [record("src", "a", 1)], run_id="run-1")
        target = snapshot("target", [record("dst", "a", 1)], run_id="run-2")
        with self.assertRaisesRegex(ComparisonError, "different runs"):
            compare_snapshots(source, target, [mapping()])

        target_same = snapshot("target", [record("dst", "a", 1)], run_id="run-1")
        with self.assertRaisesRegex(ComparisonError, "side='source'"):
            compare_snapshots(target_same, source, [mapping()])

    def test_multiple_mappings_keep_database_identity_separate(self):
        source = snapshot(
            "source",
            [record("src1", "orders", 1), record("src2", "orders", 2)],
        )
        target = snapshot(
            "target",
            [record("dst1", "orders", 1), record("dst2", "orders", 3)],
        )
        mappings = [
            mapping("first", "src1", "dst1"),
            mapping("second", "src2", "dst2"),
        ]
        report = compare_snapshots(source, target, mappings)
        self.assertEqual(
            [(row.mapping_id, row.status) for row in report.rows],
            [("first", ComparisonStatus.MATCH), ("second", ComparisonStatus.COUNT_MISMATCH)],
        )

    def test_resolve_mappings_applies_default_schemas_and_checks_mysql_override(self):
        source = MySQLAdapter(
            ConnectionConfig("mysql", "h", 3306, "u", "PW"), "pw"
        )
        target = PostgreSQLAdapter(
            ConnectionConfig("postgresql", "h", 5432, "u", "PW"), "pw"
        )
        resolved = resolve_mappings(
            (
                MappingConfig(
                    id="m1",
                    source_database="src",
                    target_database="dst",
                    target_schema=None,
                ),
            ),
            source,
            target,
        )
        self.assertIsNone(resolved[0].source_schema)
        self.assertEqual(resolved[0].target_schema, "public")

        with self.assertRaises(ConfigError):
            resolve_mappings(
                (
                    MappingConfig(
                        id="m1",
                        source_database="src",
                        target_database="dst",
                        source_schema="other",
                    ),
                ),
                source,
                target,
            )


if __name__ == "__main__":
    unittest.main()
