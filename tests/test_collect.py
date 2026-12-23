import unittest

from compare_db.collect import collect_snapshot
from compare_db.config import CollectionConfig, ResolvedMapping
from compare_db.errors import AdapterError
from compare_db.models import CountStatus
from tests.fakes import FakeAdapter, estimate, exact, table


def mapping(mapping_id="m1", source_database="shop", source_schema=None, **kwargs):
    return ResolvedMapping(
        id=mapping_id,
        source_database=source_database,
        source_schema=source_schema,
        target_database=kwargs.get("target_database", "shop"),
        target_schema=kwargs.get("target_schema", None),
        include=kwargs.get("include", ("*",)),
        exclude=kwargs.get("exclude", ()),
        table_name_case=kwargs.get("table_name_case", "exact"),
    )


class CollectTests(unittest.TestCase):
    def test_exact_collection_applies_filters_and_excludes_views_by_default(self):
        adapter = FakeAdapter(
            inventory={
                ("shop", None): [
                    table("orders"),
                    table("orders_tmp"),
                    table("customers"),
                    table("v_orders", "view"),
                ]
            },
            count_handler=lambda ref, mode, timeout, n: exact(5),
        )
        config = CollectionConfig(concurrency=2, timeout_seconds=10)
        snapshot = collect_snapshot(
            adapter,
            [mapping(include=("orders*", "v_*"), exclude=("*_tmp",))],
            config,
            run_id="run-1",
            side="source",
        )

        self.assertTrue(snapshot.complete)
        self.assertEqual(
            [(r.table, r.object_type, r.status, r.value) for r in snapshot.records],
            [("orders", "table", CountStatus.EXACT, 5)],
        )
        self.assertEqual([call[0].table for call in adapter.count_calls], ["orders"])
        self.assertEqual(snapshot.database_type, "mysql")
        self.assertEqual(snapshot.run_id, "run-1")

    def test_include_views_opt_in(self):
        adapter = FakeAdapter(
            inventory={
                ("shop", None): [
                    table("orders"),
                    table("v_orders", "view"),
                    table("customers"),
                ]
            },
            count_handler=lambda ref, mode, timeout, n: exact(1),
        )
        config = CollectionConfig(include_views=True)
        snapshot = collect_snapshot(
            adapter,
            [mapping(include=("orders", "v_*"))],
            config,
            run_id="run-1",
            side="source",
        )

        self.assertTrue(snapshot.complete)
        self.assertEqual(
            [(r.table, r.object_type) for r in snapshot.records],
            [("orders", "table"), ("v_orders", "view")],
        )

    def test_estimated_counts_are_labelled(self):
        adapter = FakeAdapter(
            inventory={("shop", None): [table("orders")]},
            count_handler=lambda ref, mode, timeout, n: estimate(1000),
        )
        snapshot = collect_snapshot(
            adapter,
            [mapping()],
            CollectionConfig(count_mode="estimate"),
            run_id="run-1",
            side="source",
        )
        self.assertEqual(snapshot.records[0].status, CountStatus.ESTIMATE)
        self.assertEqual(snapshot.records[0].value, 1000)
        self.assertEqual(adapter.count_calls[0][1], "estimate")

    def test_one_failed_table_does_not_abort_others_but_snapshot_is_incomplete(self):
        def count_handler(ref, mode, timeout, n):
            if ref.table == "broken":
                raise AdapterError("permission denied", retryable=False)
            return exact(2)

        adapter = FakeAdapter(
            inventory={
                ("shop", None): [table("a"), table("broken"), table("c")]
            },
            count_handler=count_handler,
        )
        snapshot = collect_snapshot(
            adapter,
            [mapping()],
            CollectionConfig(concurrency=3),
            run_id="run-1",
            side="source",
        )

        self.assertFalse(snapshot.complete)
        self.assertFalse(snapshot.calculated_complete())
        by_name = {record.table: record for record in snapshot.records}
        self.assertEqual(by_name["a"].value, 2)
        self.assertEqual(by_name["c"].value, 2)
        self.assertEqual(by_name["broken"].status, CountStatus.FAILED)
        self.assertIsNone(by_name["broken"].value)
        self.assertIn("permission denied", by_name["broken"].error)

    def test_retryable_failure_is_retried_then_succeeds(self):
        def count_handler(ref, mode, timeout, n):
            if n == 1:
                raise AdapterError("connection dropped", retryable=True)
            return exact(4)

        adapter = FakeAdapter(
            inventory={("shop", None): [table("flaky")]},
            count_handler=count_handler,
        )
        snapshot = collect_snapshot(
            adapter,
            [mapping()],
            CollectionConfig(retries=2, retry_backoff_seconds=0),
            run_id="run-1",
            side="source",
        )

        self.assertTrue(snapshot.complete)
        self.assertEqual(snapshot.records[0].value, 4)
        self.assertEqual(len(adapter.count_calls), 2)

    def test_non_retryable_failure_is_not_retried(self):
        def count_handler(ref, mode, timeout, n):
            raise AdapterError("syntax error", retryable=False)

        adapter = FakeAdapter(
            inventory={("shop", None): [table("bad")]},
            count_handler=count_handler,
        )
        snapshot = collect_snapshot(
            adapter,
            [mapping()],
            CollectionConfig(retries=3, retry_backoff_seconds=0),
            run_id="run-1",
            side="source",
        )
        self.assertFalse(snapshot.complete)
        self.assertEqual(len(adapter.count_calls), 1)

    def test_inventory_failure_isolated_by_database(self):
        def list_handler(database, schema, timeout):
            if database == "denied":
                raise AdapterError("access denied")
            return [table("orders")]

        adapter = FakeAdapter(
            list_handler=list_handler,
            count_handler=lambda ref, mode, timeout, n: exact(1),
        )
        mappings = [
            mapping("m1", source_database="denied"),
            mapping("m2", source_database="allowed"),
        ]
        snapshot = collect_snapshot(
            adapter,
            mappings,
            CollectionConfig(),
            run_id="run-1",
            side="source",
        )

        self.assertFalse(snapshot.complete)
        self.assertEqual(len(snapshot.inventory_errors), 1)
        self.assertEqual(snapshot.inventory_errors[0].database, "denied")
        self.assertEqual([(r.database, r.table) for r in snapshot.records], [
            ("allowed", "orders")
        ])

    def test_table_covered_by_multiple_mappings_is_counted_once(self):
        adapter = FakeAdapter(
            inventory={("shop", None): [table("orders"), table("customers")]},
            count_handler=lambda ref, mode, timeout, n: exact(1),
        )
        mappings = [
            mapping("m1", include=("orders",)),
            mapping("m2", include=("orders", "customers")),
        ]
        snapshot = collect_snapshot(
            adapter,
            mappings,
            CollectionConfig(),
            run_id="run-1",
            side="source",
        )
        self.assertEqual(len(snapshot.records), 2)
        self.assertEqual(len(adapter.count_calls), 2)

    def test_case_insensitive_filtering(self):
        adapter = FakeAdapter(
            inventory={("shop", None): [table("Orders"), table("customers")]},
            count_handler=lambda ref, mode, timeout, n: exact(1),
        )
        snapshot = collect_snapshot(
            adapter,
            [mapping(include=("orders",), table_name_case="insensitive")],
            CollectionConfig(),
            run_id="run-1",
            side="source",
        )
        self.assertEqual([record.table for record in snapshot.records], ["Orders"])


if __name__ == "__main__":
    unittest.main()
