# mystery_quant 日频短持有选股：项目开发合同

**合同 ID：** `short_swing_v1`<br>
**开发 profile：** `short_swing`<br>
**日期：** 2026-09-17<br>
**已审阅基准提交：** `5bd82bf3e0faba8eabb0c1b529072460dd5735c7`<br>
**配套审计：** `mystery_quant_01_design_audit.md`

> 给开发者和编程代理：这是分阶段实现合同，不是可直接执行的完整交易程序。当前 P2 的 `swing build`、`swing research --suite core` 和 `swing predict --selector rule --mode research` 已落地，研究报告包含规则/随机对照、成本压力和固定 bootstrap 验收信息；P3 模型、晋级、日常 profile 和自动交易仍暂缓。本文不授权训练模型、更新正式模型指针或运行自动交易。

## 0. 开工说明：范围、优先级、禁止事项

实现一条仅依赖现有 raw 数据的日频股票池研究链路。用户资金 50,000 元，人工审核与操作；T 收盘出池，T+1 开盘代理买入，计划持有一至三个夜间区间，卖出统一使用退出信号次一交易日开盘价。

首先完成数据和事件账户，再完成纯规则，最后评估机器学习是否值得增加。不得把“训练命令成功”当成选股策略有效。

开工时执行：

```bash
git status --short
git rev-parse HEAD
```

完整读取工作树中的 `AGENTS.md`、`docs/coding-standard.md`、`docs/architecture.md` 和当前数据集/模型合同；本文件基于指定提交，不允许直接覆盖之后的新改动。存在不相关未提交内容时保留，不回滚、不顺手重构。

项目当前文档规定策略和回测暂缓。本需求是新阶段授权，**先显式更新架构与范围说明**，而不是一边保持“禁止实现策略”的旧文字，一边悄悄替换正式链路。

不可改变的边界：

- 业务只经 `data.repository` 读 raw；不能由 dataset/model/strategy/backtest/CLI 直接调用 Tushare 或 DuckDB。
- raw/schema 不增加新市场数据，派生和运行记录仅写 `outputs/`。
- 不把旧 `limit_up` 的 CSV、缓存、模型或 `current.json` 当成新合同产物。
- 不修改旧 64 特征、六个标签或 ranking 后端，使其暗中变成收益模型。
- 不恢复归档的 `limit_up_v1/v2`，不覆盖已有冻结观察。
- 依赖使用 `uv`。首版只需已存在的 pandas、numpy、LightGBM、pydantic、typer 等；不要求 sklearn、pyarrow、深度学习库或新调度器。
- 不增加企业级消息系统或多层抽象。纯函数、少量数据类和现有工作流足够。
- 不提交密钥、原始 token、真实账户个人信息或大型运行产物。

## 1. 现有接口与新需求的准确映射

### 1.1 已存在并已核对的接口

```python
DataRepository.get_raw(dataset, start_date, end_date, ts_code=None)
DataRepository.get_date_bounds(dataset)
DataRepository.get_trading_dates(start_date=None, end_date=None)
DataRepository.get_partition_dates(dataset, start_date=None, end_date=None)
DataRepository.get_raw_tail(dataset, before_date, rows_per_symbol)

DuckDBRepository(storage)
DuckDBStorage.from_settings(settings)

get_settings()
get_local_settings()
resolve_project_path(path)

price_to_cents(value)
prices_to_cents(series)
```

最后两个分币转换函数位于 `selection/dataset_contract.py`，按 Decimal half-up 转换，批量版本对唯一价格字符串转换后映射，可以复用其纯算术语义，不复用同模块的旧标签/特征列表。

`get_raw()` 只接受登记的 raw 数据集。**不能**传入 `meta.dataset_partition_observation` 来绕过注册校验。

### 1.2 必须避免的“看似复用”

| 当前实现 | 为什么不能直接套用 | 本次动作 |
|---|---|---|
| `selection.labels.attach_next_day_labels` | 次日涨停标签，不是收益；停复牌布尔化忽略 S/R 与时段 | 新收益标签构建器调用新公共交易政策 |
| `dataset.batch.build_dataset_batch` | 只前看一日，按全部旧标签完整过滤历史 | 新工作流保留 X 全量与多成熟状态 Y |
| `factors.platform_features.build_signal_features` | 固定 64 列且包含旧目标相关技术结构 | 新 28 特征模块，不偷偷改旧列顺序 |
| `model.backend.LightGBMBackend` | 与 ranking、旧列合同、缓存强绑定 | 新小型双模型后端，共享通用工具但不混用身份 |
| `DailyPlatformWorkflow` 默认装配 | 明确装配 LimitUpDataset/Trainer/Predictor | 最后增加 profile 装配，旧默认保持不变 |
| 旧 `history.csv` | 已经以另一任务的标签完整性筛过行 | 从 repository 重建新数据，不转抄旧训练行 |

### 1.3 模块计划

以下按职责列出；小型辅助函数留在所属模块，不再拆成几十个文件。

| 文件/模块 | 新增或修改 | 职责 |
|---|---|---|
| `data/repository.py`、`repository_queries.py` | 修改 | 增加有明确字段的分区观测只读入口；日历元数据适配 |
| `selection/swing_contract.py` | 新增 | 纯常量、列合同、轻量返回类型、身份哈希 |
| `selection/swing_universe.py` | 新增 | 当日资格和原因码，不含标签 |
| `factors/swing_features.py` | 新增 | 28 基础特征与研究市场环境 |
| `strategies/swing_policy.py` | 新增 | 成本、开盘资格、退出政策的公共纯函数 |
| `strategies/swing.py` | 新增 | 规则得分、共同风险门控、已知数据选股 |
| `dataset/swing_labels.py` | 新增 | 调用公共政策生成单位仓位标签 |
| `dataset/swing_workflow.py` | 新增 | 分批读取、特征、标签成熟、原子产物 |
| `backtest/context.py`、`broker.py`、`engine.py` | 实现现有空壳 | 账户状态、政策调用、事件回放 |
| `backtest/metrics.py`、`report.py` | 实现现有空壳 | 净值指标、压力情景、输出报告 |
| `model/swing_backend.py` | 新增 | 线性/浅树双头与校准的最小实现 |
| `model/swing_workflow.py` | 新增 | 时间折、训练、冻结、预测与兼容检查 |
| `selection/swing_workflow.py` | 新增 | 组装每日候选及持仓提示 |
| `cli/swing_workflows.py`、`cli/main.py` | 新增/修改 | 新命令组，参数展示，不写算法 |
| `config.py`、`config/settings.yaml` | 修改 | `swing` 嵌套设置与路径 |
| `platform_workflow.py` | 最后修改 | 新 profile 装配，不在此复制算法 |
| `tests/test_swing_*.py` | 新增 | 本文验收矩阵 |
| `AGENTS.md`、架构、编码规范、README、当前合同 | 修改相关说明 | 澄清新阶段、旧链路、依赖与验收职责 |

**依赖方向：**

```text
data.repository
   -> universe / factors / dataset
   -> persisted X and Y -> model training/prediction
strategies.swing_policy (pure math and event predicates)
   -> dataset.swing_labels
   -> backtest.broker / backtest.engine

known features + saved predictions + strategies.swing
   -> selection.swing_workflow / backtest.engine
CLI and platform -> compose these public workflows
```

公共合同模块只定义不可变类型与常量，没有业务工作流。`dataset.swing_labels` 不反向导入回测引擎；标签与回测通过公共 `swing_policy` 共用费用、资格和退出语义，防止循环依赖和两套口径。

## 2. 身份、配置与产物目录

### 2.1 不可混用的身份

固定：

```text
contract_id      = short_swing_v1
feature_revision = 1
label_revision   = 1
execution_id     = next_open_with_impact_v1
exit_policy_id   = swing_123_v1
cost_policy_id   = current_cost_normalized_v1
price_mode       = raw_open
corporate_action_mode = adjusted_value_proxy
```

