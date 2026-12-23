# compare_db

Compare table row counts between two databases after a migration or synchronization. It supports MySQL-protocol databases and PostgreSQL-protocol databases, including the corresponding TDSQL variants. A single database mapping can be run from the command line; multi-database and multi-schema mappings use a JSON configuration file.

> This tool compares **object inventory and row counts only**, not row contents. Matching row counts do not prove that data content matches. Results distinguish `EXACT` counts from `ESTIMATE` values.

中文说明见 [README-zh.md](README-zh.md)。

## Key changes

- Collection, snapshots, comparison, and reporting are separate modules; comparison is pure and independently testable.
- MySQL and PostgreSQL adapters quote identifiers correctly and handle schemas according to each engine.
- Snapshots are versioned JSON files with a run ID and completeness state, written atomically instead of TSV.
- "Table missing in target", "table missing in source", "zero rows", and "count failed" are distinct states. A failure is never misreported as a difference or a match.
- If any table or database collection fails, the snapshot is incomplete, **no comparison report is written**, and the process returns a non-zero exit code.
- Bounded table-level concurrency, query timeouts, limited retries, and per-table error isolation.
- Reports are written even when everything matches; exit codes are suitable for schedulers and CI.
- PostgreSQL counts only partitioned parent tables, avoiding double-counting child partitions. Views and materialized views are excluded by default.
- No built-in database address, user, or password. Passwords come from environment variables or an interactive terminal prompt.

## Requirements and installation

- Python 3.8 or newer
- Install the driver for the database(s) you use: `mysql-connector-python` for MySQL / TDSQL MySQL protocol, `psycopg2-binary` for PostgreSQL / TDSQL PostgreSQL protocol.

```bash
python -m venv .venv
# Linux/macOS
source .venv/bin/activate
# Windows PowerShell
# .venv\Scripts\Activate.ps1

pip install -r requirements.txt
```

Use a read-only account with metadata access and `SELECT` on the tables being compared.

## Security notice

Previous versions committed default hosts, users, and passwords in source, documentation, and prebuilt binaries. Treat those credentials as exposed: rotate them first and rewrite Git history if needed. The old tracked binaries have been removed. Build fresh binaries from the current code and never commit sensitive build artifacts.

Passwords are resolved only from the environment variable named by `password_env` / `--*-password-env`. If it is not set and both stdin and stderr are terminals, the tool prompts interactively. Passwords are never written to configs, command lines, snapshots, or reports.

```bash
# Linux/macOS
export SOURCE_DB_PASSWORD='...'
export TARGET_DB_PASSWORD='...'
```

```powershell
# Windows PowerShell
$env:SOURCE_DB_PASSWORD = "..."
$env:TARGET_DB_PASSWORD = "..."
```

## Quick start: single mapping from the CLI

```bash
python main.py \
  --source-type mysql \
  --source-host 192.0.2.10 --source-port 3306 \
  --source-user compare_reader --source-password-env SOURCE_DB_PASSWORD \
  --source-database orders \
  --target-type postgresql \
  --target-host 192.0.2.20 --target-port 5432 \
  --target-user compare_reader --target-password-env TARGET_DB_PASSWORD \
  --target-database orders --target-schema public \
  --include 'orders_*' --exclude '*_tmp' \
  --output-dir compare_results
```

- For MySQL, the database is the schema; `--source-schema` / `--target-schema` must be omitted or equal to the database name.
- PostgreSQL defaults to the `public` schema when no schema is given.
- `--include` and `--exclude` may be repeated. The default include pattern is `*`; exclude wins over include. Patterns use Python `fnmatch`-style table-name wildcards.

## Configuration file for multiple mappings

Copy [config.example.json](config.example.json) and edit it:

