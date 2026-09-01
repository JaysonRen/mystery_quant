# mystery_quant 项目结构规划

## 1. 项目边界

本项目是非商用个人 A 股量化研究仓库。数据层负责把 Tushare 股票接口的原始响应按日期写入 DuckDB，并提供只读 repository 查询；当前支持隔离的 `limit_up_v1` 费后收益模型和 `limit_up_v2` 次日有效涨停 Top10 排名模型。策略回测、通知和常驻调度保持为后续层，不得反向侵入数据采集层。

数据库不保存 core 业务表、申万分类、指数权重、公共备用源、字段修复结果或过滤证据。raw 数据允许空行、空字段和空分区；数据层不以业务完整性推断供应商成功，也不因空数据让同步停在一个日期或接口上循环。

默认历史范围为 `20160101` 至 `20260821`。`stock_basic` 没有历史日期参数，只保存 `snapshot_date=20260821` 的当前快照。

## 2. 设计原则

1. Tushare 只出现在 `data/fetcher.py`，DuckDB 只由数据层访问。上层只通过 `data.repository` 读数。
2. raw 表字段等于接口显式请求字段和必要主键，不混入本地审计或派生字段。
3. 每张股票 raw 表主键必须包含 `ts_code` 和日期字段；停复牌表额外使用 `suspend_type`。
4. 除主键外的源字段全部可空；统一证券宇宙只保留 `00/30*.SZ` 与 `60/68*.SH`，
   其中 ST、暂停上市和已退市历史保留，目标证券的异常值不被过滤。
5. 空 DataFrame、空字段和覆盖不完整是成功或可提示的观测，必须推进 checkpoint；不伪造业务行。
6. 无法组成主键的行丢弃且不伪造键，同一页合法行照常写入。整页都无法组成主键时记录观测并前进，不把该日变成永久失败节点。
7. 重试有上限。认证或配置错误可以停止整次运行；其它单页/单日失败记录后继续后续日期或后续接口，禁止死循环。
8. 所有真实供应商操作使用根目录 `.env` 的 token，日志和审计只记录脱敏标签。
9. 新库采用临时 DuckDB 构建，备份、校验和成功后原子替换保证旧库不被失败运行破坏。
10. 代码保持分层解耦和可读性，但不为个人项目叠加企业级质量闸门、修复流程或完整性熔断。
11. 派生数据集通过 repository 只读取数，由因子层计算特征、选股层装配样本，只写 `outputs/`。

## 3. 目录结构

```text
mystery_quant/
├── AGENTS.md
├── README.md
├── pyproject.toml
├── uv.lock
├── .env.example
├── config/settings.yaml
├── src/mystery_quant/
│   ├── config.py
│   ├── constants.py
│   ├── data/
│   │   ├── fetcher.py
│   │   ├── raw_sync.py
│   │   ├── pagination.py
│   │   ├── schemas.py
│   │   ├── storage.py
│   │   ├── repository.py
│   │   ├── repository_queries.py
│   │   ├── provider_client.py
│   │   ├── source_frames.py
│   │   ├── pagination_core.py
│   │   ├── sync_audit.py
│   │   ├── database_files.py
│   │   ├── backup_artifacts.py
│   │   ├── lock_process.py
│   │   ├── readiness.py
│   │   ├── rebuild.py
│   │   └── backup.py
│   ├── factors/
│   │   ├── limit_up_base_features.py
│   │   ├── limit_up_context_features.py
│   │   └── panel_math.py
│   ├── strategies/
│   ├── selection/
│   │   ├── limit_up_dataset.py
│   │   ├── limit_up_dataset_contract.py
│   │   ├── limit_up_dataset_io.py
│   │   ├── limit_up_labels.py
│   │   ├── limit_up_universe.py
│   │   ├── limit_up_workflow.py
│   │   ├── limit_up_model.py
│   │   ├── limit_up_model_artifacts.py
│   │   ├── limit_up_model_evaluation.py
│   │   ├── limit_up_model_parameters.py
│   │   ├── limit_up_model_types.py
│   │   ├── limit_up_hardware.py
│   │   ├── limit_up_sequence.py
│   │   ├── limit_up_scoring.py
│   │   └── rank.py
│   ├── backtest/
│   ├── notify/
│   └── cli/
│       ├── data_workflows.py
│       ├── dataset_workflows.py
│       ├── model_workflows.py
│       └── presentation.py
├── tests/
├── data/market.duckdb
└── docs/
    ├── architecture.md
    ├── coding-standard.md
    ├── data-layer-acceptance.md
    ├── limit-up-model.md
    └── limit-up-full-train.md
```