合同 hash 至少包含：特征顺序及公式版本、股票池、退出规则、买入规则、成本、标签定义、时间切分、模型参数和估值模式。修改上述任一语义，产生新 hash，不能在原文件同名冒充兼容。

源码指纹、数据指纹与合同指纹是不同东西，均保存。追加新日期可以保留历史前缀兼容，但不得借此接受旧日期被改写的特征或标签。

### 2.2 建议配置

以下是新增配置示例，字段必须在 `config.py` 的 `SwingSettings` 中声明和验证；不要依赖 `extra=ignore` 静默吞掉拼错字段。

```yaml
swing:
  enabled: false
  selector: rule
  contract_id: short_swing_v1
  output_root: outputs/short_swing
  batch_sessions: 20
  first_signal_date: 2017-01-01
  universe:
    board: main
    minimum_price_cents: 300
    minimum_observed_bars: 120
    median_amount_20_yuan: 50000000
    signal_amount_yuan: 20000000
    distance_to_upper_min: 0.02
    market_return_coverage_min: 0.95
  entry:
    gap_min: -0.02
    gap_max: 0.02
    lot_size: 100
    pool_size: 5
    max_new_positions_per_day: 2
    recycle_same_open_proceeds: false
  portfolio:
    initial_cash_cents: 5000000
    max_positions: 4
    per_position_cash_cap_cents: 1000000
    per_position_nav_fraction: 0.20
    max_entry_exposure_fraction: 0.80
    reserve_nav_fraction: 0.20
  exit:
    policy_id: swing_123_v1
    close_stop_return: -0.025
    close_take_return: 0.04
    no_progress_after_one_night: 0.0
    maximum_planned_nights: 3
  cost:
    policy_id: current_cost_normalized_v1
    commission_ppm: 300
    minimum_commission_cents: 500
    transfer_ppm: 10
    sell_stamp_ppm: 500
    impact_bps: 10
    stress_impact_bps: [25, 50]
    commission_includes_exchange_and_regulator: true
  market_gate:
    breadth_min: 0.35
    daily_market_return_min: -0.02
  model:
    recipe: linear_pair_v1
    train_sessions: 756
    early_stop_sessions: 60
    calibration_sessions: 60
    evaluation_sessions: 60
    minimum_gap_sessions: 4
    date_weight_half_life: 252
    probability_min: 0.58
    expected_net_return_min: 0.003
    calibration_q10_min: -0.04
    calibration_min_trades: 200
    calibration_min_signal_dates: 40
    seed: 20260917
  research:
    minimum_oof_sessions: 252
    minimum_oof_trades: 200
    drawdown_budget: 0.12
    random_control_seeds: 200
    bootstrap_samples: 2000
    bootstrap_block_sessions: 20
    forward_minimum_sessions: 120
    forward_minimum_trades: 200
```

单位约定：收益用小数，0.03 表示 3%；比例不是百分数字。1 个基点=0.0001，1 ppm=0.000001，因此 10bp 冲击=1,000ppm，不是 10ppm。现金配置以人民币分计。

### 2.3 数据和模型的自适应内存分块

P2 的原始数据读取、特征构造和标签构造必须使用动态分块，不能把 8 张 raw
全历史宽表一次性加载到内存。运行时通过无第三方依赖的可用物理内存探测得到剩余内存，
保留安全余量后按目标比例计算下一块大小；每次处理后用 pandas 深度内存占用估计实际的
“每交易日”或“每 CSV 行”占用，并对估计值平滑更新。剩余内存较大时允许扩大块，剩余内存
较小时自动收紧，但始终受最小/最大块边界约束，不能以固定 `chunksize` 代替该算法。

共享运行时默认配置如下，属于性能参数而不是 `short_swing_v1` 的语义合同：

```yaml
memory:
  reserve_mib: 512
  target_fraction: 0.20
  min_target_mib: 32
  max_target_mib: 256
  min_csv_rows: 2048
  max_csv_rows: 100000
  max_session_batch: 200
```

P2 数据集工作流按信号日期生成自适应块。每块只读取包含必要滚动历史和 H3 标签前视的
源窗口，处理完成后释放该窗口；窗口之间允许重叠，`source_summary.json` 必须记录实际加载
行数、块数、字节数和 `adaptive_overlapping_windows` 模式，不能把重叠读取行数冒充唯一 raw
行数。特征计算只保留当前信号块，滚动历史仍严格来自信号日前的数据，标签最多读取合同允许
的未来窗口。raw 数据库仍只读，派生结果只能写 `outputs/`。
特征和标签结果也不得在内存中累计为全历史宽表；每个完成的块先写入 generation 的 staging CSV，最后只复制已完成文件并原子发布，失败时连同 staging 一起清理。内存中只保留当前块、最新日视图、逐日期市场上下文和计数/指纹审计信息。

模型训练和预测链路中，历史 CSV、验证 CSV、优化折验证行、每日候选和前瞻观察标签读取统一
通过同一个自适应 CSV 读取器；模型缓存按块转换并写入临时缓存目录，再原子安装。LightGBM
训练使用已校验的文件/二进制 Dataset，不把整个历史 CSV 复制成额外的 pandas 宽表。所有
块大小、实际读取模式和累计行数都应进入运行审计或状态信息；不能因为可用内存较大而取消
上限，也不能因为一次块读取失败而回退到全历史单块读取。

首版不增加相关性筛选、行业约束、Kelly 仓位或动态学习退出，以免把待验证因素同时扩张。后续确有证据再登记新合同。

### 2.4 输出目录

```text
outputs/short_swing/
  datasets/<contract_hash>/
    features.csv
    labels.csv
    daily.csv
    calendar.csv
    market_context.csv
    source_summary.json
    state.json
  models/<contract_hash>/<run_id>/
    probability_model.*
    return_model.*
    preprocessing.json
    calibration.json
    metadata.json
    evaluation.json
  predictions/<run_id>/<signal_date>/
    candidates.csv
    candidates.md
    decision.json
  research/<experiment_id>/
    manifest.json
    trial_registry.csv
    folds.csv
    oof_predictions.csv
    candidate_intents.csv
    orders.csv
    fills.csv
    trades.csv
    nav.csv
    metrics.json
    audit.md
  observations/<observation_id>/
    manifest.json
    captures/<signal_date>/
    manual_decisions.csv
    actual_fills.csv
    actual_cash_events.csv
    evaluation/
  current.json
```

文件扩展名：线性模型用明确版本的 JSON/NPZ，LightGBM 用原生模型文本。不要求 pickle 加载任意外来对象。路径通过现有设置解析，不能硬编码用户本机盘符。

普通研究和训练永不自动覆盖 `current.json`。`current.json` 指向获准使用的选择器、合同、模型/规则版本及批准证据，和旧 `outputs/models/limit_up/current.json` 完全隔离。

## 3. 数据读取、日历与分区证据

### 3.1 必要源与可选源

必要源：daily、adj_factor、stock_limit、stock_st 的状态证据、stock_suspend 的执行证据。daily_basic 只提供两个可选输入；缺换手率或市值可以保留缺失指示。stock_basic 只用于有合法快照时的显示，不定义历史成员。factor_pro 只做自算指标对照，不影响新链路能否出结果。

列选择服从 `data.schemas`。特征所需字段列表不是第二套供应商 schema；不得修改供应商请求字段或 raw 表来配合本任务。

### 3.2 新增 repository 方法

在 Protocol、DuckDBRepository 及 fake repository 同步添加：

```python
def get_partition_observations(
    self,
    dataset: str,
    start_date: date,
    end_date: date,
) -> pd.DataFrame:
    """Return latest recorded observations for each requested partition."""
```

