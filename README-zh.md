# compare_db

用于迁移或同步后核对两个数据库的表行数。支持 MySQL 协议与 PostgreSQL 协议的数据库，包括对应的 TDSQL 形态；既支持单库命令行快速比对，也支持通过 JSON 配置完成多库、多 schema 映射。

> 本工具只比较**对象清单和行数**，不比较行内容。行数一致不能证明数据内容完全一致。工具结果中的 `EXACT` 是精确行数，`ESTIMATE` 是估算行数，两者不会混淆。

## 主要改进

- 采集、快照、比较、报告分层，比较逻辑可以离线、单独测试。
- MySQL / PostgreSQL 使用独立适配器，正确引用标识符并区分 schema。
- 快照使用带版本、运行 ID 和完整性状态的 JSON，原子写入，不再使用 TSV。
- “目标表缺失”“源表缺失”“行数为 0”“统计失败”是不同状态；失败不会被伪装成差异或一致。
- 任一表或任一数据库采集失败时，快照会标记为不完整，**不会生成比较报告**，并返回非零退出码。
- 按表有界并发、查询超时、有限重试、单表错误隔离。
- 无差异时也生成报告；支持明确的退出码，可用于调度和 CI。
- PostgreSQL 只统计分区父表，避免把分区子表重复计数；默认排除视图和物化视图。
- 不再内置任何数据库地址、账号或密码。密码通过环境变量或终端交互输入获取。

## 环境与安装

- Python 3.8 及以上
- 按实际数据库安装驱动：MySQL / TDSQL MySQL 协议使用 `mysql-connector-python`，PostgreSQL / TDSQL PostgreSQL 协议使用 `psycopg2-binary`

```bash
python -m venv .venv
# Linux/macOS
source .venv/bin/activate
# Windows PowerShell
# .venv\Scripts\Activate.ps1

pip install -r requirements.txt
```

只使用一种数据库时可以只安装对应驱动。建议为采集创建只读账号，只授予元数据读取和待比较表的 `SELECT` 权限。

## 安全说明

旧版本源码、README 和预编译二进制中存在默认地址与密码，它们属于已经暴露的凭据，请先更换密码，必要时清理 Git 历史。仓库中的旧二进制已经删除；如需使用可执行文件，请用当前代码重新构建，不要提交包含敏感信息的构建产物。

当前版本只从 `password_env` 指定的环境变量读取密码；没有设置环境变量时，如果存在交互终端则提示输入。配置文件、命令行和快照中都不会保存密码。

Linux/macOS：

```bash
export SOURCE_DB_PASSWORD='...'
export TARGET_DB_PASSWORD='...'
```

Windows PowerShell：

```powershell
$env:SOURCE_DB_PASSWORD = "..."
$env:TARGET_DB_PASSWORD = "..."
```

## 快速开始：单库映射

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

- MySQL 的 database 即 schema，`--source-schema` / `--target-schema` 必须省略或等于对应 database。
- PostgreSQL 未指定 schema 时默认 `public`。
- `--include`、`--exclude` 可重复传入；`include` 默认为 `*`，`exclude` 优先级更高。匹配使用 Python `fnmatch` 风格的表名通配符。

## 多库 / 多 schema 映射：配置文件

复制 [config.example.json](config.example.json) 后修改：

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

配置文件中的 `source`、`target`、`mappings` 必填，`port` 可省略（MySQL 3306、PostgreSQL 5432）。`mappings` 中每一项表达一个源库（及 schema）到目标库（及 schema）的映射，`id` 可选但必须唯一。重复映射同一批表会产生重复结果，建议用 `include` / `exclude` 明确划分范围。

`--config` 不能和连接/映射参数混用，但以下参数可以覆盖配置文件：

- `--output-dir`
- `--concurrency`
- `--timeout-seconds`
- `--retries`
- `--retry-backoff-seconds`
- `--count-mode`
- `--include-views`

### 选项说明

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--source-type` / `--target-type` | 必填 | `mysql` 或 `postgresql` |
| `--source-host` / `--target-host` | 必填 | 数据库地址 |
| `--source-port` / `--target-port` | 3306 / 5432 | 数据库端口 |
| `--source-user` / `--target-user` | 必填 | 数据库用户 |
| `--source-password-env` / `--target-password-env` | 必填 | 密码所在环境变量名 |
| `--source-database` / `--target-database` | 必填（命令行模式） | 源库、目标库 |
| `--source-schema` / `--target-schema` | MySQL 无；PostgreSQL `public` | schema |
| `--include` / `--exclude` | `*` / 空 | 表名包含、排除通配符，仅命令行模式 |
| `--output-dir` | `compare_results` | 输出根目录 |
| `--concurrency` | `4` | 单侧最多同时统计的表数，范围 1–128 |
| `--timeout-seconds` | `300` | 连接和单条查询超时（秒） |
| `--retries` | `0` | 可重试错误的额外重试次数，范围 0–10 |
| `--retry-backoff-seconds` | `0.5` | 首次重试等待时间，之后指数退避 |
| `--count-mode` | `exact` | `exact` 精确统计；`estimate` 优先使用统计信息估算 |
| `--include-views` | 关闭 | 是否把视图、物化视图纳入比较 |
| `--log-level` | `INFO` | `DEBUG`、`INFO`、`WARNING`、`ERROR` |

### 表名大小写

默认 `table_name_case` 为 `exact`，按表名原样配对。对于 MySQL 到 PostgreSQL 等存在大小写差异的迁移，可设为 `insensitive`：`include` / `exclude` 匹配和源目标表名配对都会忽略大小写，并在报告中保留两边原始表名。如果同一侧有两个表在忽略大小写后冲突（如 `Orders` 和 `orders`），该映射会被拒绝，需要缩小映射范围或改回 `exact`。

## 输出与退出码

每次运行在输出根目录下创建一个独立子目录，不会覆盖或复用上一次的结果：

```text
compare_results/
  20261223T091500Z-ab12cd34/
    source_snapshot.json
    target_snapshot.json
    comparison_summary.csv
    comparison_summary.json
