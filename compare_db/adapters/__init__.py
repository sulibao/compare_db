"""Database adapter factory."""

from ..errors import ConfigError
from .mysql import MySQLAdapter
from .postgresql import PostgreSQLAdapter

_ADAPTERS = {
    "mysql": MySQLAdapter,
    "postgresql": PostgreSQLAdapter,
}


def create_adapter(config, password):
    adapter_class = _ADAPTERS.get(config.type)
    if adapter_class is None:
        raise ConfigError("Unsupported database type: {}".format(config.type))
    return adapter_class(config, password)