返回至少：`dataset, partition_date, run_id, observation_status, rows_received, rows_written, observed_at`。SQL 在 `repository_queries.py` 参数化构造，按 `(dataset, partition_date)` 取最新 `observed_at`，并用 `run_id` 作稳定并列键；不将整个 meta 表开放给业务任意 SQL。

结合 `sync_run` 解释仍在运行或明确失败的状态。最新记录的 `rows_observed` 不是逐证券完整保证；“没查到 ST 行”只有在该交易日分区状态可解释的前提下才能作为当前库中的非风险证据。历史一次 failed 不直接让整个数据库失效。

状态处理：

| 情况 | 数据同步 | 新研究链路 |
|---|---|---|
| 某个可选字段空 | 不修改 raw | 填补策略按训练窗口拟合并加指示 |
| 某股票必要价格空 | 不修补 | 跳过该信号，保留原因 |
| 全日必要市场输入明显过期/缺失 | 不无限重试 | 输出数据不足的空池 |
| ST/停牌分区解释未知 | 不伪造记录 | 标记资格/成交不确定，不训练确定标签 |
| 历史 failed 后有新成功 | 保留旧审计 | 按最新相关分区证据解释 |
| 文件列合同错误/重复主键 | 不“猜着运行” | 此次派生构建失败，保留旧产物 |

这只是研究输出资格判断，不改变项目原始同步的“记录并前进”原则。

### 3.3 市场日历

所有 shift 和持有期限使用统一的 `calendar.csv`：

```text
session_date,session_index,calendar_source,calendar_quality
```

优先通过数据层复用现有同步使用的交易日历信息；若只持有现有 raw，使用已观测市场日序列，并检查其他密集日表是否揭示日线整日漏失。分区 `empty_confirmed` 包含非交易日，不能直接把所有分区日期当交易日。

若发现应该存在但行情全缺的一日，应保留该市场日及缺失标志，不能压缩时间。若日历完整性无法确认，在报告声明 `observed_calendar_only`，不可称为完整交易日历验证。

未来下一交易日可由已有数据层日历解析后写入运行元数据；没有这个信息就输出 `next_session` 相对时点或空的预计日期，不能用“今天加一天/下一个工作日”补造。

## 4. 股票池与精确特征合同

### 4.1 股票池资格

使用 `(signal_date, ts_code)` 为唯一键。主板代码按现有统一代码规则再限制 `00/60` 前缀。资格条件按审计文件第 5 节执行，原因码包含：

```text
eligible
unsupported_board
invalid_required_price
risk_status_present
risk_status_unknown
unsupported_limit_regime
insufficient_observed_history
incomplete_required_window
insufficient_liquidity
too_close_to_upper_limit
market_context_unknown
```

普通限价形态筛选仅用于首版研究范围：

`abs(up_limit_cents - round_half_up(pre_close_cents*1.10)) <= 1`

下限对应 0.90；使用 stock_limit.pre_close，缺失时允许同日 daily.pre_close 的重复字段回退。不能反过来用这两个推算值代替真实 up/down_limit 进行成交判断。

必要 OHLC 必须为正且满足 `low <= min(open,close) <= max(open,close) <= high`。H=L 时形态比值定义为收盘位置 0.5、上下影 0，前提是 OHLC 全部同价且有效；这不是给缺失字段补 0。

观察历史数为截至 T 的有效日线累计数，下界至少 120；不能在每个批次重新从零计数，也不能先数完整未来历史再回填。

### 4.2 精确 28 列及顺序

设 `O*,H*,L*,C*` 为 raw 价格乘当日 adj_factor；`R_n=C*_T/C*_(T-n)-1`。市场日期完整对齐，不是按该股票下一条记录移位。均值窗口包含 T，`MA_n=mean(C*_(T-n+1:T))`。

| 序号 | 字段 | 公式 |
|---:|---|---|
| 1 | `return_1d` | R1 |
| 2 | `return_3d` | R3 |
| 3 | `return_5d` | R5 |
| 4 | `return_10d` | R10 |
| 5 | `return_20d` | R20 |
| 6 | `open_gap_1d` | raw open / 当日除权参考 pre_close - 1 |
| 7 | `intraday_return_1d` | raw close / raw open - 1 |
| 8 | `close_location` | (close-low)/(high-low) |
| 9 | `upper_shadow_ratio` | (high-max(open,close))/(high-low) |
| 10 | `lower_shadow_ratio` | (min(open,close)-low)/(high-low) |
| 11 | `distance_ma5` | C*/MA5-1 |
| 12 | `distance_ma20` | C*/MA20-1 |
| 13 | `ma5_to_ma20` | MA5/MA20-1 |
| 14 | `ma20_slope_5d` | MA20(T)/MA20(T-5)-1 |
| 15 | `volatility_20d` | 最近 20 个 R1 的样本标准差，ddof=1 |
| 16 | `atr14_pct` | mean(TR 最近14日)/C*，TR=max(H*-L*, abs(H*-前C*), abs(L*-前C*)) |
| 17 | `range_5d_pct` | (最近5日 max H* - 最近5日 min L*)/C* |
| 18 | `distance_high20` | C*/最近20日 max H* - 1 |
| 19 | `amount_ratio_5_20` | 最近5日均额 / 最近20日均额 |
| 20 | `turnover_rate` | raw turnover_rate /100 |
| 21 | `log_median_amount20` | ln(最近20日 amount×1000 的中位数) |
| 22 | `log_circ_mv` | ln(raw circ_mv×10000) |
| 23 | `relative_return_5d` | R5 - 研究市场最近5日复合收益 |
| 24 | `relative_return_20d` | R20 - 研究市场最近20日复合收益 |
| 25 | `market_return_1d` | 上一交易日 U 成员的当日等权复权收益 |
| 26 | `market_return_5d` | 最近5日研究市场收益连乘 - 1 |
| 27 | `market_breadth_ma20` | 当日 U 中 C*>MA20 的比例 |
| 28 | `market_limit_down_ratio` | 当日 U 中 raw close_cents=down_limit_cents 的比例 |

增加两列派生缺失指示：`missing_turnover_rate`、`missing_log_circ_mv`。模型输入顺序固定为以上 28 列再加这两列，总计 30 列。

必要滚动输入缺失不前向或反向填充。可选第 20/22 列无效、非正市值或非有限数转换为 NA。其他缺失导致该信号不可研究，并保留对应原因，不在原库删行。

### 4.3 市场环境的计算顺序

先计算个股原始资格及局部技术指标，得到未应用市场风险门控的 U(T)，再计算市场环境；不要用“已经通过广度门控的 U”计算广度，形成循环。

研究市场每日收益成员固定为 U(T-1)。缺失收益使用零估值变动、固定分母，同时保存 `market_price_coverage`；覆盖小于 0.95 时环境未知。复合收益窗口存在未知则未知。T 的广度和跌停比例只用 T 可知输入。

不跨股票用未来收益计算排名，不用今天行业做历史中性化，也不引入“指数涨跌”伪字段。

### 4.4 纯规则

直接执行审计文件 `trend_pullback_v1` 的六个形态/风险条件。得分：

```text
score = mean(
  percentile_rank_U(relative_return_20d),
  percentile_rank_U(-abs(distance_ma5)),
  percentile_rank_U(close_location),
  percentile_rank_U(-volatility_20d)
)
```

百分位使用 `rank(method="average", pct=True)`；未知不参加排名。先在完整 U 排名，再按规则条件保留，不能只在最后两三只小池里重新拉满分。

共同市场门控：breadth<0.35 或 market_return_1d<-0.02 时零新增；缺环境也零新增。临界值等于门槛允许，规则中所有闭区间边界均按闭区间处理。

## 5. 公共政策：时间、成本、开盘资格与退出

### 5.1 公共函数的建议签名

