# mystery_quant

面向 A 股量化研究的个人数据采集项目。当前实现只负责把供应商返回的股票接口 raw 数据写入 DuckDB，并保留最小同步审计；因子计算、策略、回测、通知和常驻调度不在当前范围。空响应、空字段和覆盖不完整按正常观测处理并继续前进，不为完整性叠加额外闸门。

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

raw 表只保留接口显式请求的源字段和组成主键所需的键。股票 raw 表的主键至少包含 `ts_code` 与日期字段，`stock_suspend` 另含 `suspend_type`。非键源字段允许 `NULL`，不填充默认值，不写本地审计列；只保留 `00/30*.SZ` 与 `60/68*.SH`，ST、暂停上市和已退市历史保留，B 股、北交所、新三板及其他证券排除。

## 历史回补

`sync-daily-all` 是 raw-only 历史同步入口，默认同步 `20160101` 至 `20260821`，也支持显式覆盖日期范围：

```text
uv run --no-sync mystery-quant data sync-daily-all
uv run --no-sync mystery-quant data sync-daily-all --start-date 20160101 --end-date 20260821
uv run --no-sync mystery-quant data sync-daily-all --request-interval 0.75
```

同步默认按 `(dataset, scope='all')` 从 `meta.sync_checkpoint` 续跑：完成日期从下一自然日开始，中途失败从 `last_success_cursor` 继续，已完成日期不重复请求。`rebuild-raw --validate-only` 可先完成真实临时库验收而不替换活动库，`--resume-path` 用于显式续跑已批准的临时重建文件；无论自动路径还是显式路径失败，临时数据库、WAL 和锁文件都会清理。

同步器按自然日请求各接口。空响应、空字段和覆盖不完整只记录观测，推进 checkpoint，不阻断运行；接口没有数据的日期不生成伪造行，并记录该接口首次取得非空数据的日期。无法组成主键的行丢弃且不伪造键，其余合法行照常写入。接口明确失败且重试耗尽、响应类型错误或分页协议无法继续时，记录当前请求失败并保留已写入分页，然后继续后续日期或后续接口，避免在同一节点死循环。完整页继续请求，只有明确允许短页终止的端点才能结束；供应商忽略游标导致重复页时记录 `pagination_failure`。每次供应商调用（包括空响应、异常和重试）都执行请求间隔，HTTP 请求期间不持有 DuckDB 连接或写锁。

`stock_basic` 不伪造历史状态，只在 `20260821` 请求一次并写入 `raw.stock_basic`。其他日期型接口从可请求的最早日期开始，直到结束日期。

## Readiness

```text
uv run --no-sync mystery-quant data check-readiness
```

readiness 只把 `meta.sync_run` 中明确失败的接口运行列为错误。空响应、空字段、没有业务行、没有执行记录或尚未达到完整覆盖范围只作为提示，不能使命令失败。

## 数据库安全

正式重建前必须为现有 `data/market.duckdb` 创建独立并校验过的备份。在临时 DuckDB 中创建全新 raw-only schema，不迁移旧 core 表、旧业务行、派生字段或旧质量审计。临时库必须完成同步、`CHECKPOINT`、连接关闭以及 schema/WAL 校验，之后才在活动库单写锁下替换主文件并同步处理 `.wal`；没有活动库时直接安装临时库。离线 fake SDK、临时库和 schema/主键校验全部通过后，才允许执行真实供应商回补；任一接口失败时保留旧活动库不变，失败临时产物全部清理，全部校验通过后才原子替换。

备份默认写入用户目录下的 `mystery_quant_backups`，也可通过根目录 `.env` 的 `MQ_BACKUP_DIR` 指向项目外的绝对路径。`data/` 只保留活动库，不保存备份副本、报告或运行日志。每次成功备份后自动执行保留策略，最多保留 7 份 daily 和 3 份 monthly；manifest 中只记录文件大小、SHA-256 和时间，不记录密钥或请求信息。

## `limit_up_v1` 费后收益数据集

`limit_up_v1` 从 raw 表只读生成全市场宽表 CSV，不写回数据库。每个信号日保留有日线的主板、创业板和科创板非 ST 股票；主标签表示 `t+1` 开盘买入、`t+4` 开盘卖出后的严格可成交费后收益是否至少 5%，次日有效涨停只作辅助诊断。最新交易日使用同一套 202 个模型特征并保留空标签，供全市场 Top10 模型使用。

```text
uv run --no-sync mystery-quant dataset build
```

输出固定为 `outputs/datasets/limit_up_v1/history_dataset.csv` 和 `daily.csv`，且不会提交到 Git。统一入口以日线日期检查历史缺口，最新日期不进入 history；新增数据库交易日后，上一最新日取得标签并追加到 history，新的最新日覆盖 daily。非关键特征表缺日只提示，缺失特征保留为空。完整数据、特征和验收契约见 `docs/limit-up-dataset-development-plan.md`。

## `limit_up_v1` 费后收益模型

LightGBM 读取历史 CSV 的 `t` 日特征，预测 `t+1` 买入、`t+4` 卖出后费后收益至少 5% 的概率，并保留 Top10 供人工复查。训练按时间拆分为早停、阈值校准和最终测试；校准期以配置本金、最多同时 3 支和资金冻结模拟选择 0-3 支的行动阈值。新权重必须在最终测试组合结果上优于当前模型才会覆盖。

```text
uv run --no-sync mystery-quant model train --quick
uv run --no-sync mystery-quant model train
uv run --no-sync mystery-quant model train --weekly
uv run --no-sync mystery-quant model train --full
uv run --no-sync mystery-quant model predict
```

权重写入 `outputs/models/limit_up_v1/`，预测写入 `outputs/predictions/limit_up_v1/`，均不提交到 Git。`--quick` 只验证训练管道，不覆盖正式 `model.txt`。`--full` 在低内存机器上分批读取全量训练行。训练按本机 RAM/CPU 自动选择档位。说明见 `docs/limit-up-model.md` 和 `docs/limit-up-full-train.md`。

## `limit_up_v2` 次日有效涨停 Top10

v2 与收益模型隔离，只排序下一交易日开盘涨幅不高于 3% 且收盘涨停的可能性。它复用 v1
基础特征 memmap，不复制历史大 CSV；收益、仓位和持有期仅由后续回测处理。历史门槛通过后
先保存候选与强基线双 Top10，至少观察 40 个完整前瞻日后才允许显式晋级。

```text
uv run --no-sync mystery-quant dataset build-v2
uv run --no-sync mystery-quant model analyze-v2
uv run --no-sync mystery-quant model train-v2 --full --max-hours 24
uv run --no-sync mystery-quant model audit-v2 --candidate --random-samples 200
uv run --no-sync mystery-quant model predict-v2 --candidate
uv run --no-sync mystery-quant model audit-forward-v2 --candidate --min-days 40
uv run --no-sync mystery-quant model promote-v2
```

完整标签、特征、时间窗口、统计门槛和输出契约见 `docs/limit-up-v2.md`。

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
