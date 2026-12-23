import sys
import types
import unittest
from unittest import mock

from compare_db.adapters.mysql import MySQLAdapter
from compare_db.adapters.postgresql import PostgreSQLAdapter
from compare_db.config import ConnectionConfig
from compare_db.errors import AdapterError, ConfigError
from compare_db.models import TableRef


class FakeCursor:
    def __init__(self, connection):
        self.connection = connection
        self.closed = False

    def execute(self, sql, params=None):
        self.connection.executed.append((sql, params))
        response = self.connection.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        self.connection.current = response

    def fetchall(self):
        return self.connection.current

    def fetchone(self):
        return self.connection.current

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.executed = []
        self.current = None
        self.closed = False

    def cursor(self):
        return FakeCursor(self)

    def close(self):
        self.closed = True


def mysql_adapter():
    config = ConnectionConfig("mysql", "db.example", 3306, "reader", "PW")
    return MySQLAdapter(config, "secret")


def pg_adapter():
    config = ConnectionConfig("postgresql", "db.example", 5432, "reader", "PW")
    return PostgreSQLAdapter(config, "secret")


class MySQLAdapterTests(unittest.TestCase):
    def test_schema_resolution_and_validation(self):
        adapter = mysql_adapter()
        self.assertIsNone(adapter.resolve_schema("shop", None))
        self.assertIsNone(adapter.resolve_schema("shop", "shop"))
        with self.assertRaises(ConfigError):
            adapter.resolve_schema("shop", "other")

    def test_identifier_quoting_escapes_backticks(self):
        adapter = mysql_adapter()
        self.assertEqual(adapter.quote_identifier("odd`name"), "`odd``name`")
        self.assertEqual(
            adapter.qualified_table("shop", None, "odd`name"), "`shop`.`odd``name`"
        )
        with self.assertRaises(ValueError):
            adapter.quote_identifier("")

    def test_list_tables_returns_base_tables_and_views(self):
        adapter = mysql_adapter()
        connection = FakeConnection(
            [("Customers", "BASE TABLE"), ("v_orders", "VIEW")]
        )
        with mock.patch.object(adapter, "_connect", return_value=connection):
            tables = adapter.list_tables("shop", None, 30)

        self.assertEqual([(t.name, t.object_type) for t in tables], [
            ("Customers", "table"),
            ("v_orders", "view"),
        ])
        sql, params = connection.executed[0]
        self.assertIn("information_schema.TABLES", sql)
        self.assertEqual(params, ("shop",))
        self.assertTrue(connection.closed)

    def test_exact_count_uses_quoted_qualified_name(self):
        adapter = mysql_adapter()
        connection = FakeConnection((3,))
        ref = TableRef("shop", None, "odd`name")
        with mock.patch.object(adapter, "_connect", return_value=connection):
            result = adapter.count_rows(ref, "exact", 30)

        self.assertEqual(result.value, 3)
        self.assertFalse(result.estimated)
        self.assertEqual(result.method, "COUNT(*)")
        self.assertEqual(
            connection.executed[0],
            ("SELECT COUNT(*) FROM `shop`.`odd``name`", None),
        )

    def test_estimate_uses_information_schema(self):
        adapter = mysql_adapter()
        connection = FakeConnection((42,))
        ref = TableRef("shop", None, "orders")
        with mock.patch.object(adapter, "_connect", return_value=connection):
            result = adapter.count_rows(ref, "estimate", 30)

        self.assertEqual(result.value, 42)
        self.assertTrue(result.estimated)
        self.assertEqual(result.method, "information_schema.TABLE_ROWS")
        self.assertEqual(
            connection.executed[0][1], ("shop", "orders")
        )

    def test_estimate_falls_back_to_exact_when_statistics_are_missing(self):
        adapter = mysql_adapter()
        connection = FakeConnection((None,), (7,))
        ref = TableRef("shop", None, "orders")
        with mock.patch.object(adapter, "_connect", return_value=connection):
            result = adapter.count_rows(ref, "estimate", 30)

        self.assertEqual(result.value, 7)
        self.assertFalse(result.estimated)
        self.assertEqual(result.method, "COUNT(*)")
        self.assertEqual(len(connection.executed), 2)

    def test_connect_passes_timeouts_and_connection_parameters(self):
        adapter = mysql_adapter()
        connector = types.ModuleType("mysql.connector")
        connect = mock.Mock(return_value="connection")
        connector.connect = connect
        package = types.ModuleType("mysql")
        package.connector = connector
        with mock.patch.dict(
            sys.modules, {"mysql": package, "mysql.connector": connector}
        ):
            result = adapter._connect("shop", 12.2)

        self.assertEqual(result, "connection")
        kwargs = connect.call_args.kwargs
        self.assertEqual(kwargs["host"], "db.example")
        self.assertEqual(kwargs["port"], 3306)
        self.assertEqual(kwargs["user"], "reader")
        self.assertEqual(kwargs["password"], "secret")
        self.assertEqual(kwargs["connection_timeout"], 13)
        self.assertEqual(kwargs["read_timeout"], 13)
        self.assertEqual(kwargs["write_timeout"], 13)
        self.assertEqual(kwargs["charset"], "utf8mb4")

    def test_connection_error_retry_classification(self):
        class DriverError(Exception):
            errno = 2013

        adapter = mysql_adapter()
        connection = FakeConnection(DriverError("lost connection"))
        with mock.patch.object(adapter, "_connect", return_value=connection):
            with self.assertRaises(AdapterError) as context:
                adapter.list_tables("shop", None, 30)
        self.assertTrue(context.exception.retryable)

        connection = FakeConnection(DriverError("bad query"))
        DriverError.errno = 1064
        with mock.patch.object(adapter, "_connect", return_value=connection):
            with self.assertRaises(AdapterError) as context:
                adapter.list_tables("shop", None, 30)
        self.assertFalse(context.exception.retryable)


