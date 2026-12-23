"""Database adapter contract."""


from abc import ABC, abstractmethod


class DatabaseAdapter(ABC):
    """Minimal database-specific operations needed for row-count comparison.

    Adapters are stateless between calls and safe to call from multiple threads.
    """

    dialect = ""
    default_port = 0
    default_schema = None

    @abstractmethod
    def list_tables(self, database, schema, timeout):
        """Return a list of TableObject for base tables and views in the scope."""

    @abstractmethod
    def count_rows(self, table_ref, mode, timeout):
        """Return a CountMeasurement for table_ref using exact or estimate mode."""

    @abstractmethod
    def quote_identifier(self, identifier):
        """Quote an identifier for this dialect."""

    @abstractmethod
    def qualified_table(self, database, schema, table):
        """Return a safely quoted, fully qualified table reference."""

    def resolve_schema(self, database, schema):
        """Return the effective schema for a side of a mapping."""
        return self.default_schema if schema is None else schema

    def validate_schema_override(self, database, schema):
        """Raise ConfigError when a schema override is not meaningful."""
        return
