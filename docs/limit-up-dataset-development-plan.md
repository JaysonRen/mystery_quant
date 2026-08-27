# 涨停连板数据集开发与验收计划

本文档指导 `limit_up_v1` CSV 数据集的开发与验收。执行者每次开始或恢复工作时，必须先完整读取最新的 `AGENTS.md`、`docs/coding-standard.md` 和 `docs/architecture.md`，检查工作树与 `origin/main`，不得回滚用户改动、访问供应商或写活动 DuckDB。

## 1. 目标与边界

- 构建历史带标签 CSV 和每日待预测 CSV，为后续 LightGBM 开发提供同源输入。
- 数据库继续只保存 raw 数据和最小审计；派生数据只写入已忽略的 `outputs/`。
- 上层只通过 `data.repository` 读取数据，不直接访问 DuckDB。
- 本任务不安装 LightGBM，不训练、调参、切分数据或输出 Top5，不增加分钟行情特征。

当前 2026-08-27 数据库快照的只读基线为：原始候选 109,512 条；排除 ST 后候选 91,715 条，其中标签可靠的样本 91,349 条，次日再次收盘涨停 15,162 条。计数仅供交叉验收，数据更新后必须重新查询，不能设成固定质量闸门。

2026-08-28 实施验收确认：上述基线的开盘边界使用二进制浮点除法严格比较，会漏掉 24 条数学意义上恰好上涨 3% 的记录。按照“恰好 3% 纳入”的固定契约，以 `open <= pre_close * 1.03` 判断后，动态计数为候选 91,739 条、有可靠标签 91,373 条、正类 15,166 条；差异中的 24 条均为边界样本，其中 4 条为正类。

## 2. 样本与标签契约

每行表示股票在信号交易日 `t` 收盘后的一个候选样本。候选必须同时满足：

- `close == up_limit`。
- `open / pre_close - 1 <= 0.03`，参与判断的价格非空且为正。
- 不满足 `open == high == low == close == up_limit`，即排除一字板。
- 排除信号日 ST：从 `raw.stock_st` 首个覆盖日起按当日记录排除；此前以 `up_limit / pre_close - 1 < 0.06` 作为 ST 代理。
- 主板、创业板和科创板均保留，并输出数值板块标记。
- 无法判断候选条件的行跳过，不填造价格或状态。

标签列固定为 `target_next_close_limit_up`。下一交易日从全市场 `raw.stock_daily` 的有序交易日期取得；下一交易日同时存在该股票日线和涨跌停价时，`next_close == next_up_limit` 为 `1`，否则为 `0`。任一标签源缺失时标签未知，历史 CSV 不输出该行；每日 CSV 保留候选，但标签列为空。

下一日价格、下一日涨跌停价、未来收益和未来停牌状态不得成为特征。`raw.stock_basic` 只有 2026 快照，其名称、行业和状态不得回填为历史特征。

## 3. 接口和输出契约

`DataRepository` 新增：

- `get_date_bounds(dataset)`：返回 raw 表实际日期边界。
- `get_trading_dates(start_date, end_date)`：返回有序去重的市场交易日。
- `get_raw_tail(dataset, before_date, rows_per_symbol)`：返回指定日期以前每只股票最近若干 raw 行。

`LimitUpDatasetBuilder` 新增：

- `build_history(start_date, end_date, output_path)`。
- `build_daily(as_of_date, output_path)`。

CLI 固定为：

```text
uv run --no-sync mystery-quant dataset build-history --start-date 20160101 --end-date 20260821
uv run --no-sync mystery-quant dataset build-daily --as-of-date 20260821
```

日期可省略。历史模式默认使用数据库日线实际范围；每日模式默认使用 `stock_daily` 和 `stock_limit` 的最新共同日期。`--output` 可覆盖默认路径：

```text
outputs/datasets/limit_up_v1/history_<start>_<end>.csv
outputs/datasets/limit_up_v1/daily_<date>.csv
```

CSV 列顺序固定为 `signal_date, ts_code, target_next_close_limit_up, <feature registry>`，按 `signal_date, ts_code` 排序且键唯一。文件使用 UTF-8、ISO 日期、点号小数和空字符串缺失值，不写索引，不允许 `inf/-inf`。先写同目录临时文件，校验后用 `os.replace` 原子安装；失败不得覆盖旧文件。CLI 输出版本、范围、候选数、行数、正类数、列数、路径和 SHA-256。

## 4. 特征契约

