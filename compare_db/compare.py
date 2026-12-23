"""Pure comparison logic. This module never touches databases or files."""

from .config import ResolvedMapping
from .errors import ComparisonError
from .models import (
    ComparisonReport,
    ComparisonRow,
    ComparisonStatus,
    CountStatus,
    Snapshot,
)
from .selection import matches_filters


def resolve_mappings(mappings, source_adapter, target_adapter):
    """Resolve default schemas and validate schema overrides for both sides."""
    resolved = []
    for mapping in mappings:
        source_adapter.validate_schema_override(
            mapping.source_database, mapping.source_schema
        )
        target_adapter.validate_schema_override(
            mapping.target_database, mapping.target_schema
        )
        resolved.append(
            ResolvedMapping(
                id=mapping.id,
                source_database=mapping.source_database,
                source_schema=source_adapter.resolve_schema(
                    mapping.source_database, mapping.source_schema
                ),
                target_database=mapping.target_database,
                target_schema=target_adapter.resolve_schema(
                    mapping.target_database, mapping.target_schema
                ),
                include=mapping.include,
                exclude=mapping.exclude,
                table_name_case=mapping.table_name_case,
            )
        )
    return resolved


def _select_records(records, database, schema, mapping):
    insensitive = mapping.table_name_case == "insensitive"
    return [
        record
        for record in records
        if record.database == database
        and record.schema == schema
        and matches_filters(
            record.table,
            mapping.include,
            mapping.exclude,
            case_insensitive=insensitive,
        )
    ]


def _match_key(name, mode):
    return name.casefold() if mode == "insensitive" else name


def _lookup(records, mapping, side):
    insensitive = mapping.table_name_case == "insensitive"
    lookup = {}
    original_names = {}
    for record in records:
        key = _match_key(record.table, mapping.table_name_case)
        if key in lookup:
            raise ComparisonError(
                "Mapping {!r}: source and target table names are ambiguous on the "
                "{} side under table_name_case={!r}: {!r} and {!r} both map to "
                "{!r}; use table_name_case=exact or narrow the mapping".format(
                    mapping.id,
                    side,
                    mapping.table_name_case,
                    original_names[key],
                    record.table,
                    key,
                )
            )
        lookup[key] = record
        original_names[key] = record.table
    return lookup


def _compare_pair(mapping_id, source_record, target_record):
    if source_record.object_type != target_record.object_type:
        return ComparisonRow(
            mapping_id,
            source_record,
            target_record,
            ComparisonStatus.OBJECT_TYPE_MISMATCH,
        )
    if source_record.value != target_record.value:
        status = ComparisonStatus.COUNT_MISMATCH
    else:
        status = ComparisonStatus.MATCH
    return ComparisonRow(mapping_id, source_record, target_record, status)


def _validate_snapshots(source_snapshot, target_snapshot):
    if source_snapshot.side != "source":
        raise ComparisonError("The first snapshot must have side='source'")
    if target_snapshot.side != "target":
        raise ComparisonError("The second snapshot must have side='target'")
    if source_snapshot.run_id != target_snapshot.run_id:
        raise ComparisonError(
            "Snapshots belong to different runs ({} != {}); refusing to compare "
            "snapshots that were not collected together".format(
                source_snapshot.run_id, target_snapshot.run_id
            )
        )
    for label, snapshot in (
        ("source", source_snapshot),
        ("target", target_snapshot),
    ):
        if not snapshot.complete or not snapshot.calculated_complete():
            raise ComparisonError(
                "The {} snapshot is incomplete; fix collection errors and run "
                "again".format(label)
            )
        for record in snapshot.records:
            if record.status not in (CountStatus.EXACT, CountStatus.ESTIMATE):
                raise ComparisonError(
                    "The {} snapshot contains an invalid record for {} with "
                    "status {}".format(label, record.table, record.status.value)
                )


def compare_snapshots(source_snapshot, target_snapshot, mappings):
    """Compare two complete snapshots according to resolved mappings."""
    _validate_snapshots(source_snapshot, target_snapshot)
    rows = []

    for mapping in mappings:
        source_records = _select_records(
            source_snapshot.records,
            mapping.source_database,
            mapping.source_schema,
            mapping,
        )
        target_records = _select_records(
            target_snapshot.records,
            mapping.target_database,
            mapping.target_schema,
            mapping,
        )
        source_lookup = _lookup(source_records, mapping, "source")
        target_lookup = _lookup(target_records, mapping, "target")

        keys = sorted(set(source_lookup) | set(target_lookup))
        for key in keys:
            source_record = source_lookup.get(key)
            target_record = target_lookup.get(key)
            if target_record is None:
                rows.append(
                    ComparisonRow(
                        mapping.id,
                        source_record,
                        None,
                        ComparisonStatus.MISSING_IN_TARGET,
                    )
                )
            elif source_record is None:
                rows.append(
                    ComparisonRow(
                        mapping.id,
                        None,
                        target_record,
                        ComparisonStatus.EXTRA_IN_TARGET,
                    )
                )
            else:
                rows.append(_compare_pair(mapping.id, source_record, target_record))

    return ComparisonReport(run_id=source_snapshot.run_id, rows=rows)
