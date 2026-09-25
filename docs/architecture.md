# mystery_quant 当前架构

`swing_economic_v3` 是独立于根级 `run` 的研究入口。`selection.swing_v3_contract` 冻结已有 generation 与市场日期；`research.swing_v3_evidence` 流式过滤已有规则试验并对账现金与费用，价格路径未核验时保留缺证状态；`factors.swing_v3_features` 和 `selection.swing_v3_workflow` 基于已有 CSV 构建流式gzip窄月度侧表，gzip只改变物理布局；`model.swing_v3` 提供日期等权岭回归和校准 A 纯算法，`strategies.swing` 提供纯 V3 候选选择；`selection.swing_v3_pilot` 在校准 A 不足时停止，否则经 repository 验证已消费分区、通过共享事件和 typed-event 账户做首折预算；`strategies.swing_policy.ExitPolicy` 增加显式 `fixed_horizon`，默认旧模式不变。派生产物限于 `outputs/short_swing/v3`，不改 raw schema、旧模型指针或已有研究合同。V3 首折已完成拟合、校准A和校准B，但因实际入场样本不足未进入评价段或后两折；具体身份与停止证据见[首折归档](archive/swing-v3-first-fold-insufficient-evidence-20260925.md)。

## 1. 项目边界

本项目是非商用个人 A 股量化研究平台。目标主流程按固定顺序执行：数据库拉取 -> CSV 数据集 -> 模型训练或预测 -> 交易策略 -> 回测。根级 `mystery-quant run` 是每日一次性入口，由外部任务计划触发；数据库、数据集和模型阶段已经接入。`short_swing_v1` 的 P2 规则数据集、规则研究和规则预测通过独立 `swing` 命令组运行，不改变旧 `run` 主线；日常 profile、模型和组合策略晋级仍暂缓。

旧 `limit_up_v1`、`limit_up_v2` 和其审计研究链路已经归档并清场；当前独立冻结观察是第二阶段新增能力。历史结论保存在 `docs/archive/` 下的对应归档文档；`short_swing_v1` 规则基线的首次全历史研究拒绝记录在 `docs/archive/short-swing-rule-research-rejection-20260921.md`。旧代码、CLI、专用文档和忽略产物不再属于架构。新 CSV 数据集和模型按 `docs/platform-dataset-model-development-plan.md` 提供并接入平台主线。

数据库不保存 core 业务表、申万分类、指数权重、公共备用源、字段修复结果或过滤证据。raw 数据允许空行、空字段和空分区；数据层不以业务完整性推断供应商成功，也不因空数据让同步停在一个日期或接口上循环。

日期型接口的默认起点为 `20160101`。自动目标日按北京时间解析：交易日当天严格晚于 `20:00:00` 使用当天，交易日 20 点前使用上一交易日，周末或节假日使用最近交易日；`stock_basic` 与日期型接口使用同一目标日。

## 2. 设计原则

1. 供应商调用由 `data.fetcher` 和内部 `data.provider_client` 承载，DuckDB 只由数据层访问。上层只通过 `data.repository` 读数。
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
11. 派生数据集只通过 repository 读取 raw 数据，只写 `outputs/`；特征和标签不得回写数据库。
12. 平台工作流只编排已实现且完成独立验收的阶段，不把算法复制到 CLI，也不为未实现阶段创建占位结果。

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
│   ├── platform_workflow.py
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
│   ├── factors/                 # platform_features：第二阶段技术特征
│   ├── dataset/                 # workflow、batch、artifacts
│   ├── model/                   # contract、data、backend、evaluation、optimization
│   │                           # workflow、artifacts、evidence、observation
│   ├── strategies/                 # swing_policy 与 P2 规则选择
│   ├── selection/                  # 现有选股、swing 合同和独立工作流
│   ├── backtest/                   # typed-event 账户、broker、NAV 和报告
│   ├── notify/
│   └── cli/
│       ├── main.py
│       ├── dataset_workflows.py
│       ├── model_workflows.py
│       ├── model_observation.py
│       ├── data_workflows.py
│       ├── platform_workflows.py
│       └── presentation.py
├── tests/
├── data/market.duckdb
├── outputs/                     # datasets、models、predictions、research
└── docs/
    ├── architecture.md
    ├── coding-standard.md
    ├── data-layer-acceptance.md
    ├── platform-dataset-model-development-plan.md
    ├── platform-dataset-model-cpu-optimization-plan.md
    ├── model-correctness-observation-acceptance.md
    ├── lightgbm_limit_up_optimization.md
    ├── archive/limit-up-experiment-history.md
    ├── archive/multi-factor-resonance-failure-lessons.md
    └── archive/short-swing-rule-research-rejection-20260921.md
