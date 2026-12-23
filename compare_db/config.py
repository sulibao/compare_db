"""Configuration models, validation, and JSON config loading."""

import json
import os
import getpass
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Tuple

from .errors import ConfigError

SUPPORTED_DATABASE_TYPES = ("mysql", "postgresql")
DEFAULT_PORTS = {"mysql": 3306, "postgresql": 5432}
COUNT_MODES = ("exact", "estimate")
TABLE_NAME_CASES = ("exact", "insensitive")


def _is_int(value):
    return type(value) is int


def _is_number(value):
    return type(value) in (int, float)


def _require_mapping(value, where):
    if not isinstance(value, dict):
        raise ConfigError("{} must be a JSON object".format(where))
    return value


def _check_keys(value, allowed, where):
    unknown = sorted(set(value) - set(allowed))
    if unknown:
        raise ConfigError(
            "Unknown field(s) in {}: {}".format(where, ", ".join(unknown))
        )


def _required_str(value, where):
    if not isinstance(value, str) or not value:
        raise ConfigError("{} must be a non-empty string".format(where))
    return value


def _optional_str(value, where):
    if value is None:
        return None
    return _required_str(value, where)


@dataclass(frozen=True)
class ConnectionConfig:
    type: str
    host: str
    port: int
    user: str
    password_env: str

    def __post_init__(self):
        if self.type not in SUPPORTED_DATABASE_TYPES:
            raise ConfigError(
                "Database type must be one of: {}".format(
                    ", ".join(SUPPORTED_DATABASE_TYPES)
                )
            )
        for name in ("host", "user", "password_env"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value:
                raise ConfigError("Connection field {} must be non-empty".format(name))
        if not _is_int(self.port) or not 0 < self.port < 65536:
            raise ConfigError("Database port must be an integer between 1 and 65535")


@dataclass(frozen=True)
class MappingConfig:
    source_database: str
    target_database: str
    source_schema: Optional[str] = None
    target_schema: Optional[str] = None
    include: Tuple[str, ...] = ("*",)
    exclude: Tuple[str, ...] = ()
    table_name_case: str = "exact"
    id: str = "mapping-1"

    def __post_init__(self):
        _required_str(self.source_database, "source_database")
        _required_str(self.target_database, "target_database")
        _optional_str(self.source_schema, "source_schema")
        _optional_str(self.target_schema, "target_schema")
        _required_str(self.id, "mapping id")
        if not isinstance(self.include, tuple) or not self.include:
            raise ConfigError("Mapping include must contain at least one pattern")
        if not isinstance(self.exclude, tuple):
            raise ConfigError("Mapping exclude must be a list of patterns")
        for pattern in self.include + self.exclude:
            if not isinstance(pattern, str) or not pattern:
                raise ConfigError("Mapping patterns must be non-empty strings")
        if self.table_name_case not in TABLE_NAME_CASES:
            raise ConfigError(
                "table_name_case must be one of: {}".format(
                    ", ".join(TABLE_NAME_CASES)
                )
            )


@dataclass(frozen=True)
class CollectionConfig:
    concurrency: int = 4
    timeout_seconds: float = 300.0
    retries: int = 0
    retry_backoff_seconds: float = 0.5
    count_mode: str = "exact"
    include_views: bool = False

    def __post_init__(self):
        if not _is_int(self.concurrency) or not 1 <= self.concurrency <= 128:
            raise ConfigError("concurrency must be an integer between 1 and 128")
        if (
            not _is_number(self.timeout_seconds)
            or self.timeout_seconds <= 0
            or self.timeout_seconds > 86400
        ):
            raise ConfigError("timeout_seconds must be greater than 0 and at most 86400")
        if not _is_int(self.retries) or not 0 <= self.retries <= 10:
            raise ConfigError("retries must be an integer between 0 and 10")
        if not _is_number(self.retry_backoff_seconds) or self.retry_backoff_seconds < 0:
            raise ConfigError("retry_backoff_seconds must not be negative")
        if self.count_mode not in COUNT_MODES:
            raise ConfigError(
                "count_mode must be one of: {}".format(", ".join(COUNT_MODES))
            )
        if type(self.include_views) is not bool:
            raise ConfigError("include_views must be a boolean")


@dataclass(frozen=True)
class ResolvedMapping:
    id: str
    source_database: str
    source_schema: Optional[str]
    target_database: str
    target_schema: Optional[str]
    include: Tuple[str, ...]
    exclude: Tuple[str, ...]
    table_name_case: str


@dataclass(frozen=True)
class AppConfig:
    source: ConnectionConfig
    target: ConnectionConfig
    mappings: Tuple[MappingConfig, ...]
    collection: CollectionConfig = CollectionConfig()
    output_dir: str = "compare_results"

    def __post_init__(self):
        if not isinstance(self.mappings, tuple) or not self.mappings:
            raise ConfigError("At least one database mapping is required")
        _required_str(self.output_dir, "output_dir")
        ids = set()
        for mapping in self.mappings:
            if mapping.id in ids:
                raise ConfigError("Duplicate mapping id: {}".format(mapping.id))
            ids.add(mapping.id)


def _parse_connection(raw, where):
    raw = _require_mapping(raw, where)
    _check_keys(
        raw, {"type", "host", "port", "user", "password", "password_env"}, where
    )
    if "password" in raw:
        raise ConfigError(
            "{}.password is not supported; use password_env instead".format(where)
        )
    for field in ("type", "host", "user", "password_env"):
        if field not in raw:
            raise ConfigError("Missing required field {}.{}".format(where, field))
    db_type = raw["type"]
    if not isinstance(db_type, str):
        raise ConfigError("{}.type must be a string".format(where))
    db_type = db_type.lower()
    port = raw.get("port", DEFAULT_PORTS.get(db_type))
    return ConnectionConfig(
        type=db_type,
        host=raw["host"],
        port=port,
        user=raw["user"],
        password_env=raw["password_env"],
    )


def _parse_patterns(raw, field, where, required):
    value = raw.get(field)
    if value is None:
        if required:
            return ("*",)
        return ()
    if not isinstance(value, list):
        raise ConfigError("{}.{} must be a list".format(where, field))
    if required and not value:
        raise ConfigError("{}.{} must be a non-empty list".format(where, field))
    for pattern in value:
        if not isinstance(pattern, str) or not pattern:
            raise ConfigError(
                "{}.{} must contain non-empty strings".format(where, field)
            )
    return tuple(value)


def _parse_mapping(raw, index):
    where = "mappings[{}]".format(index)
    raw = _require_mapping(raw, where)
    _check_keys(
        raw,
        {
            "id",
            "source_database",
            "target_database",
            "source_schema",
            "target_schema",
            "include",
            "exclude",
            "table_name_case",
        },
        where,
    )
    for field in ("source_database", "target_database"):
        if field not in raw:
            raise ConfigError("Missing required field {}.{}".format(where, field))
    mapping_id = raw.get("id", "mapping-{}".format(index + 1))
    if not isinstance(mapping_id, str) or not mapping_id.strip():
        raise ConfigError("{}.id must be a non-empty string".format(where))
    mapping_id = mapping_id.strip()
    return MappingConfig(
        id=mapping_id,
        source_database=raw["source_database"],
        target_database=raw["target_database"],
        source_schema=raw.get("source_schema"),
        target_schema=raw.get("target_schema"),
        include=_parse_patterns(raw, "include", where, required=True),
        exclude=_parse_patterns(raw, "exclude", where, required=False),
        table_name_case=raw.get("table_name_case", "exact"),
    )


def _parse_collection(raw):
    where = "collection"
    if raw is None:
        return CollectionConfig()
    raw = _require_mapping(raw, where)
    allowed = {
        "concurrency",
        "timeout_seconds",
        "retries",
        "retry_backoff_seconds",
        "count_mode",
        "include_views",
    }
    _check_keys(raw, allowed, where)
    defaults = CollectionConfig()
    return CollectionConfig(
        concurrency=raw.get("concurrency", defaults.concurrency),
        timeout_seconds=raw.get("timeout_seconds", defaults.timeout_seconds),
        retries=raw.get("retries", defaults.retries),
        retry_backoff_seconds=raw.get(
            "retry_backoff_seconds", defaults.retry_backoff_seconds
        ),
        count_mode=raw.get("count_mode", defaults.count_mode),
        include_views=raw.get("include_views", defaults.include_views),
    )


def load_config(path):
    """Load and validate an application config from a JSON file."""
    path = Path(path)
    try:
        with path.open("r", encoding="utf-8") as handle:
            raw = json.load(handle)
    except OSError as exc:
        raise ConfigError("Cannot read config file {}: {}".format(path, exc))
    except json.JSONDecodeError as exc:
        raise ConfigError("Config file {} is not valid JSON: {}".format(path, exc))

    raw = _require_mapping(raw, "config")
    _check_keys(
        raw,
        {"source", "target", "mappings", "collection", "output_dir"},
        "config",
    )
    for field in ("source", "target", "mappings"):
        if field not in raw:
            raise ConfigError("Missing required config field: {}".format(field))
    if not isinstance(raw["mappings"], list) or not raw["mappings"]:
        raise ConfigError("mappings must be a non-empty list")
    output_dir = raw.get("output_dir", "compare_results")
    return AppConfig(
        source=_parse_connection(raw["source"], "source"),
        target=_parse_connection(raw["target"], "target"),
        mappings=tuple(
            _parse_mapping(item, index) for index, item in enumerate(raw["mappings"])
        ),
        collection=_parse_collection(raw.get("collection")),
        output_dir=output_dir,
    )


def resolve_password(connection, label, environ=None, allow_prompt=True):
    """Resolve a password from an environment variable, or prompt in a TTY."""
    environ = os.environ if environ is None else environ
    variable = connection.password_env
    if variable in environ:
        return environ[variable]

    interactive = (
        allow_prompt
        and hasattr(os, "isatty")
        and os.isatty(0)
        and os.isatty(2)
    )
    if interactive:
        try:
            password = getpass.getpass(
                "{} password ({}): ".format(label, variable)
            )
        except (EOFError, KeyboardInterrupt):
            raise ConfigError("Password input cancelled for {}".format(label))
        return password

    raise ConfigError(
        "Environment variable {} is not set and no interactive terminal is "
        "available for the {} password".format(variable, label)
    )


def override_config(config, **overrides):
    """Return a copy of config with explicitly supplied CLI overrides applied."""
    collection_changes: Dict[str, Any] = {}
    collection_map = {
        "concurrency": "concurrency",
        "timeout_seconds": "timeout_seconds",
        "retries": "retries",
        "retry_backoff_seconds": "retry_backoff_seconds",
        "count_mode": "count_mode",
        "include_views": "include_views",
    }
    for argument, field in collection_map.items():
        if overrides.get(argument) is not None:
            collection_changes[field] = overrides[argument]

    collection = (
        replace(config.collection, **collection_changes)
        if collection_changes
        else config.collection
    )
    output_dir = (
        overrides["output_dir"]
        if overrides.get("output_dir") is not None
        else config.output_dir
    )
    return replace(config, collection=collection, output_dir=output_dir)