```python
def opening_eligibility(event: OpenEvent, side: str) -> ExecutionCheck: ...
def fee_breakdown(notional_cents: int, side: str, fees: FeeSchedule) -> dict[str, int]: ...
def affordable_quantity(
    price_cents: int, budget_cents: int, fees: FeeSchedule, lot_size: int = 100
) -> int: ...
def close_exit_reason(age_sessions: int, gross_return: float | None) -> str | None: ...
```

`OpenEvent` 只带事件当时所需字段：session/code、open、pre_close、up/down_limit、开盘停复牌解释、当时已知风险状态、数据证据状态。**不放 high/low/close/全日 vol/amount**。以类型边界限制误用未来信息。

订单记录使用 signal_date、decision_date、scheduled_execution_date 和 actual_execution_date，不能用一个 `trade_date` 兼任四个角色。

### 5.2 开盘资格

买入：
- 必要执行信息已知。
- 原始开盘为正，严格位于实际上下限之间。
- `-2% <= open/pre_close-1 <= +2%`，用分币整数交叉乘比较边界。
- S 全日停牌或时段覆盖开盘则不成交；仅 R 不据此判断停牌。
- 当前可知 ST/风险状态不允许买入。
- 数量、费用、现金及名额另由账户判断。

卖出：
- 不使用买入缺口条件。
- 开盘跌停按无法确认成交处理，延迟；开盘涨停不因此拒绝卖出。
- 停牌/未知价格同样延迟。
- 买入当天禁止卖出。
- 不因当天稍后开板、放量或收盘更好而回填开盘成交。

日线 open 不代表确定能在此价成交，特别是开盘暂停后恢复产生的首价。主引擎明确是保守开盘代理，不能保证集合竞价真实撮合。

### 5.3 退出

年龄定义：买入当日收盘 age=0，下一市场日收盘 age=1，再下一市场日收盘 age=2。age 不随该股票是否有日线而停住。

- age=0：毛收益 ≤-2.5% 退出；否则 ≥4% 退出；否则继续。
- age=1：以上判断，再加毛收益 ≤0 退出。
- age>=2：无条件时间退出。
- age<2 且必要收盘信息未知：信息风险退出。
- 上述退出全部是“预约下一市场开盘”，不是当前收盘成交。

已有待退出订单时保持首次退出意图与原因，不因后续反弹撤单。订单受阻可以持有超过三个夜，必须报告延迟；不能重置 age 伪装成新仓。

### 5.4 整数金额参考实现

以下代码是可独立运行的算术参考核，用于在项目中落地公共纯函数和测试。它不包含真实数据读取、停牌解释、标签工作流或完整账户，因此不是完整交易程序。

```python
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from math import isfinite
from typing import Literal

Side = Literal["buy", "sell"]


@dataclass(frozen=True)
class FeeSchedule:
    commission_ppm: int = 300
    minimum_commission_cents: int = 500
    transfer_ppm: int = 10
    sell_stamp_ppm: int = 500
    impact_ppm: int = 1000

    def __post_init__(self) -> None:
        values = (
            self.commission_ppm,
            self.minimum_commission_cents,
            self.transfer_ppm,
            self.sell_stamp_ppm,
            self.impact_ppm,
        )
        if any(not isinstance(value, int) or value < 0 for value in values):
            raise ValueError("fee settings must be non-negative integers")


def rounded_rate(notional_cents: int, rate_ppm: int) -> int:
    """Return a non-negative fee in cents using half-up rounding."""
    if notional_cents < 0 or rate_ppm < 0:
        raise ValueError("notional and rate must be non-negative")
    return (notional_cents * rate_ppm + 500_000) // 1_000_000


def fee_breakdown(
    notional_cents: int,
    side: Side,
    fees: FeeSchedule,
) -> dict[str, int]:
    """Return separate commission, transfer, stamp, and impact costs."""
    if side not in ("buy", "sell"):
        raise ValueError("unsupported trade side")
    if notional_cents < 0:
        raise ValueError("notional must be non-negative")
    if notional_cents == 0:
        return dict(commission=0, transfer=0, stamp=0, impact=0)
    commission = max(
        fees.minimum_commission_cents,
        rounded_rate(notional_cents, fees.commission_ppm),
    )
    return {
        "commission": commission,
        "transfer": rounded_rate(notional_cents, fees.transfer_ppm),
        "stamp": (rounded_rate(notional_cents, fees.sell_stamp_ppm) if side == "sell" else 0),
        "impact": rounded_rate(notional_cents, fees.impact_ppm),
    }


def affordable_quantity(
    price_cents: int,
    budget_cents: int,
    fees: FeeSchedule,
    lot_size: int = 100,
) -> int:
    """Return the maximum whole-lot quantity including all buy costs."""
    if price_cents <= 0 or budget_cents < 0 or lot_size <= 0:
        raise ValueError("invalid price, budget, or lot size")
    low, high = 0, budget_cents // (price_cents * lot_size)
    while low < high:
        middle = (low + high + 1) // 2
        notional = middle * lot_size * price_cents
        total = notional + sum(fee_breakdown(notional, "buy", fees).values())
        if total <= budget_cents:
            low = middle
        else:
            high = middle - 1
    return low * lot_size


def next_session_date(
    session: date,
    calendar: tuple[date, ...],
) -> date | None:
    """Return the next supplied market session without guessing holidays."""
    if any(left >= right for left, right in zip(calendar, calendar[1:])):
        raise ValueError("calendar must be strictly increasing")
    try:
        position = calendar.index(session)
    except ValueError as exc:
        raise ValueError("session is not in the supplied calendar") from exc
    if position + 1 == len(calendar):
        return None
    return calendar[position + 1]


def close_exit_reason(
    age_sessions: int,
    gross_return: float | None,
) -> str | None:
    """Return a reason to schedule an exit at the next market open."""
    if age_sessions < 0:
        raise ValueError("position age must be non-negative")
    if age_sessions >= 2:
        return "time_exit"
    if gross_return is None or not isfinite(gross_return):
        return "information_risk"
    if gross_return <= -0.025:
        return "close_stop"
    if gross_return >= 0.04:
        return "close_take"
    if age_sessions == 1 and gross_return <= 0:
        return "no_progress"
    return None
```

批量标签可以将相同整数公式向量化，但必须与此核逐项一致。批量 numpy 计算要检查 int64 溢出；未知值不能进入普通整数数组后变成 0。

生产热路径的日历使用一次性建立的 `date->index` 字典，不对数百万行反复执行 `calendar.index()`。参考核使用线性查找只是保持示例独立可读。

### 5.5 金额验算例

不考虑公司行动，开盘买价 10 元，现金预算 10,000 元，默认费用和 10bp 单边冲击：

- 可买数量为 900 股，而非 1,000 股；1,000 股的名义本金已占满预算，无法支付买入费用。
- 买入名义额 9,000 元，佣金 5 元、过户费 0.09 元、冲击 9 元，买入总支出 9,014.09 元。
- 后来按 10.20 元卖出，名义额 9,180 元，佣金 5 元、过户费 0.09 元、印花税 4.59 元、冲击 9.18 元。
- 卖出净回款 9,161.14 元，净利润 147.05 元。

这些是合成金额用例，不是股票回测。测试应断言金额分，而不是用约等于的浮点收益掩盖费用错误。

## 6. 标签生成与数据集成熟

### 6.1 features.csv

行键唯一，按 signal_date、ts_code 稳定排序。列分三类：

```text
signal_date, ts_code
28 base feature columns
2 missingness columns
eligibility_status, eligibility_reason
reference_close_cents, reference_up_limit_cents, reference_down_limit_cents
observed_history_count, source_quality_flags
```

训练只读取显式 30 列；其他列均为键或参考数据，不得自动“所有数值列都是特征”。

daily.csv 是本次明确数据日期 T 的 X 截面。即使 T 零合格，该文件也可仅含表头，state.signal_date 仍为 T；不能借用上一份非空股票池。不能把历史尚未完成 Y 的股票当作今天的候选。

