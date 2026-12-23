import json
import tempfile
import unittest
from pathlib import Path

from compare_db.errors import SnapshotError
from compare_db.models import (
    CollectionError,
    CountRecord,
    CountStatus,
    Snapshot,
)
from compare_db.snapshot import load_snapshot, save_snapshot


def sample_snapshot(complete=True):
    records = [
        CountRecord(
            database="shop",
            schema=None,
            table="订单\t明细\nline",
            object_type="table",
            status=CountStatus.EXACT,
            value=3,
            method="COUNT(*)",
            elapsed_ms=12.5,
        ),
        CountRecord(
            database="shop",
            schema=None,
            table="estimated",
            object_type="table",
            status=CountStatus.ESTIMATE,
            value=100,
            method="statistics",
            elapsed_ms=1.0,
        ),
    ]
    errors = []
    if not complete:
        records.append(
            CountRecord(
                database="shop",
                schema=None,
                table="broken",
                object_type="table",
                status=CountStatus.FAILED,
                value=None,
                error="permission denied",
            )
        )
        errors.append(CollectionError("shop", None, "listing failed"))
    return Snapshot(
        run_id="run-1",
        side="source",
        database_type="mysql",
        started_at="2026-01-01T00:00:00Z",
        finished_at="2026-01-01T00:00:01Z",
        records=records,
        inventory_errors=errors,
        complete=complete,
    )


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "snapshot.json"

    def test_round_trip_preserves_special_table_names_and_states(self):
        original = sample_snapshot(complete=True)
        save_snapshot(self.path, original)
        loaded = load_snapshot(self.path, expected_side="source")
        self.assertEqual(loaded, original)

        # The file is readable UTF-8 JSON, not a locale-dependent TSV file.
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(raw["records"][0]["table"], "订单\t明细\nline")
        self.assertEqual(sorted(p.name for p in Path(self.directory.name).iterdir()), ["snapshot.json"])

    def test_round_trip_incomplete_snapshot(self):
        original = sample_snapshot(complete=False)
        save_snapshot(self.path, original)
        loaded = load_snapshot(self.path, expected_side="source")
        self.assertFalse(loaded.complete)
        self.assertEqual(loaded.records[-1].status, CountStatus.FAILED)
        self.assertEqual(loaded.inventory_errors[0].error, "listing failed")

    def test_wrong_side_and_missing_file_are_rejected(self):
        save_snapshot(self.path, sample_snapshot())
        with self.assertRaisesRegex(SnapshotError, "Expected a target snapshot"):
            load_snapshot(self.path, expected_side="target")
        with self.assertRaises(SnapshotError):
            load_snapshot(Path(self.directory.name) / "missing.json")

    def _mutated(self, mutate):
        save_snapshot(self.path, sample_snapshot())
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        mutate(raw)
        self.path.write_text(json.dumps(raw), encoding="utf-8")
        return load_snapshot(self.path)

    def test_inconsistent_complete_flag_is_rejected(self):
        def mutate(raw):
            raw["records"][0]["status"] = "FAILED"
            raw["records"][0]["value"] = None
            raw["records"][0]["error"] = "boom"

        with self.assertRaisesRegex(SnapshotError, "complete flag is inconsistent"):
            self._mutated(mutate)

    def test_duplicate_records_are_rejected(self):
        def mutate(raw):
            duplicate = dict(raw["records"][0])
            raw["records"].append(duplicate)

        with self.assertRaisesRegex(SnapshotError, "Duplicate table record"):
            self._mutated(mutate)

    def test_invalid_values_and_types_are_rejected(self):
        def mutate(raw):
            raw["records"][0]["value"] = -1

        with self.assertRaisesRegex(SnapshotError, "non-negative integer"):
            self._mutated(mutate)

        def mutate(raw):
            raw["records"][0]["status"] = "MAYBE"

        with self.assertRaisesRegex(SnapshotError, "unknown value"):
            self._mutated(mutate)

        def mutate(raw):
            raw["records"][0]["unexpected"] = 1

        with self.assertRaisesRegex(SnapshotError, "unknown field"):
            self._mutated(mutate)

        def mutate(raw):
            raw["snapshot_version"] = 99

        with self.assertRaisesRegex(SnapshotError, "Unsupported snapshot_version"):
            self._mutated(mutate)

    def test_non_json_file_is_rejected(self):
        self.path.write_text("not json", encoding="utf-8")
        with self.assertRaises(SnapshotError):
            load_snapshot(self.path)


if __name__ == "__main__":
    unittest.main()