旧的 `core`、申万/指数、fallback、provenance、repair、coverage 和质量解决模块不属于当前支持的采集链路；证券宇宙过滤是 raw 写入边界的一部分，不恢复旧过滤证据或质量模块。无调用方的遗留实现应删除，不能继续被 CLI 注册。

## 4. 数据库结构

raw 表为：

| 表 | 主键 | 内容 |
| --- | --- | --- |
| `raw.stock_basic` | `ts_code, snapshot_date` | `stock_basic` 源字段和末日快照键 |
| `raw.stock_daily` | `ts_code, trade_date` | `daily` 源字段 |
| `raw.stock_daily_basic` | `ts_code, trade_date` | `daily_basic` 源字段 |
| `raw.stock_adj_factor` | `ts_code, trade_date` | `adj_factor` 源字段 |
| `raw.stock_st` | `ts_code, trade_date` | `stock_st` 源字段 |
| `raw.stock_suspend` | `ts_code, trade_date, suspend_type` | `suspend_d` 源字段 |
| `raw.stock_limit` | `ts_code, trade_date` | `stk_limit` 源字段 |
| `raw.stock_factor_pro` | `ts_code, trade_date` | 已登记的 `stk_factor_pro` 源字段 |

`raw.stock_limit` 使用官方 `stk_limit` 接口；`limit_list_d` 是不同的涨跌停列表接口，不替换现有表。`raw.stock_factor_pro` 使用官方专业版 `stk_factor_pro` 接口，当前 schema 只请求已登记的官方字段子集。`stk_limit` 请求页大小为 5800；若供应商返回超页响应，按完整单页终止，避免 offset 重复页。`stk_factor_pro` 请求页大小为 10000，后者的有效请求间隔不低于 2 秒。

meta 表为：

- `meta.sync_run`：运行 ID、数据集、请求范围、状态、行数和脱敏错误类型。
- `meta.sync_checkpoint`：数据集范围的最后成功日期/游标。
- `meta.dataset_partition_observation`：数据集、日期、运行 ID、接收/写入行数和 `rows_observed`、`empty_confirmed`、`failed` 状态。

## 5. 数据流和同步

```text
Tushare API
   │
   ▼
data.fetcher（请求、脱敏异常、源字段标准化）
   │
   ▼
raw_sync（自然日遍历、分页、有限重试、丢弃无法组成主键的行）
   │
   ▼
data.pagination（原始页游标/摘要、统一证券过滤和短写提交）
   │
   ├──► raw.*（只写源字段）
   └──► meta.*（运行、断点、分区观测）
             │
             ▼
      data.repository（上层只读接口）
```

实现职责按边界拆分：`provider_client` 只处理供应商客户端，`source_frames` 只归一化 raw 响应；`repository_queries` 只生成参数化查询，`pagination_core` 只计算原始页游标/摘要，`sync_audit` 只负责同步审计写入。备份清单、数据库文件、锁和临时替换分别由 `backup_artifacts`、`database_files` 和 `lock_process` 承载，工作流模块不重复实现这些规则。

因子层使用 `panel_math` 的纯向量化滚动原语。v1 的数据集合同、CSV I/O、标签/股票池、时间切分、模型评分/评估/参数和值对象分别独立，`limit_up_dataset` 和 `limit_up_model` 只保留兼容入口与流程编排。v2 的 contract、labels、ranking 和 artifact helper 独立于 v1，store/runtime/training/workflow 通过 manifest 和只读 memmap 连接；v2 不接受收益标签、交易成本或仓位策略依赖。

日期型接口按自然日执行。分页先用供应商原始页计算 offset、终止条件和重复页摘要，再按集中式代码规则过滤写入；原始有行但全部被过滤仍是 `rows_observed`。先前的空日期被标记为成功空响应；第一条非空观测作为有效起点，但不生成任何合成数据。checkpoint 按 `(dataset, scope='all')` 恢复：完成日期从下一日继续，中途失败从最后成功页游标继续，已完成日期不重复请求。成功分页立即写入；后续分页失败时保留已写分页，记录失败，达到重试上限后前进，不反复请求同一页。完整页继续请求；供应商忽略游标造成重复页时记录 `pagination_failure`。`stock_basic` 按 `L/D/P` 三段同步，使用 `<status>:<offset>` 游标并只在三段完成后写最终分区观测。每次供应商调用（包括空响应和重试）都执行请求间隔。`rebuild-raw` 默认把已校验备份复制到新临时库复用 checkpoint；若最新 `sync_run` 范围不覆盖本次请求则拒绝复用并要求 `--fresh`，只有显式 `--fresh` 才建立空库。

当前请求失败的范围限于：供应商明确失败且重试耗尽、响应不是 DataFrame、分页协议无法继续。空响应、缺字段、部分行缺主键都不属于整段历史回补的阻断条件。认证或本地配置错误可以中止整次运行；其它单点失败不得卡住后续接口。