全部特征只能使用信号日收盘时已有的数据，比例统一使用小数：

- 当日价格：板块 one-hot、开盘缺口、日/高/低收益、振幅、实体收益、开盘到涨停距离、最低价距涨停价、涨停幅度、VWAP 相对收盘价、成交量和成交额对数。
- 每日基本指标：换手率、自由流通换手率、量比、PE/PB/PS/股息率系列；股本和市值使用 `log1p`；增加自由流通、流通股本和流通市值比例。
- 复权时序：以 `close * adj_factor` 构造调整价；收益窗口 `1/2/3/5/10/20/60/120/250`，均线距离 `5/10/20/60/120/250`，波动率 `5/10/20/60`。
- 趋势位置：`20/60/120/250` 日区间位置和距高点回撤，`5/10/20` 日上涨比例和平均振幅，`5/20` 日开盘缺口均值与标准差。
- 流动性：成交量、成交额相对 `5/10/20/60` 日均值，换手率相对 `5/20/60` 日均值，以及 20 日 Amihud 指标。
- 涨停历史：当前日以前 `5/10/20/60` 日收盘涨停次数，`5/10/20` 日触板及炸板次数，前序连板数、60 日封顶的距上次涨停交易日数、20 日一字板次数。
- 专业指标：HFQ 均线距离；按 `close_hfq` 标准化的 MACD/DIF/DEA；KDJ、RSI、CCI、ROC、TRIX、WR、布林位置与宽度、ATR 比例、OBV 的 5/20 日变化。
- 市场环境：全市场和同板块平均/中位收益、上涨比例、收盘涨停数、候选数；成交额、换手率、流通市值、5/20 日动量和 20 日波动率的市场百分位。
- 候选截面：候选内开盘缺口、最低回撤、成交额、换手率和流通市值的平均秩百分位。
- 日历和可用性：星期 one-hot、月份正余弦、250 日历史行数、`has_daily_basic`、`has_factor_pro`。

滚动窗口按每只股票自身的有序有效交易行计算，`min_periods` 等于窗口长度，标准差使用 `ddof=0`。截面排名使用平均秩并映射到 `[0, 1]`。除关键候选字段外的缺失值继续保留。

## 5. 分阶段实施与 Git

每阶段先运行聚焦测试，再依次运行：

```text
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy src
uv run --no-sync pytest
```

只暂存本阶段文件，检查不包含 `.env`、DuckDB、CSV、缓存和本地报告，然后使用指定中文说明提交并执行 `git push origin main`。禁止 force push；推送后核对本地 `HEAD` 和 `origin/main`。

1. 同步规范和架构。提交：`docs(dataset): 明确涨停连板数据集契约`。
2. 扩展只读 repository 和离线测试。提交：`feat(data): 增加数据集分块读取接口`。
3. 实现向量化候选和标签。提交：`feat(selection): 固化涨停候选与连板标签`。
4. 实现价格、基本面、滚动、流动性和涨停历史特征。提交：`feat(factors): 构建涨停样本时序特征`。
5. 实现技术、市场和截面特征。提交：`feat(factors): 补充技术与市场截面特征`。
6. 每批 125 个信号交易日构建数据，保留逐股票历史尾部并原子输出 CSV。提交：`feat(selection): 增加历史与每日数据集构建器`。
7. 注册 CLI、更新配置和使用说明，在活动库上只读生成并验收 CSV。提交：`feat(cli): 增加涨停数据集生成命令`。

## 6. 测试与验收

- 覆盖 3% 开盘边界、炸板、一字板、非涨停和空关键价格。
- 覆盖正常 ST 记录与早期 5% 涨停代理。
- 覆盖周末/节假日的下一交易日，以及标签源缺失不伪装负类。
- 修改 `t+1` 及以后数据不得改变 `t` 的特征。
- 用手算小样本验证调整价滚动、涨停计数、技术指标和截面排名。
- 分块边界上的 250 日特征必须与一次性计算一致。
- 历史与每日 CSV 的特征列、顺序和类型一致，每日标签为空。
- 空候选只输出表头；非关键字段缺失保留为空。
- 重复运行的排序和 SHA-256 一致；失败写出不覆盖旧文件。
- CSV 键唯一、标签仅为 `0/1` 且无无穷值；活动数据库大小和修改时间不变，不产生 WAL 或写锁。
- 当前快照使用独立 SQL 复核 91,715 个候选、91,349 个标签样本和 15,162 个正类；数据更新后使用动态结果。