```json
{
  "source": {
    "type": "mysql",
    "host": "source-db.internal",
    "port": 3306,
    "user": "compare_reader",
    "password_env": "SOURCE_DB_PASSWORD"
  },
  "target": {
    "type": "postgresql",
    "host": "target-db.internal",
    "port": 5432,
    "user": "compare_reader",
    "password_env": "TARGET_DB_PASSWORD"
  },
  "mappings": [
    {
      "id": "orders",
      "source_database": "orders",
      "target_database": "orders",
      "target_schema": "public",
      "include": ["*"],
      "exclude": ["*_tmp"],
      "table_name_case": "exact"
    }
  ],
  "collection": {
    "concurrency": 4,
    "timeout_seconds": 300,
    "retries": 0,
    "retry_backoff_seconds": 0.5,
    "count_mode": "exact",
    "include_views": false
  },
  "output_dir": "compare_results"
}
```

```bash
python main.py --config config.example.json
```

`source`, `target`, and `mappings` are required. `port` defaults to 3306 for MySQL and 5432 for PostgreSQL. Each mapping describes one source database/schema to target database/schema pair. `id` is optional but must be unique if supplied. Mapping the same tables twice produces duplicate report rows, so use `include` / `exclude` to keep mappings disjoint.

`--config` cannot be combined with connection or mapping flags, but the following options override config file values:

- `--output-dir`
- `--concurrency`
- `--timeout-seconds`
- `--retries`
- `--retry-backoff-seconds`
- `--count-mode`
- `--include-views`

### Options

| Option | Default | Meaning |
|---|---|---|
| `--source-type` / `--target-type` | required | `mysql` or `postgresql` |
| `--source-host` / `--target-host` | required | Database host |
| `--source-port` / `--target-port` | 3306 / 5432 | Database port |
| `--source-user` / `--target-user` | required | Database user |
| `--source-password-env` / `--target-password-env` | required | Name of the environment variable holding the password |
| `--source-database` / `--target-database` | required in CLI mode | Database names |
| `--source-schema` / `--target-schema` | none for MySQL; `public` for PostgreSQL | Schema |
| `--include` / `--exclude` | `*` / empty | Table-name patterns, CLI mode only |
| `--output-dir` | `compare_results` | Root directory for artifacts |
| `--concurrency` | `4` | Maximum tables counted in parallel per side (1–128) |
| `--timeout-seconds` | `300` | Connection and single-query timeout in seconds |
| `--retries` | `0` | Extra attempts for retryable errors (0–10) |
| `--retry-backoff-seconds` | `0.5` | First retry delay, then exponential backoff |
| `--count-mode` | `exact` | `exact` or `estimate` |
| `--include-views` | off | Include views and materialized views |
| `--log-level` | `INFO` | `DEBUG`, `INFO`, `WARNING`, or `ERROR` |

### Table name case

`table_name_case` defaults to `exact`, matching table names literally. For migrations between databases with different case conventions, set it to `insensitive`: include/exclude patterns and source/target matching become case-insensitive while reports keep the original names. If two tables on the same side collide after case folding (for example `Orders` and `orders`), that mapping is rejected; narrow the mapping or use `exact`.

## Output and exit codes

Each run creates its own directory under the output root, so previous artifacts are never reused or overwritten:

```text
compare_results/
  20261223T091500Z-ab12cd34/
    source_snapshot.json
    target_snapshot.json
    comparison_summary.csv
    comparison_summary.json
```

- Both snapshots are always saved. They contain each table's status, method, duration, and error. `complete: false` means collection was incomplete.
- The CSV and JSON summaries are written only when both snapshots are complete.
- The CSV is UTF-8 with a BOM so Excel opens non-ASCII names correctly. It contains every table, including matches, with `mapping_id`, both sides' database/schema/table names, statuses, row counts, methods, and the final result.
- The JSON summary contains totals, difference count, per-status counts, and a `consistent` flag.

Exit codes:

| Code | Meaning |
|---|---|
| `0` | Comparison completed; every table matches |
| `1` | Comparison completed; differences exist (missing/extra tables, object type mismatch, or count mismatch) |
| `2` | Configuration, connection, collection, or comparison error; no valid comparison conclusion |

Result statuses:

| Status | Meaning |
|---|---|
| `MATCH` | Object type and row count match |
| `COUNT_MISMATCH` | Object type matches, row counts differ |
| `MISSING_IN_TARGET` | Source table has no target counterpart |
| `EXTRA_IN_TARGET` | Target table has no source counterpart |
| `OBJECT_TYPE_MISMATCH` | Same-name objects have different types (for example table vs view) |

## Count modes and consistency

- **Exact mode (`exact`)**: runs `SELECT COUNT(*)` and labels the result `EXACT`. This is the appropriate mode for migration acceptance. Large tables are fully scanned, so control load with `concurrency` and `timeout_seconds`.
- **Estimate mode (`estimate`)**: reads `information_schema.TABLES.TABLE_ROWS` on MySQL and `pg_class.reltuples` on PostgreSQL, labeled `ESTIMATE`. When no usable statistics exist (MySQL `NULL`, PostgreSQL `-1`), it falls back to an exact count labeled `EXACT`. Estimates can be far off and are suitable only for quick triage.
- **Point-in-time consistency**: source and target are independent systems, so there is no cross-database snapshot. If writes continue after migration, data changes between the two collections can cause false differences. Run during a quiesced or read-only window; otherwise use the snapshot timestamps and rerun to see whether differences are stable.
- **Timeouts and retries**: MySQL uses driver connect/read/write timeouts; PostgreSQL uses `statement_timeout`. Only connection-loss errors are retried. Query timeouts, lock timeouts, permission errors, and SQL errors are not retried automatically, because retrying them only increases database load. Tables still failing after retries stay in the incomplete snapshot.

## Database notes

- **MySQL**: reads `BASE TABLE` and `VIEW` objects from `information_schema.TABLES`, quotes identifiers with backticks, and fully qualifies the database. Uses the standard MySQL protocol.
- **PostgreSQL 10+**: queries `pg_class` / `pg_namespace`, counts regular tables and partitioned parents, and excludes partition children and inheritance children. `COUNT(*)` on a partitioned parent includes its partitions. Older versions need system catalog verification before use.
- **TDSQL**: choose `mysql` or `postgresql` according to the actual compatibility protocol, not the product name. Distributed instances are often accessed through a proxy; metadata visibility, estimates, timeouts, and `COUNT(*)` performance/consistency must be verified on the real instance. There is no shard-parallel counting and no direct connection to backend shards.
- **Other heterogeneous databases**: only MySQL and PostgreSQL adapters exist today. Add an adapter implementing `compare_db/adapters/base.py` to reuse collection, snapshots, comparison, and reporting.

## Limitations

- No content, checksum, index, constraint, or character-set verification.
- No explicit per-table rename map; complex renamed tables cannot currently be paired automatically.
- One process with table-level concurrency; no distributed scheduling.
- The tool never modifies databases, creates temporary tables, or writes to source/target systems.

## Tests

Tests use only the Python standard library and in-memory adapters / simulated DB-API drivers; no live database is required.

```bash
python -m unittest discover -s tests -v
```

Coverage includes config validation, MySQL/PostgreSQL identifier quoting and metadata mapping, estimate fallback, retries and error isolation, filters, case collisions, missing/extra/mismatch states, snapshot integrity, report formats, exit codes, and password environment variables.

## Packaging (optional)

Prebuilt binaries are no longer tracked. To build a single-file executable:

```bash
pip install pyinstaller
pyinstaller --onefile --name compare_db --collect-all mysql.connector --collect-all psycopg2 main.py
```

Artifacts go to `dist/`, which is ignored. Build separately on Windows and Linux and run a smoke test against real databases. Existing old binaries must not be used.

## Breaking changes from the old version

- CLI flags now use hyphens, for example `--source_host` became `--source-host`.
- `--source_databases`, `--target_databases`, `--file_map`, `--source_output_dir`, and `--target_output_dir` were removed; use `mappings` in the config file.
- `--source_password` / `--target_password` were removed; use `--*-password-env` or `password_env`.
- Output moved from fixed TSV/CSV paths to per-run directories. The report is still named `comparison_summary.csv`, but its columns have changed.
- Old binaries are obsolete and must be rebuilt from the current code.
