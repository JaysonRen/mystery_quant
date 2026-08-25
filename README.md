# mystery_quant

面向 A 股量化研究的数据采集项目。当前实现只负责把供应商返回的股票接口 raw 数据写入 DuckDB，并保留最小同步审计；因子计算、策略、回测、通知和常驻调度不在当前范围。

## 当前范围

数据库只包含以下股票 raw 表和三张 meta 审计表：

| 层 | 表 | 说明 |
| --- | --- | --- |
| raw | `stock_basic` | `snapshot_date=20260821` 的一次股票基础信息快照 |
| raw | `stock_daily` | 日线源数据 |
| raw | `stock_daily_basic` | 每日基本指标源数据 |
| raw | `stock_adj_factor` | 每日复权因子源数据 |
| raw | `stock_st` | 每日 ST 源数据 |
| raw | `stock_suspend` | 每日停复牌源数据 |
| raw | `stock_limit` | 每日涨跌停价格源数据 |
| raw | `stock_factor_pro` | 每日技术因子源数据 |
| meta | `sync_run` | 接口运行状态和计数 |
| meta | `sync_checkpoint` | 数据集和日期范围断点 |
| meta | `dataset_partition_observation` | 每个接口分区的返回观测 |

raw 表只保留接口显式请求的源字段和组成主键所需的键。股票 raw 表的主键至少包含 `ts_code` 与日期字段，`stock_suspend` 另含 `suspend_type`。非键源字段允许 `NULL`，不填充默认值，不写本地审计列，不过滤 BSE、ST 或其他供应商返回行。

## 历史回补

`sync-daily-all` 是 raw-only 历史同步入口，默认同步 `20160101` 至 `20260821`，也支持显式覆盖日期范围：

```text
uv run --no-sync mystery-quant data sync-daily-all
uv run --no-sync mystery-quant data sync-daily-all --start-date 20160101 --end-date 20260821
uv run --no-sync mystery-quant data sync-daily-all --request-interval 0.75
```

同步默认按 `(dataset, scope='all')` 从 `meta.sync_checkpoint` 续跑：完成日期从下一自然日开始，中途失败从 `last_success_cursor` 继续，已完成日期不重复请求。`rebuild-raw --validate-only` 可先完成真实临时库验收而不替换活动库，`--resume-path` 用于显式续跑已批准的临时重建文件；无论自动路径还是显式路径失败，临时数据库、WAL 和锁文件都会清理。

同步器按自然日请求各接口。空响应、空字段和覆盖不完整只记录观测，不阻断运行；接口没有数据的日期不生成伪造行，并记录该接口首次取得非空数据的日期。接口明确失败、重试耗尽、响应类型错误、分页协议失败或返回行无法组成主键时，当前接口运行失败。完整页继续请求，只有明确允许短页终止的端点才能结束；供应商忽略游标导致重复页时记录 `pagination_failure`。每次供应商调用（包括空响应、异常和重试）都执行请求间隔，HTTP 请求期间不持有 DuckDB 连接或写锁。分页已成功写入的页会保留，后续页失败会同时记录失败运行。

`stock_basic` 不伪造历史状态，只在 `20260821` 请求一次并写入 `raw.stock_basic`。其他日期型接口从可请求的最早日期开始，直到结束日期。

## Readiness

```text
uv run --no-sync mystery-quant data check-readiness
```

readiness 只把 `meta.sync_run` 中明确失败的接口运行列为错误。空响应、空字段、没有业务行、没有执行记录或尚未达到完整覆盖范围只作为提示，不能使命令失败。

## 数据库安全

正式重建前必须为现有 `data/market.duckdb` 创建独立并校验过的备份。在临时 DuckDB 中创建全新 raw-only schema，不迁移旧 core 表、旧业务行、派生字段或旧质量审计。临时库必须完成同步、`CHECKPOINT`、连接关闭以及 schema/WAL 校验，之后才在活动库单写锁下替换主文件并同步处理 `.wal`；没有活动库时直接安装临时库。离线 fake SDK、临时库和 schema/主键校验全部通过后，才允许执行真实供应商回补；任一接口失败时保留旧活动库不变，失败临时产物全部清理，全部校验通过后才原子替换。

## 配置与开发

- 非敏感配置：`config/settings.yaml`
- 真实密钥：根目录 `.env`，不写入代码、配置、日志或测试
- 密钥模板：`.env.example`
- 依赖管理：`uv`

```text
uv sync --extra dev
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy src
uv run --no-sync pytest
```

规范以根目录 `AGENTS.md`、`ai员工python编码规范.md` 和 `mystery_quant-项目结构规划.md` 为准；`docs/` 中保留同步副本和验收说明。