### 6.2 labels.csv

至少保存：

```text
signal_date, ts_code, exit_policy_id, cost_policy_id
entry_date, entry_status, entry_quantity, entry_price_cents
entry_total_cost_cents
first_exit_decision_date, planned_exit_date, actual_exit_date
nominal_h3_deadline
label_information_date, label_available_at, availability_assumption
success_h3, net_return
fixed_h1_return, fixed_h1_status
fixed_h2_return, fixed_h2_status
fixed_h3_return, fixed_h3_status
window_hit_1pct
actual_holding_nights, delayed_exit_sessions
corporate_action_proxy, execution_uncertain
classification_status, return_status
```

`entry_quantity` 用 10,000 元包含费用的标准现金预算计算，和账户函数完全相同。单位标签没有四仓位现金竞争；真实账户因剩余现金较少而买更少时，必须重新计算实际费用与收益，不直接拿标签相加。

### 6.3 目标定义

成功头：

```text
success_h3 = 1:
    确认入场成交，且按政策实际退出 <= E+3 开盘，
    且单位仓位净回款 > 买入全部成本

success_h3 = 0:
    确认在截止前已退出但净收益 <= 0，
    或确认到 E+3 开盘仍因交易制度/停牌受阻而未退出

success_h3 = NA:
    未入场；尚未到截止且没有可确定结果；
    或必要执行信息未知，无法确认上述事件
```

**缺数据不能强制等于失败。** 确认跌停无法卖出与缺少日线不知道是否能卖出必须分开。

收益头：

`net_return = actual_net_exit_proceeds / entry_total_cost - 1`

即使实际退出超过三夜，也保留最终净收益惩罚或收益，不把它改成 timely success。未退出时保持 NA，账户继续占用资金。

`window_hit_1pct` 是固定 H1/H2/H3 开盘有真实可退出证据且净收益至少 +1% 的存在性诊断；任意已知满足可为 1，完整三项均已知且不满足才为 0，其他为 NA。不用于主排序，不在账户中按最高者成交。

### 6.4 成熟队列与标签末端偏差

维护待成熟键，不因数据库末尾没有未来数据就从 features 删除。新增市场日时重新处理新近信号和仍未退出的旧键。

训练中必须同时满足：
1. `nominal_h3_deadline <= 当前折的标签截止日`；
2. 当前目标已知且 `label_available_at` 不晚于允许截止。

即使某个最新信号提前一天获利卖出，也要等其完整三夜观察窗口经过后才纳入训练，避免末端只纳入提前盈利、排除尚未平仓的样本。

收益头的长期未完成样本单独记账；不能仅因为“回归不接受 NA”就把它们从审计母体消失。分类训练与收益训练分别保存 row_count/date_count、缺失原因、证券集合差异。

### 6.5 可得时间不能伪造

历史重建的 `label_information_date` 是最后一项必要市场事件发生日；`label_available_at` 在历史模式下是“当日晚间数据可用”的建模假设，必须标 `availability_assumption=eod_reconstruction`。

实际 `computed_at` 永远写真实生成时间；前瞻 `captured_at` 写真实保存时间。不能把今天计算的 2023 年预测标成 2023 年已捕获，也不能把 raw 当前版本称为历史 as-was 版本。

### 6.6 原子写入与重建

沿用现有可兼容的文件哈希和临时文件原子替换工具。一次提交应确保 features、labels 与 state 指向同一代，失败保留上一代有效产物。简单采用“新 generation 目录完成后切换 state 指针”，不需要分布式事务。

增量时至少回看未成熟窗口和未退出键；源历史前缀或合同变更则重建受影响区间或整代产物。不能仅用“最大日期没变”判断历史内容没变；不要求对每次运行做无限补洞。

## 7. 事件驱动五万元账户

### 7.1 最少账户状态

```text
cash_cents
previous_close_nav_cents
positions[ts_code]:
  entry_date, entry_session_index
  raw_entry_quantity, entry_price_cents, entry_adj_factor
  total_entry_cost_cents
  last_mark_cents, mark_quality
  pending_exit, first_exit_reason, planned_exit_date
daily_new_position_count
orders / fills / cash ledger
```

公司行动等价单位可以用 Decimal 或有足够精度的数值保存，但必须与原始买入股数分列。不能把等价单位当作真实可卖股数写入 actual_fills。

### 7.2 每日事件顺序

```text
for D in complete_market_calendar:
    overnight_cash = cash_from_previous_close
    nav_base = previous_close_nav
    new_buy_budget = max(0, overnight_cash - 0.20 * nav_base)

    OPEN(D):
        尝试执行前夜已有的卖出意图
        卖不出 -> 保留仓位和订单，不产生卖出回款

        读取 D-1 已冻结候选，按固定排序最多尝试该池5只
        排除刚卖出同名、已持有、开盘不合格及无有效证据者
        成交最多2只，账户最多4只
        单笔总支出 <= min(10000元, 20% nav_base)
        实際新增受 new_buy_budget、现金余额、暴露预算共同约束
        若未启用回款回用，卖出所得不增加 new_buy_budget
        剩余名额不靠未来收盘表现补选

    CLOSE(D):
        按已知收盘及复权信息估值；缺失保留最后估值并标陈旧
        记录费用后 NAV、现金、暴露和价格质量
        对仍持有且无待退出意图的仓位运行 close_exit_reason
        新退出预约 next_market_session
        输出用于下一日的冻结候选/意图（研究时只用时点外预测）
```

暴露预算按上一收盘净值、卖出后剩余旧仓的上一收盘估值和新买入名义额计算，不用未来收盘净值扩张当日买入。开盘跳变导致真实暴露不同，单独报告。

买入冲击当日从现金扣除；卖出冲击从回款扣除。估值使用原始市场价，不再第二次扣同一笔冲击。

### 7.3 公司行动

主研究账户称为 **经济价值代理账户**，不是完整券商现金账本：

`q_equiv(D)=q_entry×A_D/A_entry`

估值为 `q_equiv×raw_close`；退出代理回款按 q_equiv 和 raw open 计算费用。A_D 只在对应时点的结果估值中使用，不进入前夜选择或当天买入预算的未来信息。

不跨因子变化时 q_equiv=q_entry，为普通整股核算。跨变化必须标 `corporate_action_proxy=true`，包含股数、价值和费用近似；不得添加假分红与假红利税事件。

输出三项：全体代理账户主结果、未跨变化交易的分层统计、公司行动贡献敏感性。第二项不能替代全体主结果；第三项不是严格收益上下界。

实际账户仅消费人工提供的真实成交/到账事件，不能从 adj_factor 自动生成券商现金分红或可卖股数。

### 7.4 未能退出与末端处理

- 正常卖出日受阻，下一市场日再尝试，持仓年龄继续增长。
- 研究结束时仍持有：记录未实现估值，不伪造最后一天卖出。
- 同时报告 `stale_valuation`、最后价格日、持仓占比和全额减值压力情景。
- 延迟退出损益归属实际发生时间，不塞回最初三日窗口。
- 失去最后交易数据不表示证券自然消失；不能用今天退市名单事前删除历史候选。

## 8. 机器学习实现与概率校准

### 8.1 三个选择器，不做无限配方搜索

固定 recipe：

```text
rule_trend_pullback_v1
linear_pair_v1
lgbm_pair_v1
```

前一个是规则，不加载模型。后二者都直接从新 U 及新 X/Y 构造训练样本，不先经过旧 Top50，也不强制经过纯规则形态筛选。共同市场/执行规则一致，选股逻辑不同。

规则必须先有独立结果；ML 若未提供增量则不安装。研究库可以保存被拒模型用于复核，但不更新日常指针。

### 8.2 权重

在对应目标的可训练集合中，对每个信号日 d：

