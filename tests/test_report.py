import csv
import json
import tempfile
import unittest
from pathlib import Path

from compare_db.models import (
    ComparisonReport,
    ComparisonRow,
    ComparisonStatus,
    CountRecord,
    CountStatus,
)
from compare_db.report import CSV_FIELDS, write_report


def record(database, table, value):
    return CountRecord(
        database=database,
        schema=None,
        table=table,
        object_type="table",
        status=CountStatus.EXACT,
        value=value,
        method="COUNT(*)",
    )


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name)

    def read_csv(self, path):
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            return list(csv.DictReader(handle))

    def test_csv_contains_all_rows_and_explicit_blanks(self):
        report = ComparisonReport(
            run_id="run-1",
            rows=[
                ComparisonRow(
                    "m1",
                    record("src", "a", 5),
                    record("dst", "a", 5),
                    ComparisonStatus.MATCH,
                ),
                ComparisonRow(
                    "m1",
                    record("src", "missing", 2),
                    None,
                    ComparisonStatus.MISSING_IN_TARGET,
                ),
                ComparisonRow(
                    "m1",
                    None,
                    record("dst", "extra", 1),
                    ComparisonStatus.EXTRA_IN_TARGET,
                ),
            ],
        )
        files = write_report(report, self.path)
        rows = self.read_csv(files.csv_path)

        self.assertEqual(len(rows), 3)
        self.assertEqual(list(rows[0].keys()), CSV_FIELDS)
        self.assertEqual(rows[0]["result"], "MATCH")
        self.assertEqual(rows[0]["source_rows"], "5")
        self.assertEqual(rows[1]["result"], "MISSING_IN_TARGET")
        self.assertEqual(rows[1]["target_table"], "")
        self.assertEqual(rows[1]["target_rows"], "")
        self.assertEqual(rows[2]["result"], "EXTRA_IN_TARGET")
        self.assertEqual(rows[2]["source_table"], "")
        self.assertEqual(rows[2]["target_rows"], "1")

        # UTF-8 BOM makes non-ASCII table names open cleanly in Excel.
        self.assertTrue(files.csv_path.read_bytes().startswith(b"\xef\xbb\xbf"))

        summary = json.loads(files.summary_path.read_text(encoding="utf-8"))
        self.assertFalse(summary["consistent"])
        self.assertEqual(summary["total_tables"], 3)
        self.assertEqual(summary["differences"], 2)
        self.assertEqual(summary["counts"]["MATCH"], 1)
        self.assertEqual(summary["counts"]["COUNT_MISMATCH"], 0)
        self.assertEqual(summary["run_id"], "run-1")

    def test_consistent_report_still_writes_csv_and_json(self):
        report = ComparisonReport(
            run_id="run-2",
            rows=[
                ComparisonRow(
                    "m1",
                    record("src", "a", 0),
                    record("dst", "a", 0),
                    ComparisonStatus.MATCH,
                )
            ],
        )
        files = write_report(report, self.path)
        rows = self.read_csv(files.csv_path)
        self.assertEqual(len(rows), 1)
        summary = json.loads(files.summary_path.read_text(encoding="utf-8"))
        self.assertTrue(summary["consistent"])
        self.assertEqual(summary["differences"], 0)

    def test_empty_report_still_has_csv_header(self):
        report = ComparisonReport(run_id="run-3", rows=[])
        files = write_report(report, self.path)
        self.assertEqual(files.csv_path.read_text(encoding="utf-8-sig").strip(), ",".join(CSV_FIELDS))
        summary = json.loads(files.summary_path.read_text(encoding="utf-8"))
        self.assertTrue(summary["consistent"])
        self.assertEqual(summary["total_tables"], 0)


if __name__ == "__main__":
    unittest.main()
