"""Command-line interface."""

import argparse
import logging
import sys

from . import __version__
from .adapters import create_adapter
from .config import (
    AppConfig,
    CollectionConfig,
    ConnectionConfig,
    DEFAULT_PORTS,
    MappingConfig,
    SUPPORTED_DATABASE_TYPES,
    load_config,
    override_config,
    resolve_password,
)
from .errors import CompareError, ConfigError
from .runner import EXIT_ERROR, run_comparison

logger = logging.getLogger(__name__)

_CONNECTION_ARGUMENTS = (
    "source_type",
    "source_host",
    "source_port",
    "source_user",
    "source_password_env",
    "source_database",
    "source_schema",
    "target_type",
    "target_host",
    "target_port",
    "target_user",
    "target_password_env",
    "target_database",
    "target_schema",
    "include",
    "exclude",
)


def build_parser():
    parser = argparse.ArgumentParser(
        prog="compare_db",
        description=(
            "Compare table row counts between a source and a target database. "
            "Use --config for multi-database mappings, or the connection flags "
            "for a single mapping."
        ),
    )
    parser.add_argument("--version", action="version", version="%(prog)s " + __version__)
    parser.add_argument(
        "--config",
        help="Path to a JSON configuration file. Connection flags cannot be combined with it.",
    )
    parser.add_argument("--log-level", choices=("DEBUG", "INFO", "WARNING", "ERROR"), default="INFO")

    parser.add_argument("--source-type", choices=SUPPORTED_DATABASE_TYPES)
    parser.add_argument("--source-host")
    parser.add_argument("--source-port", type=int)
    parser.add_argument("--source-user")
    parser.add_argument("--source-password-env", metavar="VARIABLE")
    parser.add_argument("--source-database")
    parser.add_argument("--source-schema")

    parser.add_argument("--target-type", choices=SUPPORTED_DATABASE_TYPES)
    parser.add_argument("--target-host")
    parser.add_argument("--target-port", type=int)
    parser.add_argument("--target-user")
    parser.add_argument("--target-password-env", metavar="VARIABLE")
    parser.add_argument("--target-database")
    parser.add_argument("--target-schema")

    parser.add_argument("--include", action="append", metavar="GLOB", help="Include pattern; repeatable for CLI mode.")
    parser.add_argument("--exclude", action="append", metavar="GLOB", help="Exclude pattern; repeatable for CLI mode.")

    parser.add_argument("--output-dir", help="Directory where per-run artifact directories are created.")
    parser.add_argument("--concurrency", type=int, help="Maximum parallel table counts per side.")
    parser.add_argument("--timeout-seconds", type=float, dest="timeout_seconds")
    parser.add_argument("--retries", type=int)
    parser.add_argument("--retry-backoff-seconds", type=float, dest="retry_backoff_seconds")
    parser.add_argument("--count-mode", choices=("exact", "estimate"))
    parser.add_argument(
        "--include-views",
        action="store_true",
        default=None,
        help="Include views and materialized views (default: base tables only).",
    )
    return parser


def _required(args, attribute, flag):
    value = getattr(args, attribute)
    label = "--" + flag
    if value is None or value == "":
        raise ConfigError("Missing required option: {}".format(label))
    return value


def _connection_from_cli(args, prefix):
    db_type = _required(args, prefix + "_type", prefix + "-type").lower()
    port = getattr(args, prefix + "_port")
    if port is None:
        port = DEFAULT_PORTS[db_type]
    return ConnectionConfig(
        type=db_type,
        host=_required(args, prefix + "_host", prefix + "-host"),
        port=port,
        user=_required(args, prefix + "_user", prefix + "-user"),
        password_env=_required(
            args, prefix + "_password_env", prefix + "-password-env"
        ),
    )


def _collection_from_args(args):
    defaults = CollectionConfig()
    return CollectionConfig(
        concurrency=(
            defaults.concurrency if args.concurrency is None else args.concurrency
        ),
        timeout_seconds=(
            defaults.timeout_seconds
            if args.timeout_seconds is None
            else args.timeout_seconds
        ),
        retries=defaults.retries if args.retries is None else args.retries,
        retry_backoff_seconds=(
            defaults.retry_backoff_seconds
            if args.retry_backoff_seconds is None
            else args.retry_backoff_seconds
        ),
        count_mode=defaults.count_mode if args.count_mode is None else args.count_mode,
        include_views=(
            defaults.include_views
            if args.include_views is None
            else args.include_views
        ),
    )


def _cli_config(args):
    mapping = MappingConfig(
        id="cli",
        source_database=_required(args, "source_database", "source-database"),
        target_database=_required(args, "target_database", "target-database"),
        source_schema=args.source_schema,
        target_schema=args.target_schema,
        include=tuple(args.include) if args.include else ("*",),
        exclude=tuple(args.exclude) if args.exclude else (),
    )
    return AppConfig(
        source=_connection_from_cli(args, "source"),
        target=_connection_from_cli(args, "target"),
        mappings=(mapping,),
        collection=_collection_from_args(args),
        output_dir=args.output_dir if args.output_dir is not None else "compare_results",
    )


def build_config(args):
    if args.config:
        conflicting = [
            "--" + name.replace("_", "-")
            for name in _CONNECTION_ARGUMENTS
            if getattr(args, name) is not None
        ]
        if conflicting:
            raise ConfigError(
                "These options cannot be combined with --config: {}".format(
                    ", ".join(conflicting)
                )
            )
        config = load_config(args.config)
        return override_config(
            config,
            output_dir=args.output_dir,
            concurrency=args.concurrency,
            timeout_seconds=args.timeout_seconds,
            retries=args.retries,
            retry_backoff_seconds=args.retry_backoff_seconds,
            count_mode=args.count_mode,
            include_views=args.include_views,
        )
    return _cli_config(args)


def _configure_logging(level_name):
    logging.basicConfig(
        level=getattr(logging, level_name),
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stderr,
        force=True,
    )


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(args.log_level)
    try:
        config = build_config(args)
        source_password = resolve_password(config.source, "source")
        target_password = resolve_password(config.target, "target")
        source_adapter = create_adapter(config.source, source_password)
        target_adapter = create_adapter(config.target, target_password)
        result = run_comparison(config, source_adapter, target_adapter)
        return result.exit_code
    except ConfigError as exc:
        logger.error("Configuration error: %s", exc)
        return EXIT_ERROR
    except CompareError as exc:
        logger.error("%s", exc)
        return EXIT_ERROR
    except KeyboardInterrupt:
        logger.error("Interrupted")
        return 130
    except Exception:
        logger.exception("Unexpected failure")
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