`w_(i,d) ∝ 2^(-age_d/252) / N_d`

每个日期的总权重只由时间权重决定。分别按概率头和收益头各自训练样本数 N_d 计算，记录集合差异。

NumPy 线性损失用 sum(w)=1；LightGBM 输入权重缩放到均值=1，保留相同相对权重，避免极小绝对权重让 Hessian 和正则含义意外变化。元数据记录归一化方式。

### 8.3 线性双头

训练集拟合预处理：连续特征 1%/99% 分位裁剪；第20/22列按训练中位数填补；均值与标准差标准化。零方差列 scale=1，缺失指示不裁剪、不标准化。测试和校准严格使用冻结参数。

概率头目标：

`Σ w_i logloss(y_i, sigmoid(b0+x_i·b)) + 0.01/2 × ||b||²`

收益头目标：

`Σ w_i (r_i-a0-x_i·a)² + 0.01 × ||a||²`

截距不惩罚；收益以小数输入，不乘100后却沿用同一正则解释。不裁剪真实收益 Y 来美化尾部，仅对明确数据非法值按状态排除。

实现：numpy 分块累计梯度/Hessian的稳定 IRLS，最多50轮、相对容差1e-7，使用数值稳定 sigmoid/logaddexp 与回溯步长；不收敛写明状态且不安装。岭回归累计 `X'WX` 和 `X'Wy`，使用 `numpy.linalg.solve`，不显式矩阵求逆。不新造自动微分框架。

### 8.4 LightGBM 双头

```json
{
  "boosting_type": "gbdt",
  "max_depth": 3,
  "num_leaves": 7,
  "min_data_in_leaf": 1000,
  "learning_rate": 0.03,
  "lambda_l2": 10.0,
  "feature_fraction": 1.0,
  "bagging_fraction": 1.0,
  "bagging_freq": 0,
  "max_bin": 63,
  "num_threads": 2,
  "deterministic": true,
  "force_col_wise": true,
  "seed": 20260917,
  "verbosity": -1
}
```

概率 objective=binary、metric=binary_logloss；收益 objective=regression、metric=l2。最多400轮，独立早停40轮。两个头分别保存 best_iteration，不强行共用迭代数。

禁用 `is_unbalance`、`scale_pos_weight`、负类下采样、SMOTE、旧 label_gain 和 ranking group。新的分箱和 Dataset 只从本折训练数据构造，不加载旧 rank 缓存。参数最终生效值写元数据，避免 CLI 配方名与实际参数不一致。

树模型可以保留两列可选输入 NA 及缺失指示，其余输入仍符合新合同；不为迁就线性模型而自动改动树数据。两个 recipe 的预处理身份分别记录。

### 8.5 校准与候选区间

校准概率：`p_cal=sigmoid(a*logit(p_raw)+b)`，p_raw 先限定在 [1e-6,1-1e-6] 以防无穷值。a,b 仅用独立校准段拟合，可约束 a>=0 保持排序；数据只有一个类别时校准不足，不宣称成功。

收益校准：`mu_cal=mu_raw + calibration_mean(actual_return-mu_raw)`。使用校准段按日期等权聚合后的残差均值，规则固定，不能按外层实际收益临时改变截距。

按校准段 mu_cal 的五分位构建收益组，重复边界合并。样本不足时先与较低预测收益的相邻组合并；最低组与上一组并；循环直到至少200个完成样本、40个不同日期，或全体仍不足。保存边界、样本量、日期数、均值、q10、q90及长期未完成标签占比。

概率校准使用全部成熟二分类标签，包括已确认超过三夜不能兑现的负例；收益分布来自最终退出已完成的标签。不能悄悄把两种样本集合写成完全一致。未完成样本的极端减值足以改变结论时，`return_evidence_status=insufficient`，不能自动晋级。

模型候选满足 p_cal>=0.58、mu_cal>=0.003、组q10>=-0.04和支持样本门槛。输出零个是有效结果。q10/q90 只是同类历史区间，不是个股置信保证。

规则选择器的概率与分布为独立校准段同类得分组经验统计，字段加 `estimate_kind=empirical_group`；未达支持量则为 NA。规则是否可正式使用由规则账户证据决定，不冒用模型的逐股概率含义。

## 9. 时间折、实验与晋级

### 9.1 时间切分及信息剔除

每折采用756/60/60/60个市场日的训练、早停、校准、外层评估。相邻段至少4个市场日不作为样本，同时逐行要求前段目标信息可得时间严格早于后段开始。

`nominal_h3_deadline` 到期条件与实际 `label_available_at` 条件同时成立。长期延迟退出依其真实标签信息日剔除交叠；不能声称设置 gap=4 就对任何停牌安全。

训练、早停和校准均不得以股票行随机切分。外层60日内模型冻结。下一折可以按预登记算法重训，但不能根据上一外层的表现更换公式或阈值后仍称同一合同。

### 9.2 历史结果不是全新独立测试

旧研究已经查看多个2021–2026窗口。报告应显示：

```text
evaluation_kind = retrospective_walk_forward
historical_strategy_selection_contamination = true
raw_point_in_time_versioning = unavailable
```

不能改一个时间切分就关闭这些标志。外层相对训练是时间外预测，但相对整个研究过程不等于从未看过的最终测试。

### 9.3 随机对照与账户对比

每个候选策略产生 T 时点意向序列。随机对照使用同日 U、同样共同风险门控和相同意向名额，并在按 T 已知 amount20、volatility20 分组的格子中抽取。分组稀疏按固定规则合并相邻格子，不用未来收益选对照。

固定200个seed、无放回抽样、所有种子都保留，经过同一资金和执行引擎。实际成交数、持有天数和占用现金可以因股票结果而不同，真实报告，不后验强行凑相同赢家数。

主比较包括每个策略自己的完整账户、相对规则账户的每日收益差、相对随机账户分布的位置；不只比较成交样本平均收益。

### 9.4 指标和 bootstrap

- NAV 日收益 `nav_D/nav_prev-1`，净值非正时明确终止收益比值计算并报告账户损毁，不输出无意义 CAGR。
- CAGR 使用实际市场日数与252标准化，最大回撤用累计峰值。
- 均值、胜率、盈亏比、及时成功率、完成率、成交拒绝率、净值与收益分布分别记录分母。
- 相关性、市场共同风险用按日期块重采样处理，不做股票行独立bootstrap。
- 20日移动块、2000次、同日期配对；10/40日作为固定敏感性。
- 所有资金指标包含留白资金及受阻仓位，没有“先只挑已成交赚钱样本再平均”。
- 不用外层选择 best seed、最佳滑点或最佳持有期。

完整晋级门槛见审计第10节，落实为报告中的规则评估，不塞进 raw 同步。将结果区分：
`implementation_failed / research_rejected / insufficient_evidence / research_passed / forward_approved`。

### 9.5 前瞻观察

冻结 manifest 保存真实冻结时间、合同、选择器、代码/数据指纹、模型权重和退出/成本参数。第一轮观察冻结模型权重，不在观察中途为了改善表现自动重训；达到至少120日且200笔参考交易后评估。后续要研究滚动重训，另外冻结“重训日程”合同。

每日 capture 只能捕获当时已生成的信号和实际时间。过去日期可做 replay，但必须标回放，不计入前瞻样本。观察结束日期之后才完成的标签不抢先读取。

已有旧涨停 observation ID 留在原目录，新观察使用独立命名空间，绝不覆盖或冒称延续。

## 10. CLI、每日运行与人工记录

### 10.1 P2 已实现命令与后续暂缓命令

