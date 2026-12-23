"""CSV and JSON report generation."""

import csv
import io
import json
from dataclasses import dataclass
from pathlib import Path

from .io_utils import atomic_write_text
from .models import utc_now_iso

CSV_FIELDS = [
    "mapping_id",
    "source_database",
    "source_schema",
    "source_table",
    "target_database",
    "target_schema",
    "target_table",
    "source_status",
    "source_rows",
    "source_method",
    "target_status",
    "target_rows",
    "target_method",
    "result",
]


@dataclass(frozen=True)
class ReportFiles:
    csv_path: Path
    summary_path: Path


def _side_fields(prefix, record):
    if record is None:
        return {
            prefix + "_database": "",
            prefix + "_schema": "",
            prefix + "_table": "",
            prefix + "_status": "",
            prefix + "_rows": "",
            prefix + "_method": "",
        }
    return {
        prefix + "_database": record.database,
        prefix + "_schema": "" if record.schema is None else record.schema,
        prefix + "_table": record.table,
        prefix + "_status": record.status.value,
        prefix + "_rows": "" if record.value is None else record.value,
        prefix + "_method": record.method,
    }


def rows_to_csv_text(report):
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=CSV_FIELDS, lineterminator="\n")
    writer.writeheader()
    for row in report.rows:
        flat = {"mapping_id": row.mapping_id, "result": row.status.value}
        flat.update(_side_fields("source", row.source))
        flat.update(_side_fields("target", row.target))
        writer.writerow(flat)
    return output.getvalue()


def summary_to_dict(report):
    return {
        "run_id": report.run_id,
        "generated_at": utc_now_iso(),
        "consistent": not report.has_differences(),
        "total_tables": len(report.rows),
        "differences": report.difference_count(),
        "counts": report.count_by_status(),
    }


def write_csv(path, report):
    # UTF-8 with BOM opens correctly in Excel when table names contain non-ASCII.
    atomic_write_text(path, rows_to_csv_text(report), encoding="utf-8-sig")
    return Path(path)


def write_summary(path, report):
    text = json.dumps(summary_to_dict(report), ensure_ascii=False, indent=2) + "\n"
    atomic_write_text(path, text, encoding="utf-8")
    return Path(path)


def write_report(report, run_dir):
    run_dir = Path(run_dir)
    csv_path = write_csv(run_dir / "comparison_summary.csv", report)
    summary_path = write_summary(run_dir / "comparison_summary.json", report)
    return ReportFiles(csv_path=csv_path, summary_path=summary_path)