## 6. CLI 和验收

- `data sync-daily-all`：raw-only 串行历史同步，默认 `20160101` 到 `20260821`，运行前默认对 8 个 raw 接口各做一次无写入预检。
- `data rebuild-raw`：默认从已校验备份复制活动库到临时 DuckDB，预检通过后按 checkpoint 回补；完成同步、`CHECKPOINT`、连接关闭、schema 和 WAL 校验后原子替换活动库；没有活动库时直接安装临时库。`--validate-only` 不替换活动库。
- `data govern-stock-universe`：不访问供应商；从项目外备份复制临时库，逐表删除目标沪深 A 股之外的 raw 行，校验后原子替换。`--validate-only` 只保留候选库。
- `data check-readiness`：只读检查显式失败运行；空数据、空库和覆盖不完整只输出提示并返回成功。
- `data backup` / `data restore`：使用单写锁、manifest、临时文件和原子替换；备份目录默认位于用户目录，可由 `MQ_BACKUP_DIR` 指向项目外绝对路径。
- `dataset build`：唯一日常数据集入口；核对 raw 分区日期，补齐历史缺失交易日，并用最新日生成同特征契约、空标签的 `daily.csv`。固定输出 `history_dataset.csv`、`daily.csv` 和历史状态文件。
- `model train`：只读 `history_dataset.csv`，按信号日切分后训练 LightGBM，按本机 RAM/CPU 选择档位，权重写入 `outputs/models/limit_up_v1/`。`--full` 用 Sequence 分批读取全量训练行，不下采样。
- `model predict`：只读 `daily.csv` 和本地权重，写出 Top10 到 `outputs/predictions/limit_up_v1/`。
- `dataset build-v2`：复用 v1 只读基础特征 memmap，只写 v2 独立标签、扩展特征、tail block、报告和最新日 `daily.csv`，不复制历史大 CSV。
- `model analyze-v2` / `train-v2 --full`：流式分析 v2 memmap，以 2019-2022 内层锁定特征和参数，再在 2023-2026 做冻结外层确认；试验按数据指纹续跑。
- `model predict-v2 --candidate` / `audit-v2` / `audit-forward-v2` / `promote-v2`：保存候选与强基线双 Top10，完成历史、随机和至少 40 个前瞻日的审计后显式晋级。排名分数不解释为概率或仓位建议。

数据集每行表示信号日一只有日线的主板、创业板或科创板非 ST 股票。历史保留辅助有效涨停标签及 `signal_close`，主标签为 `target_t4_open_profit_5pct`，连续结果为 `target_t4_open_net_return`：信号后 `t+1` 开盘买入、`t+4` 开盘卖出，买卖停牌、买入涨停开盘、卖出跌停开盘或字段缺失均为未知。比例费用和 5% 收益目标由配置集中管理。历史仅构建至倒数第五个交易日，最新四日等待标签，最新日仍生成空标签 `daily.csv`。模型以二元概率预测该收益目标，按时间顺序分为训练、早停、阈值校准和最终测试；校准期用 5 万本金、最多同时 3 支、等额资金冻结的模拟选择阈值。预测仍输出 Top10 供人工复查，仅对阈值以上且有剩余持仓位的 0-3 支给出整手金额估算。模型训练和预测只读 CSV，实际成交与延长持有均由人工决定。训练可按内存对负类下采样，评估必须使用全市场截面。口径见 `docs/limit-up-model.md`。

`limit_up_v2` 与上述收益契约隔离。其唯一标签是下一交易日开盘不高于 3% 且收盘等于 raw 涨停价；未知标签从训练排除，最新日标签为空。v2 的收益、成本、仓位和持有期只能由后续回测消费 Top10，不能反向进入标签、特征消融或模型晋级。存储、窗口和晋级口径见 `docs/limit-up-v2.md`。

活动库 `data/market.duckdb` 是项目内唯一数据库文件。成功备份后自动执行 7 份 daily、3 份 monthly 的保留策略；项目内不保存备份副本、历史报告或运行日志。

readiness 固定检查每个数据集最新的 `sync_run`；最新失败才阻断，无运行、空库和 schema 不匹配只给 warning。重建或恢复的历史分页失败若已完成安全 checkpoint、schema/WAL 校验，则保留临时主文件并输出 `resume_path`；配置、初始化、非法 schema 或无法安全 checkpoint 的失败清理临时主文件、`.wal` 和锁文件，并恢复旧活动库 sidecar。真实回补必须先备份现有库，再在临时库完成全量同步和只读结构校验；任何失败都保持旧库不变。离线验收使用 fake SDK 和临时 DuckDB，不能把离线测试描述成真实供应商成功。
