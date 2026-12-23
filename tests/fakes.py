"""Test doubles shared by the unit tests."""

import threading

from compare_db.adapters.base import DatabaseAdapter
from compare_db.models import CountMeasurement, TableObject


class FakeAdapter(DatabaseAdapter):
    """In-memory adapter with injectable inventory and count behavior."""

    def __init__(
        self,
        dialect="mysql",
        default_schema=None,
        inventory=None,
        count_handler=None,
        list_handler=None,
    ):
        self.dialect = dialect
        self.default_schema = default_schema
        self.inventory = inventory or {}
        self.count_handler = count_handler
        self.list_handler = list_handler
        self.list_calls = []
        self.count_calls = []
        self._lock = threading.Lock()

    def list_tables(self, database, schema, timeout):
        with self._lock:
            self.list_calls.append((database, schema, timeout))
        if self.list_handler is not None:
            return self.list_handler(database, schema, timeout)
        return list(self.inventory.get((database, schema), []))

    def count_rows(self, table_ref, mode, timeout):
        with self._lock:
            self.count_calls.append((table_ref, mode, timeout))
            call_number = sum(
                1
                for call in self.count_calls
                if call[0].key == table_ref.key
            )
        if self.count_handler is not None:
            return self.count_handler(table_ref, mode, timeout, call_number)
        raise AssertionError("No count handler configured for {}".format(table_ref))

    def quote_identifier(self, identifier):
        return "`{}`".format(identifier)

    def qualified_table(self, database, schema, table):
        if schema is None:
            return "{}.{}".format(database, table)
        return "{}.{}.{}".format(database, schema, table)


def exact(value, method="COUNT(*)"):
    return CountMeasurement(value=value, method=method, estimated=False)


def estimate(value, method="statistics"):
    return CountMeasurement(value=value, method=method, estimated=True)


def table(name, object_type="table"):
    return TableObject(name=name, object_type=object_type)