```

旧的 `core`、申万/指数、fallback、provenance、repair、coverage 和质量解决模块不属于当前支持的采集链路；证券宇宙过滤是 raw 写入边界的一部分，不恢复旧过滤证据或质量模块。`short_swing_v1` P2 通过独立 `swing` CLI 装配规则数据集、规则研究和规则预测；业务模块仍只经 repository 读取 raw，账户只接收 typed events，不访问 Tushare 或直接访问 DuckDB，也不通过根级 `run` 装配。无调用方的遗留实现应删除，不能继续被 CLI 注册。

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

平台前三阶段的编排为：

```text
mystery-quant run
   │
   ▼
DailyPlatformWorkflow
   ├── 无活动库或合法空库 ──► RawDatabaseRebuilder（临时库全量构建、校验、原子安装）
   ├── 已有可复用状态 ──────► RawHistorySynchronizer.sync_latest（只补缺失分区）
   └── 数据成功 ────────────► LimitUpDatasetWorkflow
                                  ├── 目标日 = 运行日 ──► LimitUpModelPredictor
                                  └── 目标日 != 运行日 ─► LimitUpModelTrainer
```

“可复用状态”是任一 raw 表已有业务行、存在 `rows_observed` / `empty_confirmed` 分区观测，或 checkpoint 具有成功日期/游标。判断使用 `EXISTS` 查询，不扫描完整业务表。活动库存在但 schema 不兼容时直接失败，不自动覆盖。

第二阶段数据集和模型模块已经独立实现。代码合同为 revision 4 CSV、64 个特征和四级标签；`history.csv` 按行排除未知标签，`usable_label_dates` 记录至少一行可训练样本的日期。股票池、标签、特征、批次计算和 CSV 生命周期分责。模型只消费 CSV，按日期分组流式准备可变大小的训练组，并独立管理训练评估、不可变模型产物和 Top50 预测；详细合同见 `docs/platform-dataset-model-development-plan.md`。正式产物身份以状态及模型元数据为准，不从历史文档日期推断。

新增的正确性扩展使用严格训练期分箱：backend 顺序构建各折训练/验证二进制，验证仅引用训练分箱；每次试验重新加载，避免原生权重和参数残留。旧外层缓存 v2 保留，内层使用 `strict_folds_v1` 独立目录。训练报告记录训练语义版本、有效参数、权重摘要和代码身份。实现和相关测试已经入库，已有新语义正式模型和三个严格折缓存；具体输入身份及证据边界见 [模型验收与运行记录](model-correctness-observation-acceptance.md)。

`model.observation` 编排冻结模型、收盘捕获及后续标签评估，复用模型兼容检查和 evaluation 公共指标；`model.evidence` 记录限定范围的源码和文件指纹，不读取密钥或环境变量。`cli.model_observation` 注册独立 `model observe freeze/capture/evaluate`，结果仍由 presentation 展示。观察产物写入配置 `research_output_dir` 下的 `model_observations`，不更新模型指针，不接入平台每日流程，不构成策略或回测阶段。

`reso_strategies.price_structure` 独立移植 `reso_quant` 的三条 V3 价格结构研究候选；`reso_strategies.b1_candidate` 实现 B1 当前价格结构候选分支，`reso_strategies.b1_legacy` 单独保留 B1 直接扫描的历史加权分对照；`reso_strategies.legacy_v2_scoring` 原样保留源项目冻结的 `v2_shadow_001` 纯函数评分器，`reso_strategies.v2_legacy` 仅以 raw 数据重建旧 V2 候选作为历史对照。`reso_strategies.regime` 从 raw 日线和涨跌停价重建市场状态，缺少状态证据时返回 `unknown`；`reso_strategies.signal_day` 分别评估 S1 突破、S2 回踩和 S7 单针修复；`reso_strategies.leader_wave` 冻结 S3 前一波及箱体证据并分别输出潜伏/突破事件，`reso_strategies.watch_patterns` 输出 S4 收缩与 S5 信号日修复观察，S4 只在下一个交易日收盘放量突破冻结箱顶且站上 MA20 时产生确认信号。S6 使用 B1 底部修复的单一实现。`reso_strategies.v3_compatibility` 把四条未启用的 V3 旧代码映射到已验证的新研究事件，行业共振仅使用截至信号日的 `stock_basic` 快照与至少三个有效其他同行。`reso_strategies.candidate_pool` 在策略/事件/当日可识别涨跌停规则组内排序并按股票去重，`reso_strategies.research_plan` 用整数费用和最坏允许买价限制整手研究计划；`reso_strategies.pool_workflow` 先用全市场 raw 证据计算市场状态，再按信号日成交额 Top1500 限定研究股票池，允许零候选并把缺失证据明确标为 `blocked_data`。Top1500 是沿用的基线，会偏向当日活跃股，不代表策略有效。`reso pool --asof` 与其他独立的 `reso` 命令只把报告写入 `outputs/research/reso_strategies`；只有显式 `--notify` 才向 `notify.dingtalk` 发送人工复核摘要，`v3-compat` 不发送通知。`selection.reso_replay` 经 repository 对冻结计划做次日开盘至第三个可卖开盘的只读诊断，要求供应商分区观测，并区分未买入、未知、受阻和闭合，`reso replay --asof --through` 只写独立本地报告；日线开盘价并非真实成交证明，也不构成持仓账本。这些入口不接入根级 `run`，不训练、自动下单或证明策略有效；源项目真实成交和组合模拟账本仍未移植。

日期型接口按自然日执行。分页先用供应商原始页计算 offset、终止条件和重复页摘要，再按集中式代码规则过滤写入；原始有行但全部被过滤仍是 `rows_observed`。先前的空日期被标记为成功空响应；第一条非空观测作为有效起点，但不生成任何合成数据。checkpoint 按 `(dataset, scope='all')` 恢复：完成日期从下一日继续，中途失败从最后成功页游标继续，已完成日期不重复请求。成功分页立即写入；后续分页失败时保留已写分页，记录失败，达到重试上限后前进，不反复请求同一页。完整页继续请求；供应商忽略游标造成重复页时记录 `pagination_failure`。`stock_basic` 按 `L/D/P` 三段同步，使用 `<status>:<offset>` 游标并只在三段完成后写最终分区观测。每次供应商调用（包括空响应和重试）都执行请求间隔。`rebuild-raw` 默认把已校验备份复制到新临时库复用 checkpoint；若最新 `sync_run` 范围不覆盖本次请求则拒绝复用并要求 `--fresh`，只有显式 `--fresh` 才建立空库。

当前请求失败的范围限于：供应商明确失败且重试耗尽、响应不是 DataFrame、分页协议无法继续。空响应、缺字段、部分行缺主键都不属于整段历史回补的阻断条件。认证或本地配置错误可以中止整次运行；其它单点失败不得卡住后续接口。

## 6. 平台入口、路线图和验收

`mystery-quant run` 每次只运行一次，由 Windows 任务计划或 cron 在供应商当日数据发布后每日调用。参数为 `--request-interval` 和 `--preflight/--no-preflight`；输出包含数据、数据集和模型阶段的状态、运行 ID、候选数量、失败阶段和脱敏错误。当前入口执行前三个已实现阶段：

- 无活动库或合法空库时，先通过 SSE `trade_cal` 和北京时间 20 点截止规则解析数据可用日，再以 `initial_backfill_date` 至该日作为范围执行 fresh 临时库重建。若已有合法空库，先按现有数据库安全规则备份，再原子替换。
- 已有可复用状态时，执行 `sync_latest`，根据成功分区观测补齐历史缺口和截至数据可用日的分区；重复运行没有缺口时只查询交易日历。
- 供应商日内数据尚未发布时可能被记录为空响应，因此外部调度必须安排在数据发布后；平台本阶段不增加常驻进程或发布时间状态机。
- 初始化失败不安装临时库；增量失败保留已成功分页和 checkpoint，并以非零退出码结束。
- 数据成功后构建或增量更新 CSV；目标数据日等于运行日时加载现有权重预测 Top50，否则训练或按相同指纹跳过。任何上游失败停止下游，平台不自动运行模型优化。

可行性结论：数据库阶段可直接复用现有交易日历、分区观测、分页续传和原子重建边界，新增编排成本较低；CSV 全量加增量方案可行，但大文件必须保留校验追加和原子重建两条路径；按目标日与运行日关系切换训练/预测已实现，但单一 60 日验证窗口没有独立最终测试集，不能解释为无偏的样本外成绩。

开发阶段按以下顺序推进：

1. **数据库（已接入平台）**：完成自动全量初始化、增量补缺和根级运行入口。
2. **CSV 数据集（已接入平台）**：revision 4 固定 64 特征和四级标签；无兼容数据集时流式全量制作，已有数据集时只增加新取得标签的交易日。大 CSV 使用校验后追加，内部缺口、源分区变化或契约变化使用同目录临时文件原子替换。
3. **模型（已接入平台）**：普通训练沿用兼容当前模型的注册配方，无兼容指针时使用标签对齐默认配方；显式 `--optimize` 在外层 60 日之前用三个扩展时间折顺序比较两阶段 12 个配方，只允许一个内层优胜者进入外层验证。根级平台目标数据日等于运行日时只用兼容权重预测 Top50，否则普通训练或跳过；独立训练命令按显式请求执行。外层仍没有独立测试集，优化结果仅属研究验证。预测分支缺少兼容权重时明确失败，不回退到临时训练。
4. **交易策略（P0/P1 已完成，P2 已授权）**：完成 `strategies.swing_policy` 的公共费用、开盘资格、退出和日历纯函数；P2 通过独立 `swing` 入口提供规则数据集、规则研究和规则预测，模型、晋级、日常策略和自动交易仍暂缓。
5. **回测（P1 基础已实现）**：完成 `backtest.context`、`broker`、`engine`、`metrics`、`report` 的独立 typed-event 账户；数据集、模型和 CLI 不调用它，组合研究仍暂缓。

CLI 选项由 `cli` 各命令模块注册，详尽日常用法见 [README](../README.md)。当前 CLI 注册以下命令；根级 `run` 编排数据库、数据集和模型阶段：

- `run`：平台每日一次性入口，上游失败停止下游；自动运行不触发受控模型优化。
- `data sync-daily-all`：独立 raw-only 增量同步，根据 SSE 交易日历补齐从配置起点到北京时间数据可用日的缺失分区，运行前默认对 8 个 raw 接口各做一次无写入预检。
- `data rebuild-raw`：默认从已校验备份复制活动库到临时 DuckDB，预检通过后按 checkpoint 回补；`--fresh` 使用空临时库，`--resume-path` 继续指定临时库，`--refresh-stock-basic` 请求刷新末日快照。支持显式起止日。完成同步、`CHECKPOINT`、连接关闭、schema 和 WAL 校验后原子安装；`--validate-only` 仍可请求供应商和写临时库，只禁止安装活动库。
- `data govern-stock-universe`：不访问供应商；从项目外备份复制临时库，逐表删除目标沪深 A 股之外的 raw 行，校验后原子替换。`--validate-only` 只保留候选库。
- `data check-readiness`：只读检查显式失败运行；空数据、空库和覆盖不完整只输出提示并返回成功。
- `data backup` / `data restore`：使用单写锁、manifest、临时文件和原子替换；备份目录默认位于用户目录，可由 `MQ_BACKUP_DIR` 指向项目外绝对路径。
- `dataset build`：独立全量或增量生成 revision 4 CSV 数据集。
- `model train` / `model predict`：独立训练当前 LambdaRank 配方或生成收盘 Top50；`model train --optimize` 执行受控时间序列调参和原子晋级，不实现实时开盘 Top10。
- `model prepare-cache`：默认只准备正式外层 v2；带 `--include-folds` 额外准备严格内层缓存，不训练、不更新模型指针。
- `model observe freeze/capture/evaluate`：冻结模型与两条规则、保存当日排名、匹配后续标签作研究评估；不自动启动观察；已有冻结和捕获状态见模型验收记录。
- `short_swing_v1` P2：独立 `swing build`、`swing research` 和 `swing predict` 入口；生成规则数据集、固定随机对照研究和人工复核候选，不接入根级 `run`，不训练、不晋级、不自动下单，也不代表策略或收益有效。
- `swing_round2_20260921`：在 `short_swing_v1` 的独立边界内增加输入审计、跨批次一致的数据集生成、固定规则/模型研究和前瞻观察。Round2 使用 contract-hash、generation、experiment、model-run 和 observation 命名空间；`audit-inputs`、`train`、模型 `predict` 以及 `observe` 命令均须显式调用，不接入根级 `run`，不访问供应商、不改 raw/meta schema 或 checkpoint，不自动晋级和下单。
- Round2 的 `dataset.swing_workflow` 只通过 `data.repository` 读取 raw；`selection.swing_events` 负责 DataFrame 事件归一化；`strategies.swing_policy`、`backtest` 和标签共同使用显式 `EntryPolicy`/`ExitPolicy`；`model.swing_backend`、`swing_validation` 和 `swing_workflow` 只消费数据集 CSV。`selection.swing_audit` 记录源码、运行时、归档、分区和四类语义哈希，`selection.swing_round2_research` 复用现有账户、broker 和报告边界。
- Round2 产物必须保留成熟/可用/阻塞/未知/右删失状态、逐头 mask、funnel、批次等价性和完整账户路径。发布或观察指针采用同目录临时文件原子替换，证据不足只写诊断状态并保持既有指针不变；离线验收、研究通过、模型发布和前瞻有效是相互独立的状态。

旧 `limit_up_v1/v2`、审计和旧研究命令已经删除，不保留兼容入口。第二阶段产物、训练日历和
Top50/Top10 门控合同只见 `docs/platform-dataset-model-development-plan.md`；旧实验指标只见归档，
不作为新模型晋级标准。

活动库 `data/market.duckdb` 是项目内唯一数据库文件。成功备份后自动执行 7 份 daily、3 份 monthly 的保留策略；数据库备份放在项目外；模型运行、优化报告、预测和观察记录按配置保存于项目内 `outputs/`，不提交 Git。

readiness 固定检查每个数据集最新的 `sync_run`；最新失败才阻断，无运行、空库和 schema 不匹配只给 warning。重建或恢复的历史分页失败若已完成安全 checkpoint、schema/WAL 校验，则保留临时主文件并输出 `resume_path`；配置、初始化、非法 schema 或无法安全 checkpoint 的失败清理临时主文件、`.wal` 和锁文件，并恢复旧活动库 sidecar。真实回补必须先备份现有库，再在临时库完成全量同步和只读结构校验；任何失败都保持旧库不变。离线验收使用 fake SDK 和临时 DuckDB，不能把离线测试描述成真实供应商成功。P1 账户验收只使用合成 typed events，不运行真实回测或活动库研究。

独立短持有事件研究提供 `research short-holding`：`research.short_holding` 保留日期对齐和基础价格统计，`research.rules` 实现三条固定规则及可复现随机参考，`research.execution` 计算复权后的理想化执行状态和收益，`research.reporting` 负责分组统计与按交易日配对区块区间，`research.workflow` 编排 CSV 输入、显式研究区间隔离及产物输出。`research.export/inputs` 经 repository 读取 raw 与最新分区观测，分批构建研究股票池、因子和行情；`research.artifacts/run` 保存冻结合同、输入身份及独立运行记录。`data.repository.get_partition_observations` 只读已有meta，不改变schema/checkpoint。`cli.research_workflows` 注册 `short-holding-export/evaluate` 及原CSV命令，`cli.presentation` 展示结果。输出仅限配置 `research_output_dir` 下的 `outputs/` 路径；不训练、不改模型指针、不接入 `run`。该 CSV 事件研究与 `short_swing_v1` P2 规则账户相互独立；P2 不提供模型晋级、自动交易或策略有效性结论。合同与实际验收见 [短持有研究开发记录](short-holding-research-development.md)。
