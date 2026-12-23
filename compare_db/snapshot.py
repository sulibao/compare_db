"""Snapshot serialization and integrity checks."""

import json
from pathlib import Path

from .errors import SnapshotError
from .io_utils import atomic_write_text
from .models import (
    CollectionError,
    CountRecord,
    CountStatus,
    Snapshot,
)

SNAPSHOT_VERSION = 1
_VALID_SIDES = ("source", "target")


def _fail(message):
    raise SnapshotError(message)


def _require_dict(value, where, keys):
    if not isinstance(value, dict):
        _fail("{} must be a JSON object".format(where))
    missing = sorted(set(keys) - set(value))
    if missing:
        _fail("{} is missing field(s): {}".format(where, ", ".join(missing)))
    unknown = sorted(set(value) - set(keys))
    if unknown:
        _fail("{} has unknown field(s): {}".format(where, ", ".join(unknown)))
    return value


def _require_str(value, where, allow_empty=False):
    if not isinstance(value, str) or (not allow_empty and not value):
        _fail("{} must be a non-empty string".format(where))
    return value


def _require_optional_str(value, where):
    if value is not None and not isinstance(value, str):
        _fail("{} must be a string or null".format(where))
    return value


def _count_record_to_dict(record):
    return {
        "database": record.database,
        "schema": record.schema,
        "table": record.table,
        "object_type": record.object_type,
        "status": record.status.value,
        "value": record.value,
        "method": record.method,
        "elapsed_ms": round(record.elapsed_ms, 3),
        "error": record.error,
    }


def _parse_count_record(raw, where):
    raw = _require_dict(
        raw,
        where,
        {
            "database",
            "schema",
            "table",
            "object_type",
            "status",
            "value",
            "method",
            "elapsed_ms",
            "error",
        },
    )
    database = _require_str(raw["database"], where + ".database")
    schema = _require_optional_str(raw["schema"], where + ".schema")
    table = _require_str(raw["table"], where + ".table")
    object_type = _require_str(raw["object_type"], where + ".object_type")

    try:
        status = CountStatus(raw["status"])
    except ValueError:
        _fail("{}.status has an unknown value: {!r}".format(where, raw["status"]))

    value = raw["value"]
    error = raw["error"]
    method = raw["method"]
    elapsed_ms = raw["elapsed_ms"]
    if not isinstance(method, str):
        _fail("{}.method must be a string".format(where))
    if type(elapsed_ms) not in (int, float) or elapsed_ms < 0:
        _fail("{}.elapsed_ms must be a non-negative number".format(where))

    if status == CountStatus.FAILED:
        if value is not None:
            _fail("{}.value must be null for a failed count".format(where))
        _require_str(error, where + ".error")
    else:
        if type(value) is not int or value < 0:
            _fail("{}.value must be a non-negative integer".format(where))
        if not method:
            _fail("{}.method must be non-empty for a completed count".format(where))
        if error is not None:
            _fail("{}.error must be null for a completed count".format(where))

    return CountRecord(
        database=database,
        schema=schema,
        table=table,
        object_type=object_type,
        status=status,
        value=value,
        method=method,
        elapsed_ms=float(elapsed_ms),
        error=error,
    )


def snapshot_to_dict(snapshot):
    return {
        "snapshot_version": SNAPSHOT_VERSION,
        "run_id": snapshot.run_id,
        "side": snapshot.side,
        "database_type": snapshot.database_type,
        "started_at": snapshot.started_at,
        "finished_at": snapshot.finished_at,
        "complete": snapshot.complete,
        "inventory_errors": [
            {
                "database": item.database,
                "schema": item.schema,
                "error": item.error,
            }
            for item in snapshot.inventory_errors
        ],
        "records": [_count_record_to_dict(record) for record in snapshot.records],
    }


def snapshot_to_json(snapshot):
    return (
        json.dumps(
            snapshot_to_dict(snapshot), ensure_ascii=False, indent=2
        )
        + "\n"
    )


def save_snapshot(path, snapshot):
    atomic_write_text(path, snapshot_to_json(snapshot), encoding="utf-8")


def load_snapshot(path, expected_side=None):
    path = Path(path)
    if expected_side is not None and expected_side not in _VALID_SIDES:
        raise ValueError("expected_side must be 'source' or 'target'")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise SnapshotError("Cannot read snapshot {}: {}".format(path, exc))
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        raise SnapshotError("Snapshot {} is not valid JSON: {}".format(path, exc))

    raw = _require_dict(
        raw,
        "snapshot",
        {
            "snapshot_version",
            "run_id",
            "side",
            "database_type",
            "started_at",
            "finished_at",
            "complete",
            "inventory_errors",
            "records",
        },
    )
    if raw["snapshot_version"] != SNAPSHOT_VERSION:
        _fail(
            "Unsupported snapshot_version: {!r}".format(raw["snapshot_version"])
        )
    side = _require_str(raw["side"], "side")
    if side not in _VALID_SIDES:
        _fail("side must be 'source' or 'target'")
    if expected_side is not None and side != expected_side:
        _fail("Expected a {} snapshot but found side={!r}".format(expected_side, side))
    if type(raw["complete"]) is not bool:
        _fail("complete must be a boolean")

    inventory_raw = raw["inventory_errors"]
    if not isinstance(inventory_raw, list):
        _fail("inventory_errors must be a list")
    inventory_errors = []
    for index, item in enumerate(inventory_raw):
        where = "inventory_errors[{}]".format(index)
        item = _require_dict(item, where, {"database", "schema", "error"})
        inventory_errors.append(
            CollectionError(
                database=_require_str(item["database"], where + ".database"),
                schema=_require_optional_str(item["schema"], where + ".schema"),
                error=_require_str(item["error"], where + ".error"),
            )
        )

    records_raw = raw["records"]
    if not isinstance(records_raw, list):
        _fail("records must be a list")
    records = []
    seen = set()
    for index, item in enumerate(records_raw):
        record = _parse_count_record(item, "records[{}]".format(index))
        if record.row_key in seen:
            _fail("Duplicate table record in snapshot: {!r}".format(record.row_key))
        seen.add(record.row_key)
        records.append(record)

    snapshot = Snapshot(
        run_id=_require_str(raw["run_id"], "run_id"),
        side=side,
        database_type=_require_str(raw["database_type"], "database_type"),
        started_at=_require_str(raw["started_at"], "started_at"),
        finished_at=_require_str(raw["finished_at"], "finished_at"),
        records=records,
        inventory_errors=inventory_errors,
        complete=raw["complete"],
        snapshot_version=SNAPSHOT_VERSION,
    )
    if snapshot.complete != snapshot.calculated_complete():
        _fail(
            "Snapshot complete flag is inconsistent with failed records or "
            "inventory errors"
        )
    return snapshot
