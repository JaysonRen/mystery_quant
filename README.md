# mystery_quant

面向 A 股量化研究的个人平台。目标日流程为：数据库拉取 -> CSV 数据集 -> 模型训练或预测 -> 交易策略 -> 回测。根级 `run` 已接入数据库、数据集和模型阶段；交易策略与回测暂缓。

此前第三阶段多因子共振开发计划已失败并归档，经验记录见 `docs/archive/multi-factor-resonance-failure-lessons.md`。

## 平台入口

`mystery-quant run` 是每日一次性入口，由 Windows 任务计划或 cron 在供应商当日数据发布后调用，不是常驻调度器：

```text
uv run --no-sync mystery-quant run
uv run --no-sync mystery-quant run --request-interval 0.75
uv run --no-sync mystery-quant run --no-preflight
```

活动库不存在，或 raw-only schema 合法但没有 raw 行、成功分区观测和可恢复 checkpoint 时，入口从配置起始日全量同步至北京时间数据可用日，在临时 DuckDB 校验后原子安装。交易日当天严格晚于 `20:00:00` 才使用当天，20 点前使用上一交易日；周末或节假日使用最近交易日。已有可复用状态时，只检查该范围内的交易日历和分区观测并补缺失分区。schema 不兼容时非破坏性失败，不自动覆盖活动库。

数据库阶段成功后，平台按 revision 4 合同构建 CSV；`history.csv` 逐行排除未知标签并保留同日其余可训练行。目标日等于运行日时只加载兼容权重预测，否则执行普通训练或按相同指纹跳过。平台不会自动运行受控优化。任一阶段失败都会停止后续阶段并保留已有正式产物。当前正式 CSV 和模型仍是 revision 3，必须另行授权重建与训练后才能恢复模型阶段。

## 当前范围

数据库只包含以下股票 raw 表和三张 meta 审计表：

| 层 | 表 | 说明 |
| --- | --- | --- |
| raw | `stock_basic` | 北京时间数据可用日的一次股票基础信息快照 |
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

raw 表只保留接口显式请求的源字段和组成主键所需的键。股票 raw 表的主键至少包含 `ts_code` 与日期字段，`stock_suspend` 另含 `suspend_type`。非键源字段允许 `NULL`，不填充默认值，不写本地审计列；只保留 `00/30*.SZ` 与 `60/68*.SH`，ST、暂停上市和已退市历史保留，B 股、北交所、新三板及其他证券排除。

## 独立数据命令

`sync-daily-all` 是保留兼容的 raw-only 增量同步入口，按 SSE 交易日补齐从配置起始日至北京时间数据可用日的缺失分区：

```text
uv run --no-sync mystery-quant data sync-daily-all
uv run --no-sync mystery-quant data sync-daily-all --request-interval 0.75
```

同步默认按 `(dataset, scope='all')` 从 `meta.sync_checkpoint` 续跑：完成日期从下一自然日开始，中途失败从 `last_success_cursor` 继续，已完成日期不重复请求。`rebuild-raw --validate-only` 可先完成真实临时库验收而不替换活动库，`--resume-path` 用于显式续跑已批准的临时重建文件；历史分页失败且临时 schema/checkpoint 安全时保留临时库并输出恢复路径，配置、初始化、非法 schema 或无法安全 checkpoint 的失败才清理临时文件和 sidecar。

同步器按自然日请求各接口。空响应、空字段和覆盖不完整只记录观测，推进 checkpoint，不阻断运行；接口没有数据的日期不生成伪造行，并记录该接口首次取得非空数据的日期。无法组成主键的行丢弃且不伪造键，其余合法行照常写入。接口明确失败且重试耗尽、响应类型错误或分页协议无法继续时，记录当前请求失败并保留已写入分页，然后继续后续日期或后续接口，避免在同一节点死循环。完整页继续请求，只有明确允许短页终止的端点才能结束；供应商忽略游标导致重复页时记录 `pagination_failure`。每次供应商调用（包括空响应、异常和重试）都执行请求间隔，HTTP 请求期间不持有 DuckDB 连接或写锁。

`stock_basic` 不伪造历史状态，只在解析后的数据可用日请求一次并写入 `raw.stock_basic`。其他日期型接口从可请求的最早日期开始，直到同一目标日；显式结束日期优先于自动时间判断。

## Readiness

```text
uv run --no-sync mystery-quant data check-readiness
```

readiness 只把 `meta.sync_run` 中明确失败的接口运行列为错误。空响应、空字段、没有业务行、没有执行记录或尚未达到完整覆盖范围只作为提示，不能使命令失败。

## 数据库安全

正式重建前必须为现有 `data/market.duckdb` 创建独立并校验过的备份。在临时 DuckDB 中创建全新 raw-only schema，不迁移旧 core 表、旧业务行、派生字段或旧质量审计。临时库必须完成同步、`CHECKPOINT`、连接关闭以及 schema/WAL 校验，之后才在活动库单写锁下替换主文件并同步处理 `.wal`；没有活动库时直接安装临时库。离线 fake SDK、临时库和 schema/主键校验全部通过后，才允许执行真实供应商回补；任一接口失败时保留旧活动库不变，可安全恢复的临时库按 checkpoint 保留，其余失败产物清理，全部校验通过后才原子替换。

备份默认写入用户目录下的 `mystery_quant_backups`，也可通过根目录 `.env` 的 `MQ_BACKUP_DIR` 指向项目外的绝对路径。`data/` 只保留活动库，不保存备份副本、报告或运行日志。每次成功备份后自动执行保留策略，最多保留 7 份 daily 和 3 份 monthly；manifest 中只记录文件大小、SHA-256 和时间，不记录密钥或请求信息。

## 第二阶段：数据集与模型

旧 `limit_up_v1/v2`、审计、研究、数据集、权重和预测产物已经永久删除，不再提供旧 CLI。实验过程、失败原因和关键指标固化在 `docs/archive/limit-up-experiment-history.md`。

新链路使用 revision 4 固定 64 个 `t` 日特征、四级 LambdaRank 标签和受控 LightGBM 配方注册表。默认 `target_aligned_label_only` 配方先只调整标签效用并禁用新增一字板特征；`model train --optimize` 先做一字板增量消融，再展开有限参数搜索，总计顺序比较 12 个配方。候选只有同时满足时间折、配对 bootstrap、非劣和板块/不可交易封板约束才原子晋级。收盘输出 Top50 候选，未来取得真实 `t+1` 开盘数据后再按 3% 上限、停牌和可成交性门控至最多 Top10；当前不实现实时开盘门控或回测。完整合同见 `docs/platform-dataset-model-development-plan.md`。

```text
uv run --no-sync mystery-quant dataset build
uv run --no-sync mystery-quant model train
uv run --no-sync mystery-quant model train --optimize --progress
uv run --no-sync mystery-quant model predict
```

## 配置与开发

- 非敏感配置：`config/settings.yaml`
- 真实密钥：根目录 `.env`，不写入代码、配置、日志或测试
- 密钥模板：`.env.example`
- 项目外备份目录：`.env` 中的 `MQ_BACKUP_DIR`
- 数据集输出目录：`config/settings.yaml` 中的 `dataset_output_dir`
- 模型与预测输出目录：`config/settings.yaml` 中的 `model_output_dir`、`prediction_output_dir`
- 依赖管理：`uv`

```text
uv sync --extra dev
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy src
uv run --no-sync pytest
```

规范以根目录 `AGENTS.md`、`docs/coding-standard.md` 和 `docs/architecture.md` 为准；`docs/data-layer-acceptance.md` 是 raw 数据层验收口径。Git 提交说明使用中文。
