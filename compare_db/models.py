"""Shared data models."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import List, Optional


def utc_now_iso():
    """Return the current UTC time in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class CountStatus(str, Enum):
    EXACT = "EXACT"
    ESTIMATE = "ESTIMATE"
    FAILED = "FAILED"


class ComparisonStatus(str, Enum):
    MATCH = "MATCH"
    COUNT_MISMATCH = "COUNT_MISMATCH"
    MISSING_IN_TARGET = "MISSING_IN_TARGET"
    EXTRA_IN_TARGET = "EXTRA_IN_TARGET"
    OBJECT_TYPE_MISMATCH = "OBJECT_TYPE_MISMATCH"


@dataclass(frozen=True)
class TableObject:
    """An object returned by a database inventory query."""

    name: str
    object_type: str = "table"


@dataclass(frozen=True)
class TableRef:
    """A fully resolved table identity."""

    database: str
    schema: Optional[str]
    table: str
    object_type: str = "table"

    @property
    def key(self):
        return self.database, self.schema, self.table


@dataclass(frozen=True)
class CountMeasurement:
    """The result returned by a database adapter for one table."""

    value: int
    method: str
    estimated: bool = False


@dataclass(frozen=True)
class CollectionError:
    database: str
    schema: Optional[str]
    error: str


@dataclass(frozen=True)
class CountRecord:
    database: str
    schema: Optional[str]
    table: str
    object_type: str
    status: CountStatus
    value: Optional[int]
    method: str = ""
    elapsed_ms: float = 0.0
    error: Optional[str] = None

    @property
    def ref(self):
        return TableRef(self.database, self.schema, self.table, self.object_type)

    @property
    def row_key(self):
        return self.database, self.schema, self.table


@dataclass
class Snapshot:
    run_id: str
    side: str
    database_type: str
    started_at: str
    finished_at: str
    records: List[CountRecord] = field(default_factory=list)
    inventory_errors: List[CollectionError] = field(default_factory=list)
    complete: bool = True
    snapshot_version: int = 1

    def calculated_complete(self):
        return not self.inventory_errors and all(
            record.status != CountStatus.FAILED for record in self.records
        )


@dataclass(frozen=True)
class ComparisonRow:
    mapping_id: str
    source: Optional[CountRecord]
    target: Optional[CountRecord]
    status: ComparisonStatus


@dataclass
class ComparisonReport:
    run_id: str
    rows: List[ComparisonRow]

    def count_by_status(self):
        counts = {status.value: 0 for status in ComparisonStatus}
        for row in self.rows:
            counts[row.status.value] += 1
        return counts

    def has_differences(self):
        return any(row.status != ComparisonStatus.MATCH for row in self.rows)

    def difference_count(self):
        return sum(1 for row in self.rows if row.status != ComparisonStatus.MATCH)