class PostgreSQLAdapterTests(unittest.TestCase):
    def test_schema_default_and_quoting(self):
        adapter = pg_adapter()
        self.assertEqual(adapter.resolve_schema("shop", None), "public")
        self.assertEqual(adapter.resolve_schema("shop", "sales"), "sales")
        self.assertEqual(adapter.quote_identifier('odd"name'), '"odd""name"')
        self.assertEqual(
            adapter.qualified_table("shop", "Sales", 'odd"name'),
            '"Sales"."odd""name"',
        )
        with self.assertRaises(ValueError):
            adapter.quote_identifier("")

    def test_list_tables_excludes_partition_children_and_maps_kinds(self):
        adapter = pg_adapter()
        connection = FakeConnection([("orders", "p"), ("events", "r"), ("v", "v"), ("mv", "m")])
        with mock.patch.object(adapter, "_connect", return_value=connection):
            tables = adapter.list_tables("shop", "public", 30)

        self.assertEqual([(t.name, t.object_type) for t in tables], [
            ("orders", "table"),
            ("events", "table"),
            ("v", "view"),
            ("mv", "materialized_view"),
        ])
        sql, params = connection.executed[0]
        self.assertIn("pg_catalog.pg_class", sql)
        self.assertIn("NOT c.relispartition", sql)
        self.assertIn("pg_catalog.pg_inherits", sql)
        self.assertIn("'r', 'p', 'v', 'm'", sql)
        self.assertEqual(params, ("public",))

    def test_exact_count(self):
        adapter = pg_adapter()
        connection = FakeConnection((11,))
        ref = TableRef("shop", "public", 'odd"name')
        with mock.patch.object(adapter, "_connect", return_value=connection):
            result = adapter.count_rows(ref, "exact", 30)

        self.assertEqual(result.value, 11)
        self.assertFalse(result.estimated)
        self.assertEqual(
            connection.executed[0],
            ('SELECT COUNT(*) FROM "public"."odd""name"', None),
        )

    def test_estimate_and_fallback(self):
        adapter = pg_adapter()
        ref = TableRef("shop", "public", "orders")
        connection = FakeConnection((42,))
        with mock.patch.object(adapter, "_connect", return_value=connection):
            result = adapter.count_rows(ref, "estimate", 30)
        self.assertEqual(result.value, 42)
        self.assertTrue(result.estimated)
        self.assertEqual(result.method, "pg_class.reltuples")
        self.assertEqual(connection.executed[0][1], ("public", "orders"))

        connection = FakeConnection((-1,), (9,))
        with mock.patch.object(adapter, "_connect", return_value=connection):
            result = adapter.count_rows(ref, "estimate", 30)
        self.assertEqual(result.value, 9)
        self.assertFalse(result.estimated)
        self.assertEqual(result.method, "COUNT(*)")
        self.assertEqual(len(connection.executed), 2)

    def test_connect_passes_timeouts_database_and_statement_timeout(self):
        adapter = pg_adapter()
        driver = types.ModuleType("psycopg2")
        connect = mock.Mock(return_value="connection")
        driver.connect = connect
        with mock.patch.dict(sys.modules, {"psycopg2": driver}):
            result = adapter._connect("shop", 12.2)

        self.assertEqual(result, "connection")
        kwargs = connect.call_args.kwargs
        self.assertEqual(kwargs["host"], "db.example")
        self.assertEqual(kwargs["port"], 5432)
        self.assertEqual(kwargs["user"], "reader")
        self.assertEqual(kwargs["password"], "secret")
        self.assertEqual(kwargs["dbname"], "shop")
        self.assertEqual(kwargs["connect_timeout"], 13)
        self.assertEqual(kwargs["options"], "-c statement_timeout=12200")
        self.assertEqual(kwargs["application_name"], "compare_db")

    def test_error_retry_classification(self):
        class OperationalError(Exception):
            pgcode = None

        class QueryCanceled(Exception):
            pgcode = "57014"

        adapter = pg_adapter()
        connection = FakeConnection(OperationalError("connection closed"))
        with mock.patch.object(adapter, "_connect", return_value=connection):
            with self.assertRaises(AdapterError) as context:
                adapter.list_tables("shop", "public", 30)
        self.assertTrue(context.exception.retryable)

        connection = FakeConnection(QueryCanceled("statement timeout"))
        with mock.patch.object(adapter, "_connect", return_value=connection):
            with self.assertRaises(AdapterError) as context:
                adapter.list_tables("shop", "public", 30)
        self.assertFalse(context.exception.retryable)


if __name__ == "__main__":
    unittest.main()