```bash
uv run mystery-quant swing build --end-date 2026-09-10
uv run mystery-quant swing research --start-date 2021-01-01 --end-date 2026-09-10 --suite core
uv run mystery-quant swing train --recipe linear_pair_v1 --cutoff 2026-09-10
uv run mystery-quant swing predict --asof 2026-09-10 --selector rule --mode research
# P3 及以后暂缓，不属于本轮 P2 公共入口
uv run mystery-quant swing predict --asof 2026-09-10 --selector linear --mode research
uv run mystery-quant swing observe freeze --selector linear
uv run mystery-quant swing observe capture --observation-id OBSERVATION_ID
uv run mystery-quant swing observe evaluate --observation-id OBSERVATION_ID
```

日期只是对应用户当前盘点的使用示例，不代表数据自动更新到这些日期。训练 cutoff 是允许使用的事件数据截止日，不代表所有同日信号标签成熟。

本轮已实现 `build`、`research --suite core` 和 `predict --selector rule --mode research`。`research --suite core` 注册规则候选及 200 个固定种子随机对照；模型候选只记录为 `deferred_p3`，不伪造模型结果，也不隐含恢复旧12配方优化。每个步骤实际完成状态留痕。

P2 只提供独立 `swing` 组；`run --profile short_swing` 属于后续日常 profile，当前不增加：

```bash
uv run mystery-quant run --profile short_swing
```

新 profile 顺序为数据同步 → 新数据集更新 → 已批准选择器预测或规则评分 → 股票池和现有持仓提示。日常 run 不重跑全历史回测、不自动选择新模型、不自动审批交易。纯规则模式不要求存在 ML 权重。

### 10.2 最新日期与失败展示

`predict --asof` 必须和所读X日期一致。默认日期来自实际数据集状态，不来自机器本地今天。使用过期数据时可生成历史研究文件，但 `mode=approved` 的当日输出要明确为无可执行新池，并说明源日期。

空池是成功输出：
```json
{
  "status": "no_candidates",
  "candidate_count": 0,
  "reason": "market_gate",
  "contract_id": "short_swing_v1",
  "execution_mode": "manual_review_only"
}
```

字段错误、模型合同不匹配不是普通空池，应返回明确失败并保留上一份有效产物。不能以空列表隐藏程序异常，也不能静默回退到旧模型。已批准规则模式是独立模式，不是模型故障时未经批准的临时替代。

### 10.3 candidates.csv

至少包括：

```text
signal_date, generated_at, expected_entry_date, entry_date_status
ts_code, display_name, display_name_snapshot_date
rank, selector_id, model_run_id, contract_hash
rule_score, p_success_h3, expected_net_return
return_q10, return_q90, estimate_kind
calibration_trade_count, calibration_signal_days
reference_close_cents, entry_gap_min, entry_gap_max
reference_budget_cents, indicative_quantity
earliest_exit_offset, latest_planned_exit_offset
reason_codes, data_risk_flags
```

display_name 只用 snapshot_date<=signal_date 的快照；没有则空，不为了显示漂亮而回填当今名字。`indicative_quantity` 是前夜参考手数，不是实际买单数量；次日价格需复算。

规则得分和模型概率分列。模型预测收益为参考预算下的估计，不能用于小额实际仓位不重新计成本。

### 10.4 人工记录

人工决策：
`signal_date, ts_code, reviewed_at, accepted, reason_code, note`

真实成交：
`broker_fill_id, ts_code, timestamp, side, quantity, price, commission, transfer_fee, stamp_tax`

真实现金事件：
`event_id, timestamp, ts_code, cash_delta, share_delta, event_type, source_note`

仅由用户真实记录导入，禁止从模型估计补造。实际持仓更新也不意味着项目获得自动下单能力。对人工拒绝或改变退出策略，保留机器影子账户，不事后改机器历史。

## 11. 性能、错误和复现

首版目标是在项目现有 CPU 路径上可运行，不承诺具体墙钟时间。

- `batch_sessions` 只作为首块大小；信号块和源分区块由剩余内存动态调整，加载足够左侧窗口及至多正常4个未来交易日用于标签；长期受阻持仓另用小型未完成队列。
- 特征输入必须再截断到各自信号日，不能因标签读取未来行而污染特征。
- 观察历史计数采用按日期累计状态或数据层一次窗口查询；不是逐股全表扫描。
- 普通标签可向量化决定首个退出意图；少量延迟交易进入事件回放，语义必须和公共核一致。
- 大训练CSV按列、按日期、按剩余内存自适应分块读取；30列float32缓存和键分离，manifest校验后才复用。
- 校准、报告、折选择不偷偷读取全量未来标签以图方便。
- 不同时把8张raw全历史宽表全部载入内存，不每只股票开一次SQL。
- 可用内存探测、块估计、收紧/扩张、最小/最大边界和实际块审计必须有离线测试；任何一次块读取失败不得回退为全历史单块加载。
- 后端批次、缓存只在 `outputs/short_swing`，不添加原始数据库派生表。
- 日志和错误消息英文，中文注释解释约束与权衡；不记录token和原始含敏感信息异常。
- 非预期错误明确失败，捕获精确类型，不用裸except或宽泛成功占位。

manifest 至少包含真实UTC时间、业务北京时间、Git提交与是否dirty、依赖版本、数据前缀hash、日历质量、合同hash、输入范围、每目标样本数、最终生效参数和所有假设。

## 12. 必须验收的测试矩阵

所有开发测试先用 fake repository、合成DataFrame、临时CSV/临时DuckDB；不能把用户活动库当单元测试夹具。下面是针对真实风险的验收，不为覆盖率数字制造无意义测试。

| ID | 测试 | 必须成立 |
|---|---|---|
| D01 | 业务模块依赖扫描 | 无Tushare/DuckDB直接调用 |
| D02 | optional字段缺失 | 可选指标NA，原始行不被伪造修复 |
| D03 | 必要价格缺失 | 单信号拒绝，原因保留 |
| D04 | 历史ST状态与当前名称冲突 | 历史使用同日状态，不看今天名字 |
| D05 | 最近basic快照早于历史研究 | 无未来快照回填 |
| D06 | 历史失败后新成功 | 不因旧failed全局拒绝 |
| D07 | ST/停牌分区未知 | 不将缺行硬当正常 |
| D08 | 市场整体日期缺失 | 不压缩为相邻交易日 |
| F01 | 修改T之后所有价格 | T特征/规则排名完全不变 |
| F02 | 同股停牌缺日 | n日窗口依市场日历，不按行数压缩 |
| F03 | 复权倍数常数变化 | 比值特征不受整体单位重标影响 |
| F04 | 除权参考昨收 | gap用当日pre_close，多日收益用复权 |
| F05 | 市场分母与缺价 | 固定前日成员，覆盖率与未知正确 |
| F06 | 特征顺序 | 28+2列与hash严格一致 |
| F07 | 未来统计量极端变化 | 历史训练裁剪/均值/填补不变 |
| E01 | T信号到E买入 | 不允许T收盘买入 |
| E02 | 买入当天触发止盈 | 只安排E+1，不T+0卖出 |
| E03 | age=0/1/2 | 依冻结退出政策，下一开盘成交 |
| E04 | -2.5%触发后次日大低开 | 按实际open亏损，不按阈值成交 |
| E05 | 买入open=up_limit | 不成交，不查看是否后来开板 |
| E06 | 卖出open=down_limit | 延迟且资金占用 |
| E07 | 卖出open=up_limit | 不因涨停拒绝卖出 |
| E08 | 只有R记录 | 不直接当全天停牌 |
| E09 | S覆盖09:30 vs仅下午 | 开盘资格不同 |
| E10 | 时段无法解析 | 未知，不猜成交时点 |
| E11 | 改E日high/low/close/vol | E开盘资格不变 |
| E12 | 买入gap精确±2% | 边界一致、分币交叉乘 |
| E13 | 同日S/R证据冲突且无明确时段 | 状态未知，不任意按某个类型覆盖 |
| C01 | 1万元/10元含费用 | 900股，不是1000股 |
| C02 | 小额佣金 | 双边分别最低5元，税仅卖出 |
| C03 | 冲击 | 10bp=1000ppm，只扣一次 |
| C04 | 本例10元到10.20元 | 净利润14705分 |
| C05 | 现金不足一手 | 不成交，无负现金 |
| C06 | 最大仓位与每日2只 | 无第五仓、第三笔新增 |
| C07 | 同开盘回款回用关闭 | 先执行卖出也不扩大夜间买入预算 |
| C08 | 同名持有/刚卖出 | 不加仓、不同日回补 |
| C09 | 重叠持有期 | 真实现金/NAV，不将标签连乘 |
| A01 | 因子变化 | 原股数与经济等价单位分列 |
| A02 | 公司行动 | 近似标记，不自动生成分红税现金 |
| A03 | 事后出现公司行动 | 不从原信号/主要结果删除 |
| A04 | 长期停牌/末端 | 仓位不消失，陈旧估值与减值压力输出 |
| L01 | 未入场 | 条件标签NA，不当作亏损交易 |
| L02 | 截止仍确认受阻 | success_h3=0，收益待真正退出 |
| L03 | 截止执行数据未知 | success_h3=NA，不硬填0 |
| L04 | 早退盈利的新近信号 | 未到完整H3窗口也不能抢先训练 |
| L05 | 三个期限 | 不用未来最优退出生成主账户 |
| L06 | 标签与账户政策 | 相同单位仓位输入逐笔金额完全一致 |
| M01 | 日期切分 | 同日股票不跨train/test |
| M02 | 标签跨过gap | 真实可得时间仍需剔除 |
| M03 | 校准数据隔离 | 外层结果改变不影响calibrator |
| M04 | 类权重 | 禁止旧涨停正类增强进入新概率头 |
| M05 | 老合同模型/缓存 | 明确不兼容，不静默加载 |
| M06 | 生效参数 | 元数据反映真实weight/bin/iteration |
| M07 | 收益未完成母体 | 缺失标签仍出现在风险审计统计 |
| O01 | 原子写入中断 | 旧generation可读，无混代 |
| O02 | 正常零候选 | 有原因与日期的成功空池 |
| O03 | 代码错误 | 失败不伪装成空池 |
| O04 | 过期数据 | 不以今天日期输出可执行池 |
| O05 | 未来预测回填 | replay不进入forward计数 |
| O06 | 日常run | 不优化、不全历史回测、不自动下单 |
| O07 | 旧链路回归 | 原命令、字段、指针与观察未被破坏 |

