"""Run orchestration: collect both sides, verify completeness, compare, report."""

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from .collect import collect_snapshot
from .compare import compare_snapshots, resolve_mappings
from .errors import CompareError, ConfigError
from .models import ComparisonReport, CountStatus, Snapshot
from .report import ReportFiles, write_report
from .snapshot import save_snapshot

logger = logging.getLogger(__name__)

EXIT_MATCH = 0
EXIT_DIFFERENCES = 1
EXIT_ERROR = 2


@dataclass
class RunResult:
    exit_code: int
    run_id: str
    run_dir: Path
    source_snapshot: Snapshot
    target_snapshot: Snapshot
    report: Optional[ComparisonReport] = None
    files: Optional[ReportFiles] = None


def generate_run_id():
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return "{}-{}".format(timestamp, uuid.uuid4().hex[:8])


def _create_run_dir(output_root, run_id):
    output_root = Path(output_root)
    try:
        output_root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise CompareError(
            "Cannot create output directory {}: {}".format(output_root, exc)
        )
    if run_id is not None:
        run_dir = output_root / run_id
        try:
            run_dir.mkdir()
        except OSError as exc:
            raise CompareError(
                "Cannot create run directory {}: {}".format(run_dir, exc)
            )
        return run_id, run_dir

    for _ in range(5):
        candidate = generate_run_id()
        run_dir = output_root / candidate
        try:
            run_dir.mkdir()
            return candidate, run_dir
        except FileExistsError:
            continue
        except OSError as exc:
            raise CompareError(
                "Cannot create run directory {}: {}".format(run_dir, exc)
            )
    raise CompareError("Could not allocate a unique run directory")


def _incomplete_message(snapshot):
    failed_tables = sum(
        1 for record in snapshot.records if record.status == CountStatus.FAILED
    )
    return "{} snapshot is incomplete: {} failed table(s), {} inventory error(s)".format(
        snapshot.side,
        failed_tables,
        len(snapshot.inventory_errors),
    )


def run_comparison(config, source_adapter, target_adapter, run_id=None):
    """Execute one comparison run and return its result and process exit code."""
    resolved_mappings = resolve_mappings(
        config.mappings, source_adapter, target_adapter
    )
    if source_adapter.dialect != config.source.type:
        raise ConfigError("Source adapter type does not match configuration")
    if target_adapter.dialect != config.target.type:
        raise ConfigError("Target adapter type does not match configuration")

    run_id, run_dir = _create_run_dir(config.output_dir, run_id)
    logger.info("Run %s started; artifacts directory: %s", run_id, run_dir)

    source_snapshot = collect_snapshot(
        source_adapter,
        resolved_mappings,
        config.collection,
        run_id,
        "source",
    )
    save_snapshot(run_dir / "source_snapshot.json", source_snapshot)

    target_snapshot = collect_snapshot(
        target_adapter,
        resolved_mappings,
        config.collection,
        run_id,
        "target",
    )
    save_snapshot(run_dir / "target_snapshot.json", target_snapshot)

    if not source_snapshot.complete or not target_snapshot.complete:
        if not source_snapshot.complete:
            logger.error(_incomplete_message(source_snapshot))
        if not target_snapshot.complete:
            logger.error(_incomplete_message(target_snapshot))
        logger.error(
            "Snapshots were saved for diagnosis, but no comparison report was "
            "written because missing data must not be reported as a difference"
        )
        return RunResult(
            exit_code=EXIT_ERROR,
            run_id=run_id,
            run_dir=run_dir,
            source_snapshot=source_snapshot,
            target_snapshot=target_snapshot,
        )

    report = compare_snapshots(
        source_snapshot, target_snapshot, resolved_mappings
    )
    files = write_report(report, run_dir)

    if report.has_differences():
        exit_code = EXIT_DIFFERENCES
        logger.warning(
            "Comparison finished: %d difference(s) across %d table(s)",
            report.difference_count(),
            len(report.rows),
        )
    else:
        exit_code = EXIT_MATCH
        logger.info(
            "Comparison finished: all %d table(s) match", len(report.rows)
        )
    logger.info("CSV report: %s", files.csv_path)
    logger.info("JSON summary: %s", files.summary_path)

    return RunResult(
        exit_code=exit_code,
        run_id=run_id,
        run_dir=run_dir,
        source_snapshot=source_snapshot,
        target_snapshot=target_snapshot,
        report=report,
        files=files,
    )