```

- 两个快照始终写入，包含每张表的状态、方法、耗时和错误；`complete` 为 `false` 表示采集不完整。
- 只有两侧快照都完整时才生成 `comparison_summary.csv` 和 `comparison_summary.json`。
- CSV 使用带 BOM 的 UTF-8，包含全部表（包括一致的表）并带有 `mapping_id`、两侧库/schema/表名、状态、行数、统计方法和最终结果；可以用 Excel 直接打开。
- JSON 摘要包含总数、差异数、各状态计数和 `consistent` 标志。

退出码：

| 退出码 | 含义 |
|---|---|
| `0` | 比较完成，所有表一致 |
| `1` | 比较完成，存在差异（包括表缺失、表多出、对象类型不一致、行数不一致） |
| `2` | 配置、连接、采集或比较过程出错，未生成有效比较结论 |

结果状态：

| 状态 | 含义 |
|---|---|
| `MATCH` | 对象类型和行数一致 |
| `COUNT_MISMATCH` | 对象类型一致，行数不同 |
| `MISSING_IN_TARGET` | 源端存在，目标端缺失 |
| `EXTRA_IN_TARGET` | 目标端存在，源端没有 |
| `OBJECT_TYPE_MISMATCH` | 同名对象类型不同（例如表与视图） |

## 统计模式与一致性

- **精确模式 `exact`**：执行 `SELECT COUNT(*)`，结果标为 `EXACT`，适合迁移验收。大表会进行全表扫描，请评估对源库、目标库的负载，并通过 `concurrency` 和 `timeout_seconds` 控制。
- **估算模式 `estimate`**：MySQL 读取 `information_schema.TABLES.TABLE_ROWS`，PostgreSQL 读取 `pg_class.reltuples`，结果标为 `ESTIMATE`。没有可用统计信息（例如 MySQL 返回 `NULL`，PostgreSQL 返回 `-1`）时会回退到精确统计并标为 `EXACT`。估算值可能明显偏离真实行数，只能用于快速巡检，不能作为验收依据。
- **时间点一致性**：源端和目标端是两个独立系统，无法天然获得跨库的同一快照。若迁移后仍有写入，先后采集期间的数据变化会产生误报。建议在停写或只读窗口执行；非停写场景请记录快照中的采集时间，并重复运行确认差异是否稳定。
- **超时与重试**：MySQL 使用驱动连接/读写超时参数，PostgreSQL 使用 `statement_timeout`。只重试连接中断类错误；查询超时、锁等待超时、权限错误和 SQL 错误不会自动重试，以免加重数据库负载。重试次数用尽仍失败的表会留在不完整快照中。

## 数据库兼容性说明

- **MySQL**：读取 `information_schema.TABLES` 中的 `BASE TABLE` 和 `VIEW`，统计时使用反引号转义并限定到具体数据库。连接走标准 MySQL 协议。
- **PostgreSQL 10+**：通过 `pg_class` / `pg_namespace` 查询对象，只统计分区父表和普通表，排除分区子表及继承子表；`COUNT(*)` 会包含父表下的分区数据。如果目标实例版本更早，需要先确认系统目录兼容性。
- **TDSQL**：按实际兼容协议选择 `mysql` 或 `postgresql`，不是根据产品名称选择。分布式实例经常通过代理访问，元数据可见性、估算值、超时设置和 `COUNT(*)` 的性能/一致性需要在实际实例上验证。当前不支持针对分片键做并行分片统计，也不直接连接后端分片。
- **其他异构数据库**：当前仅实现 MySQL 和 PostgreSQL 适配器。新增数据库时实现 `compare_db/adapters/base.py` 的接口即可复用采集、快照、比较和报告流程。

## 局限

- 只验证对象清单和行数，不验证内容、校验和、索引、约束或字符集。
- 暂不支持显式表重命名映射；源端与目标端表名必须能按 `table_name_case` 规则配对。
- 单个进程，表级并发；没有分布式调度。
- 不修改数据库，不创建临时表，不写入源库或目标库。

## 运行测试

测试只依赖 Python 标准库，使用内存适配器和模拟数据库驱动，不需要真实数据库：

```bash
python -m unittest discover -s tests -v
```

测试覆盖配置校验、MySQL/PostgreSQL 标识符引用和元数据映射、估算回退、重试与错误隔离、过滤、大小写冲突、缺失/多出/不一致状态、快照完整性、报告格式、退出码和密码环境变量。

## 打包（可选）

仓库不再提交预编译二进制。如需单文件可执行程序：

```bash
pip install pyinstaller
pyinstaller --onefile --name compare_db --collect-all mysql.connector --collect-all psycopg2 main.py
```

产物位于 `dist/`，已加入 `.gitignore`。Windows 和 Linux 需要分别在对应平台构建并做一次真实数据库冒烟测试。

## 与旧版不兼容的变更

- 命令行参数由下划线改为连字符，例如 `--source_host` → `--source-host`。
- 删除 `--source_databases`、`--target_databases`、`--file_map`、`--source_output_dir`、`--target_output_dir`，改由配置文件中的 `mappings` 统一表达。
- 删除 `--source_password` / `--target_password`，改用 `--*-password-env` 或配置文件中的 `password_env`。
- 输出从固定目录中的 TSV/CSV 改为每次运行独立的目录，报告文件名仍为 `comparison_summary.csv`，但列结构已扩展。
- 旧版二进制不能继续使用，请基于当前代码重新构建。
