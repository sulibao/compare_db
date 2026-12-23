"""Collect row-count snapshots from one database side."""

import logging
import time
from concurrent.futures import ThreadPoolExecutor

from .errors import AdapterError
from .models import (
    CollectionError,
    CountMeasurement,
    CountRecord,
    CountStatus,
    Snapshot,
    TableRef,
    utc_now_iso,
)
from .selection import is_supported_object_type, matches_filters

logger = logging.getLogger(__name__)
_VALID_SIDES = ("source", "target")


def _mapping_scope(mapping, side):
    return (
        getattr(mapping, side + "_database"),
        getattr(mapping, side + "_schema"),
    )


def _retry_delay(config, attempt):
    if config.retry_backoff_seconds <= 0:
        return
    time.sleep(config.retry_backoff_seconds * (2 ** attempt))


def _retry_call(operation, config, description):
    """Run an adapter operation, retrying only explicitly retryable failures."""
    for attempt in range(config.retries + 1):
        try:
            return operation()
        except AdapterError as exc:
            if not exc.retryable or attempt >= config.retries:
                raise
            logger.warning(
                "%s failed (%s); retry %d/%d",
                description,
                exc,
                attempt + 1,
                config.retries,
            )
            _retry_delay(config, attempt)
    raise AssertionError("unreachable")


def _inventory_keys(mappings, side):
    keys = set()
    for mapping in mappings:
        keys.add(_mapping_scope(mapping, side))
    return sorted(keys, key=lambda item: (item[0], item[1] or ""))


def _normalize_inventory(objects, database, schema):
    if objects is None:
        raise AdapterError(
            "Inventory query returned no result for {}".format(database)
        )
    normalized = []
    for item in objects:
        name = getattr(item, "name", None)
        object_type = getattr(item, "object_type", None)
        if not isinstance(name, str) or not name or not isinstance(object_type, str):
            raise AdapterError(
                "Inventory query returned an invalid table entry for {}".format(
                    database
                )
            )
        normalized.append((name, object_type))
    return normalized


def _select_tables(inventory, mappings, side, include_views):
    selected = {}
    for mapping in mappings:
        database, schema = _mapping_scope(mapping, side)
        objects = inventory.get((database, schema), [])
        for name, object_type in objects:
            if not is_supported_object_type(object_type, include_views):
                continue
            if not matches_filters(
                name,
                mapping.include,
                mapping.exclude,
                case_insensitive=mapping.table_name_case == "insensitive",
            ):
                continue
            ref = TableRef(database, schema, name, object_type)
            selected[ref.key] = ref
    return [
        selected[key]
        for key in sorted(selected, key=lambda key: (key[0], key[1] or "", key[2]))
    ]


def _validate_measurement(measurement, table_ref):
    if not isinstance(measurement, CountMeasurement):
        raise AdapterError(
            "Adapter returned an invalid count result for {}".format(table_ref.table)
        )
    if type(measurement.value) is not int or measurement.value < 0:
        raise AdapterError(
            "Adapter returned a negative or non-integer count for {}".format(
                table_ref.table
            )
        )
    if not isinstance(measurement.method, str) or not measurement.method:
        raise AdapterError(
            "Adapter returned an empty count method for {}".format(table_ref.table)
        )
    if type(measurement.estimated) is not bool:
        raise AdapterError(
            "Adapter returned an invalid estimate flag for {}".format(table_ref.table)
        )


def _count_one(adapter, table_ref, config):
    started = time.monotonic()
    last_error = None
    for attempt in range(config.retries + 1):
        try:
            measurement = adapter.count_rows(
                table_ref, config.count_mode, config.timeout_seconds
            )
            _validate_measurement(measurement, table_ref)
            status = (
                CountStatus.ESTIMATE
                if measurement.estimated
                else CountStatus.EXACT
            )
            return CountRecord(
                database=table_ref.database,
                schema=table_ref.schema,
                table=table_ref.table,
                object_type=table_ref.object_type,
                status=status,
                value=measurement.value,
                method=measurement.method,
                elapsed_ms=(time.monotonic() - started) * 1000.0,
                error=None,
            )
        except AdapterError as exc:
            last_error = exc
            if not exc.retryable or attempt >= config.retries:
                break
            logger.warning(
                "Counting %s failed (%s); retry %d/%d",
                _describe_ref(table_ref),
                exc,
                attempt + 1,
                config.retries,
            )
            _retry_delay(config, attempt)
        except Exception as exc:  # keep one bad table from aborting the run
            last_error = AdapterError("Unexpected error: {}".format(exc))
            break

    return CountRecord(
        database=table_ref.database,
        schema=table_ref.schema,
        table=table_ref.table,
        object_type=table_ref.object_type,
        status=CountStatus.FAILED,
        value=None,
        method="",
        elapsed_ms=(time.monotonic() - started) * 1000.0,
        error=str(last_error) if last_error else "Unknown counting error",
    )


def _describe_ref(table_ref):
    prefix = table_ref.database
    if table_ref.schema is not None:
        prefix = "{}.{}".format(prefix, table_ref.schema)
    return "{}.{}".format(prefix, table_ref.table)


def collect_snapshot(adapter, mappings, config, run_id, side):
    """Collect a snapshot for one side using bounded table-level concurrency."""
    if side not in _VALID_SIDES:
        raise ValueError("side must be 'source' or 'target'")

    started_at = utc_now_iso()
    inventory = {}
    inventory_errors = []

    for database, schema in _inventory_keys(mappings, side):
        scope = "{}".format(database)
        if schema is not None:
            scope = "{}.{}".format(database, schema)
        try:
            objects = _retry_call(
                lambda database=database, schema=schema: adapter.list_tables(
                    database, schema, config.timeout_seconds
                ),
                config,
                "Listing tables in {}".format(scope),
            )
            inventory[(database, schema)] = _normalize_inventory(
                objects, database, schema
            )
            logger.info(
                "Found %d object(s) in %s", len(inventory[(database, schema)]), scope
            )
        except AdapterError as exc:
            message = str(exc)
            inventory_errors.append(CollectionError(database, schema, message))
            logger.error("Cannot list tables in %s: %s", scope, message)
        except Exception as exc:
            message = "Unexpected error: {}".format(exc)
            inventory_errors.append(CollectionError(database, schema, message))
            logger.error("Cannot list tables in %s: %s", scope, message)

    selected = _select_tables(inventory, mappings, side, config.include_views)
    logger.info(
        "Collecting row counts for %d table(s) with concurrency=%d mode=%s",
        len(selected),
        config.concurrency,
        config.count_mode,
    )

    if selected:
        workers = min(config.concurrency, len(selected))
        with ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="count"
        ) as executor:
            records = list(
                executor.map(
                    lambda table_ref: _count_one(adapter, table_ref, config),
                    selected,
                )
            )
    else:
        records = []

    failed = [record for record in records if record.status == CountStatus.FAILED]
    for record in failed:
        logger.error("Counting %s failed: %s", _describe_ref(record.ref), record.error)

    snapshot = Snapshot(
        run_id=run_id,
        side=side,
        database_type=adapter.dialect,
        started_at=started_at,
        finished_at=utc_now_iso(),
        records=records,
        inventory_errors=inventory_errors,
        complete=True,
    )
    snapshot.complete = snapshot.calculated_complete()
    logger.info(
        "%s snapshot %s: %d counted, %d failed, %d inventory error(s)",
        side.capitalize(),
        "complete" if snapshot.complete else "INCOMPLETE",
        len(records) - len(failed),
        len(failed),
        len(inventory_errors),
    )
    return snapshot