### 12.1 参考核的小型断言

这些测试可与第5.4节独立参考核一起运行；它们不能替代上表、项目测试或真实数据回测。

```python
fees = FeeSchedule()
assert affordable_quantity(1000, 1_000_000, fees) == 900
assert affordable_quantity(1000, 100, fees) == 0
buy_cost = sum(fee_breakdown(900_000, "buy", fees).values())
sell_cost = sum(fee_breakdown(918_000, "sell", fees).values())
assert buy_cost == 1409
assert sell_cost == 1886
assert (918_000 - sell_cost) - (900_000 + buy_cost) == 14705

flat_cost = sum(fee_breakdown(1_000_000, "buy", fees).values()) + sum(
    fee_breakdown(1_000_000, "sell", fees).values()
)
assert flat_cost == 3520
assert fee_breakdown(0, "buy", fees) == dict(commission=0, transfer=0, stamp=0, impact=0)

assert close_exit_reason(0, -0.025) == "close_stop"
assert close_exit_reason(0, 0.04) == "close_take"
assert close_exit_reason(0, 0.01) is None
assert close_exit_reason(1, 0.0) == "no_progress"
assert close_exit_reason(1, 0.01) is None
assert close_exit_reason(2, 0.01) == "time_exit"
assert close_exit_reason(0, None) == "information_risk"

calendar = (date(2026, 9, 11), date(2026, 9, 14), date(2026, 9, 15))
assert next_session_date(calendar[0], calendar) == calendar[1]
assert next_session_date(calendar[-1], calendar) is None
```

上述日历仅为传入的合成测试日序列，不表示程序内置了法定节假日日历。

本次文件生成时已独立运行上述参考核及16项断言，全部通过，并检查本文Python示例的语法与Markdown代码围栏。这仅证明这些小型参考算式的结果，不代表项目验收矩阵、工作流集成或真实数据回测已经通过。

### 12.2 项目离线命令

开发者实施后，根据仓库当前规范执行并保存完整退出码和摘要，例如：

```bash
uv sync --extra dev
uv run ruff check .
uv run mypy src
uv run pytest tests/test_swing_policy.py tests/test_swing_labels.py tests/test_swing_backtest.py
uv run pytest
```

实际命令以当时仓库规范为准；本文没有宣称这些项目命令已经执行或通过。单元测试通过也不等于模型收益晋级。

## 13. 分阶段交付与完成定义

### P0：合同与边界

交付新合同常量、配置、repository观测接口及项目文档范围更新。旧CLI和旧模型产物不受影响。验收D类与O07。

### P1：公共政策与账户

完成公共费用/退出/执行资格、订单和资金账户、公司行动近似标记。先通过E/C/A类合成测试，尚不训练模型、不读取真实库证明收益。

### P2：数据集与规则

本轮完成新X/Y、成熟队列、规则池及固定随机对照的独立入口，并提供真实运行命令和报告模板。模型、晋级、日常 profile 和自动交易仍暂缓。首次真实历史结果明确写研究通过、拒绝或证据不足，不用漂亮截图代替日志。本次真实历史结果为研究拒绝，详见[规则基线研究拒绝归档](archive/short-swing-rule-research-rejection-20260921.md)。

### P3：线性候选

实现日期折、线性双头、独立校准、时点外预测与资金账户增量比较。未达到门槛则保留规则或空仓；不因为接口已做完自动安装模型。

### P4：浅树挑战者

在与P3相同合同上评估浅树，无新增特征搜索或不同费用“帮助”其胜出。无增量即结束此升级路径。

### P5：前瞻与日常profile

冻结新观察，捕获实际当夜数据与预测，记录人工执行偏差。只有明确批准才更新新current并接入short_swing日常profile；项目不提供自动下单。

每一阶段完成记录须同时给出：改动文件、真实命令与退出码、产物路径/指纹、测试和研究结论、仍有的限制。没有原始库则写“未执行真实研究”，不能用合成行情替代。

## 14. 给编程代理的任务摘要

> 在现有 `JaysonRen/mystery_quant` 上新增 `short_swing_v1`，保留当前 limit_up 链路和 raw-only 数据边界。先读取当前规范与本合同并检查工作树，再完成 P0/P1。使用现有 repository 和价格分币转换工具，公共 `strategies.swing_policy` 承载同一套成本、开盘资格和退出语义，由标签和资金账户共同调用。只实现完成阶段所需模块，不恢复旧策略或优化入口。任何缺失数据、时间隔离、公司行动或人工10:00执行的不确定性都必须显式报告。未经真实时点外及前瞻证据，不把任何模型声明为能稳定盈利。

## 15. 证据与设计来源

本合同的仓库事实与数据范围沿用配套审计第13节 [D1]、[R1]–[R12]；另核对 `selection/dataset_contract.py` 第1–200行，确认分币转换函数与当前列合同。其余新模块、配置、阈值与协议是本次提出的设计，不是仓库已经存在的事实。

费用参数区分公开标准与券商假设；字段语义、S/R、概率校准和LightGBM目标参考审计列出的 [W1]–[W6]。编程时不得超出当前实际schema去使用供应商网页上新增但本库没有保存的字段。

---

**交付标准不是“成功跑完一个模型”，而是：任一股票为何进入池、何时允许买、为何退出、按什么价格计价、费用怎么算、为什么该结果不含未来信息，都能通过同一份合同和逐笔记录解释。**
