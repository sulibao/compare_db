"""PostgreSQL-compatible adapter (PostgreSQL, and TDSQL via its PG protocol)."""

import math

from ..errors import AdapterError, ConfigError
from ..models import CountMeasurement, TableObject
from .base import DatabaseAdapter


class PostgreSQLAdapter(DatabaseAdapter):
    dialect = "postgresql"
    default_port = 5432
    default_schema = "public"

    def __init__(self, config, password):
        self.host = config.host
        self.port = config.port
        self.user = config.user
        self.password = password

    @staticmethod
    def quote_identifier(identifier):
        if not isinstance(identifier, str) or not identifier:
            raise ValueError("Identifier must be a non-empty string")
        return '"{}"'.format(identifier.replace('"', '""'))

    def qualified_table(self, database, schema, table):
        # The database is selected by the connection; schema qualifies the table.
        if schema is None:
            raise ConfigError("PostgreSQL requires an explicit or default schema")
        return "{}.{}".format(
            self.quote_identifier(schema), self.quote_identifier(table)
        )

    def _connect(self, database, timeout):
        try:
            import psycopg2
        except ImportError as exc:
            raise AdapterError(
                "PostgreSQL driver is not installed. Install psycopg2-binary.",
                retryable=False,
            ) from exc

        seconds = max(1, int(math.ceil(timeout)))
        milliseconds = max(1, int(timeout * 1000))
        try:
            return psycopg2.connect(
                host=self.host,
                port=self.port,
                user=self.user,
                password=self.password,
                dbname=database,
                connect_timeout=seconds,
                application_name="compare_db",
                options="-c statement_timeout={}".format(milliseconds),
            )
        except Exception as exc:
            raise self._wrap(exc, "connect") from exc

    @staticmethod
    def _wrap(exc, action):
        pgcode = getattr(exc, "pgcode", None)
        retryable = pgcode is None and exc.__class__.__name__ in (
            "OperationalError",
            "InterfaceError",
        )
        return AdapterError(
            "PostgreSQL {} failed: {}".format(action, exc), retryable=retryable
        )

    @staticmethod
    def _close(connection, cursor):
        if cursor is not None:
            try:
                cursor.close()
            except Exception:
                pass
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass

    def list_tables(self, database, schema, timeout):
        # relkind 'r' is a regular table, 'p' is a partitioned parent. Child
        # partitions are excluded via relispartition so they are not counted
        # a second time. Views and materialized views are returned as well and
        # are filtered by the collector unless explicitly requested.
        query = (
            "SELECT c.relname, c.relkind "
            "FROM pg_catalog.pg_class AS c "
            "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relkind IN ('r', 'p', 'v', 'm') "
            "AND NOT c.relispartition "
            "AND NOT EXISTS ("
            "SELECT 1 FROM pg_catalog.pg_inherits AS i WHERE i.inhrelid = c.oid"
            ") "
            "ORDER BY c.relname"
        )
        connection = None
        cursor = None
        try:
            connection = self._connect(database, timeout)
            cursor = connection.cursor()
            cursor.execute(query, (schema,))
            kind_map = {
                "r": "table",
                "p": "table",
                "v": "view",
                "m": "materialized_view",
            }
            objects = []
            for row in cursor.fetchall():
                name, relkind = row[0], row[1]
                objects.append(
                    TableObject(name=name, object_type=kind_map.get(relkind, "table"))
                )
            return objects
        except AdapterError:
            raise
        except Exception as exc:
            raise self._wrap(exc, "list tables") from exc
        finally:
            self._close(connection, cursor)

    def _exact_count(self, table_ref, timeout):
        query = "SELECT COUNT(*) FROM {}".format(
            self.qualified_table(
                table_ref.database, table_ref.schema, table_ref.table
            )
        )
        connection = None
        cursor = None
        try:
            connection = self._connect(table_ref.database, timeout)
            cursor = connection.cursor()
            cursor.execute(query)
            row = cursor.fetchone()
            if not row or row[0] is None:
                raise AdapterError(
                    "PostgreSQL COUNT(*) returned no value for {}.{}".format(
                        table_ref.database, table_ref.table
                    )
                )
            return int(row[0])
        except AdapterError:
            raise
        except Exception as exc:
            raise self._wrap(exc, "row count") from exc
        finally:
            self._close(connection, cursor)

    def _estimate_count(self, table_ref, timeout):
        query = (
            "SELECT c.reltuples::bigint "
            "FROM pg_catalog.pg_class AS c "
            "JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace "
            "WHERE n.nspname = %s AND c.relname = %s "
            "AND c.relkind IN ('r', 'p', 'v', 'm') "
            "AND NOT c.relispartition "
            "AND NOT EXISTS ("
            "SELECT 1 FROM pg_catalog.pg_inherits AS i WHERE i.inhrelid = c.oid"
            ")"
        )
        connection = None
        cursor = None
        try:
            connection = self._connect(table_ref.database, timeout)
            cursor = connection.cursor()
            cursor.execute(query, (table_ref.schema, table_ref.table))
            row = cursor.fetchone()
            if not row or row[0] is None:
                return None
            value = int(row[0])
            # PostgreSQL reports -1 when a relation has never been analyzed.
            return value if value >= 0 else None
        except AdapterError:
            raise
        except Exception as exc:
            raise self._wrap(exc, "row estimate") from exc
        finally:
            self._close(connection, cursor)

    def count_rows(self, table_ref, mode, timeout):
        if mode == "estimate":
            estimated = self._estimate_count(table_ref, timeout)
            if estimated is not None:
                return CountMeasurement(
                    value=estimated,
                    method="pg_class.reltuples",
                    estimated=True,
                )
            # No usable statistics: fall back to an exact count.
        value = self._exact_count(table_ref, timeout)
        return CountMeasurement(value=value, method="COUNT(*)", estimated=False)
