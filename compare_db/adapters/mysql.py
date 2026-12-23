"""MySQL-compatible adapter (MySQL, and TDSQL via its MySQL protocol)."""

import math

from ..errors import AdapterError, ConfigError
from ..models import CountMeasurement, TableObject
from .base import DatabaseAdapter

# Connection-level failures worth retrying. Query errors such as a timeout
# (3024) or lock wait timeout (1205) are not retried automatically because
# repeating them only increases load on the source or target database.
_RETRYABLE_ERRNOS = {2003, 2006, 2013, 2055}


class MySQLAdapter(DatabaseAdapter):
    dialect = "mysql"
    default_port = 3306
    default_schema = None

    def __init__(self, config, password):
        self.host = config.host
        self.port = config.port
        self.user = config.user
        self.password = password

    def validate_schema_override(self, database, schema):
        if schema is not None and schema != database:
            raise ConfigError(
                "MySQL mappings use the database as the schema; "
                "source_schema/target_schema must be omitted or equal to the database"
            )

    def resolve_schema(self, database, schema):
        self.validate_schema_override(database, schema)
        return None

    @staticmethod
    def quote_identifier(identifier):
        if not isinstance(identifier, str) or not identifier:
            raise ValueError("Identifier must be a non-empty string")
        return "`{}`".format(identifier.replace("`", "``"))

    def qualified_table(self, database, schema, table):
        # In MySQL the connection database acts as the schema qualifier.
        return "{}.{}".format(
            self.quote_identifier(database), self.quote_identifier(table)
        )

    def _connect(self, database, timeout):
        try:
            import mysql.connector
        except ImportError as exc:
            raise AdapterError(
                "MySQL driver is not installed. Install mysql-connector-python.",
                retryable=False,
            ) from exc

        seconds = max(1, int(math.ceil(timeout)))
        try:
            return mysql.connector.connect(
                host=self.host,
                port=self.port,
                user=self.user,
                password=self.password,
                connection_timeout=seconds,
                read_timeout=seconds,
                write_timeout=seconds,
                charset="utf8mb4",
            )
        except Exception as exc:
            raise self._wrap(exc, "connect") from exc

    def _wrap(self, exc, action):
        errno = getattr(exc, "errno", None)
        return AdapterError(
            "MySQL {} failed: {}".format(action, exc),
            retryable=errno in _RETRYABLE_ERRNOS,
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
        query = (
            "SELECT TABLE_NAME, TABLE_TYPE "
            "FROM information_schema.TABLES "
            "WHERE TABLE_SCHEMA = %s AND TABLE_TYPE IN ('BASE TABLE', 'VIEW') "
            "ORDER BY TABLE_NAME"
        )
        connection = None
        cursor = None
        try:
            connection = self._connect(database, timeout)
            cursor = connection.cursor()
            cursor.execute(query, (database,))
            objects = []
            for row in cursor.fetchall():
                name, table_type = row[0], row[1]
                kind = "view" if str(table_type).upper() == "VIEW" else "table"
                objects.append(TableObject(name=name, object_type=kind))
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
                    "MySQL COUNT(*) returned no value for {}.{}".format(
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
            "SELECT TABLE_ROWS FROM information_schema.TABLES "
            "WHERE TABLE_SCHEMA = %s AND TABLE_NAME = %s"
        )
        connection = None
        cursor = None
        try:
            connection = self._connect(table_ref.database, timeout)
            cursor = connection.cursor()
            cursor.execute(query, (table_ref.database, table_ref.table))
            row = cursor.fetchone()
            if not row or row[0] is None:
                return None
            value = int(row[0])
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
                    method="information_schema.TABLE_ROWS",
                    estimated=True,
                )
            # Statistics are unavailable (often for views or never-analyzed
            # tables). Fall back to an exact count and label it as exact.
        value = self._exact_count(table_ref, timeout)
        return CountMeasurement(value=value, method="COUNT(*)", estimated=False)
